"""Tests for the RabbitMQ bridges that carry trace context (no broker, no network)."""

import pytest

pytest.importorskip("pika", reason="requires the 'mq' extra")
pytest.importorskip("umsgpack", reason="requires the 'mq' extra")

import umsgpack  # noqa: E402

from tailucas_pylib.rabbit import (  # noqa: E402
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
    return listener


def _relay(cls):
    """A relay without a broker connection: only message preparation is under test."""
    relay = cls.__new__(cls)
    relay._mq_config_exchange = "home_automation"
    relay._mq_channel = _Channel()
    return relay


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
