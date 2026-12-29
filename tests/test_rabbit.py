"""Tests for the RabbitMQ bridges that carry trace context (no broker, no network)."""

import queue
import threading
from types import SimpleNamespace

import pytest

pytest.importorskip("pika", reason="requires the 'mq' extra")
pytest.importorskip("umsgpack", reason="requires the 'mq' extra")

import umsgpack  # noqa: E402
from pika.exceptions import AMQPConnectionError, StreamLostError  # noqa: E402

from tailucas_pylib import threads  # noqa: E402
from tailucas_pylib.rabbit import (  # noqa: E402
    MQConnection,
    RabbitMQRelay,
    TracingRabbitMQRelay,
    TracingZMQListener,
    ZMQListener,
)

TRACEPARENT = "traceparent"
BAGGAGE = "baggage"
TRACEPARENT_VALUE = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"


class _Processor:
    def __init__(self):
        self.sent = []

    def send_pyobj(self, obj):
        self.sent.append(obj)


class _Channel:
    def __init__(self):
        self.published = []

    def basic_publish(self, exchange, routing_key, body):
        self.published.append((exchange, routing_key, body))


class _Method:
    routing_key = "event.trigger.sms"


class _Socket:
    def __init__(self, message):
        self._message = message

    def recv_pyobj(self):
        return self._message


def _listener(cls=ZMQListener):
    """A listener without a broker connection: only the callback is under test."""
    listener = cls.__new__(cls)
    listener.processor = _Processor()
    listener._mq_channel = SimpleNamespace(is_closed=False)
    listener._mq_close_reason = None
    listener._mq_closed = threading.Event()
    listener._mq_stopping = False
    listener._mq_messages = queue.Queue()
    return listener


def _relay(cls):
    """A relay without a broker connection: only message preparation is under test."""
    relay = cls.__new__(cls)
    relay._mq_config_exchange = "home_automation"
    relay._mq_channel = _Channel()
    return relay


# -- connections -------------------------------------------------------------


def test_mq_connection_uses_the_thread_safe_connection(monkeypatch):
    created = []

    class _FakeConnection:
        is_closed = False

        def __init__(self, parameters, on_close_callback):
            self.parameters = parameters
            self.on_close_callback = on_close_callback
            created.append(self)

    monkeypatch.setattr("tailucas_pylib.rabbit.pika.Connection", _FakeConnection)
    connection = MQConnection(
        name="test-mq-connection",
        mq_server_address="rabbitmq.example",
        mq_exchange_name="home_automation",
    )
    try:
        connection._setup_connection()
    finally:
        connection.untrack()
    assert connection._mq_connection is created[0]
    assert created[0].parameters.host == "rabbitmq.example"
    created[0].on_close_callback(created[0], StreamLostError("lost"))
    assert connection._mq_closed.is_set()
    assert isinstance(connection._mq_close_reason, StreamLostError)


def test_mq_connection_tries_each_rabbitmq_server(monkeypatch):
    attempted = []

    class _FakeConnection:
        is_closed = False

        def __init__(self, parameters, on_close_callback):
            attempted.append(parameters.host)
            if parameters.host == "unavailable":
                raise AMQPConnectionError("unavailable")
            self.on_close_callback = on_close_callback

    monkeypatch.setattr("tailucas_pylib.rabbit.pika.Connection", _FakeConnection)
    connection = MQConnection(
        name="test-mq-fallback",
        mq_server_address=["unavailable", "rabbitmq.example"],
        mq_exchange_name="home_automation",
    )
    try:
        connection._setup_connection()
    finally:
        connection.untrack()
    assert attempted == ["unavailable", "rabbitmq.example"]
    assert isinstance(connection._mq_connection, _FakeConnection)


def test_relay_uses_the_thread_safe_connection(monkeypatch):
    created = []

    class _FakeChannel:
        def __init__(self):
            self.exchanges = []

        def exchange_declare(self, **kwargs):
            self.exchanges.append(kwargs)

    class _FakeConnection:
        def __init__(self, parameters):
            self.parameters = parameters
            self.channel_instance = _FakeChannel()
            created.append(self)

        def channel(self):
            return self.channel_instance

    monkeypatch.setattr("tailucas_pylib.rabbit.pika.Connection", _FakeConnection)
    relay = RabbitMQRelay(
        zmq_url="inproc://test-relay",
        mq_server_address="rabbitmq.example",
        mq_exchange_name="home_automation",
        mq_topic_filter="event.#",
        mq_exchange_type="topic",
    )
    try:
        assert relay._mq_connection is created[0]
        assert created[0].channel_instance.exchanges == [
            {"exchange": "home_automation", "exchange_type": "topic"}
        ]
    finally:
        relay.untrack()


# -- consuming ---------------------------------------------------------------


def test_base_listener_forwards_the_body_unchanged():
    listener = _listener()
    listener.callback(None, _Method(), None, umsgpack.packb({"device_key": "Test Camera"}))
    assert listener.processor.sent == [{"sms": {"device_key": "Test Camera"}}]


def test_base_listener_does_not_log_the_body(caplog):
    listener = _listener()
    caplog.set_level("ERROR")
    listener.callback(None, _Method(), None, b"\xc1not-msgpack")
    records = [record for record in caplog.records if record.getMessage() == "Bad message"]
    assert records, "a body that cannot be unpacked must be reported"
    assert records[0].message_bytes == len(b"\xc1not-msgpack")
    assert "body" not in records[0].__dict__


def test_tracing_listener_sends_the_carrier_beside_the_payload():
    listener = _listener(TracingZMQListener)
    body = umsgpack.packb(
        {
            "device_key": "Test Camera",
            TRACEPARENT: TRACEPARENT_VALUE,
            BAGGAGE: "device.name=pool",
        }
    )
    listener.callback(None, _Method(), None, body)
    assert len(listener.processor.sent) == 1
    payload, carrier = listener.processor.sent[0]
    assert payload == {"sms": {"device_key": "Test Camera"}}
    assert carrier == {TRACEPARENT: TRACEPARENT_VALUE, BAGGAGE: "device.name=pool"}


def test_tracing_listener_forwards_a_non_mapping_body():
    listener = _listener(TracingZMQListener)
    listener.callback(None, _Method(), None, umsgpack.packb(["a", "b"]))
    assert listener.processor.sent == [{"sms": ["a", "b"]}]


def test_listener_queues_deliveries_for_the_listener_thread(monkeypatch):
    monkeypatch.setattr(threads, "shutting_down", False)
    listener = _listener()
    body = umsgpack.packb({"device_key": "Test Camera"})
    listener._on_message(None, _Method(), None, body)
    assert listener.processor.sent == []
    listener._drain_messages()
    assert listener.processor.sent == [{"sms": {"device_key": "Test Camera"}}]


def test_listener_raises_a_forwarding_failure_on_drain(monkeypatch):
    monkeypatch.setattr(threads, "shutting_down", False)

    class _FailingProcessor:
        def send_pyobj(self, _obj):
            raise ValueError("forward failed")

    listener = _listener()
    listener.processor = _FailingProcessor()
    listener._on_message(
        None, _Method(), None, umsgpack.packb({"device_key": "Test Camera"})
    )
    with pytest.raises(ValueError, match="forward failed"):
        listener._drain_messages()


def test_listener_reports_a_closed_channel(monkeypatch):
    monkeypatch.setattr(threads, "shutting_down", False)
    listener = _listener()
    listener._mq_channel = SimpleNamespace(is_closed=True)
    with pytest.raises(ResourceWarning, match="channel closed"):
        listener._raise_if_interrupted()


def test_listener_ignores_interruption_after_stop(monkeypatch):
    monkeypatch.setattr(threads, "shutting_down", False)
    listener = _listener()
    listener._mq_stopping = True
    listener._raise_if_interrupted()


# -- producing ---------------------------------------------------------------


def test_base_relay_publishes_the_payload_unchanged():
    relay = _relay(RabbitMQRelay)
    relay.process_message(_Socket(("event.notify.test", {"device_key": "Test Camera"})))
    exchange, routing_key, body = relay._mq_channel.published[0]
    assert exchange == "home_automation"
    assert routing_key == "event.notify.test"
    published = umsgpack.unpackb(body)
    assert published["device_key"] == "Test Camera"
    assert TRACEPARENT not in published


def test_tracing_relay_carries_the_context_forward():
    relay = _relay(TracingRabbitMQRelay)
    relay.process_message(
        _Socket(
            (
                "event.notify.test",
                {"device_key": "Test Camera"},
                {TRACEPARENT: TRACEPARENT_VALUE},
            )
        )
    )
    published = umsgpack.unpackb(relay._mq_channel.published[0][2])
    assert published[TRACEPARENT] == TRACEPARENT_VALUE
    assert published["device_key"] == "Test Camera"


def test_tracing_relay_accepts_the_element_form_without_a_carrier():
    relay = _relay(TracingRabbitMQRelay)
    relay.process_message(_Socket(("event.notify.test", {"device_key": "Test Camera"})))
    published = umsgpack.unpackb(relay._mq_channel.published[0][2])
    assert published["device_key"] == "Test Camera"
    assert TRACEPARENT not in published
