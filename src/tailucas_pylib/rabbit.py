import queue
import threading
from collections.abc import Mapping

import pika
import umsgpack as msgpack
import zmq
from pika.exceptions import (
    AMQPConnectionError,
    ConnectionClosedByBroker,
    StreamLostError,
)
from sentry_sdk.integrations.logging import ignore_logger
from umsgpack import UnpackException

from . import log, threads
from .app import AppThread
from .data import make_payload
from .handler import exception_handler
from .tracing import detach_carrier, extract_context, inject_into

ignore_logger("pika.adapters.base_connection")
ignore_logger("pika.adapters.select_connection")
ignore_logger("pika.adapters.thread_safe_connection")
ignore_logger("pika.channel")
ignore_logger("pika.adapters.utils.io_services_utils")

BLOCKED_CONNECTION_TIMEOUT = 5
PUBLISH_RETRIES = 3

#: Returned by ``ZMQListener._decode`` for a body that cannot be unpacked, so a
#: valid payload that legitimately unpacks to ``None`` is still forwarded.
_DECODE_FAILED = object()


class MQConnection(AppThread):
    def __init__(
        self,
        name,
        mq_server_address,
        mq_exchange_name,
        mq_topic_filter="#",
        mq_exchange_type="topic",
        mq_arguments=None,
    ):
        AppThread.__init__(self, name=name)

        if isinstance(mq_server_address, str):
            self._mq_server_list = [mq_server_address]
        elif isinstance(mq_server_address, list):
            self._mq_server_list = mq_server_address
        else:
            raise AssertionError(f"Unsupported argument type: {mq_server_address}")

        pika_parameters = []
        for source in self._mq_server_list:
            pika_parameters.append(
                pika.ConnectionParameters(
                    host=source, blocked_connection_timeout=BLOCKED_CONNECTION_TIMEOUT
                )
            )
        self._pika_parameters = tuple(pika_parameters)

        self._mq_exchange_name = mq_exchange_name
        self._mq_topic_filter = mq_topic_filter
        self._mq_exchange_type = mq_exchange_type
        self._mq_arguments = mq_arguments

        self._mq_connection = None
        self._mq_channel = None
        self._mq_queue_name = None
        self._mq_close_reason = None
        self._mq_closed = threading.Event()
        self._mq_stopping = False

    def _basic_publish(
        self, routing_key, event_payload, close_channel=False, close_connection=False
    ):
        success = False
        tries = 1
        while tries <= PUBLISH_RETRIES:
            try:
                self._setup_channel()
            except AMQPConnectionError as e:
                raise ResourceWarning(
                    f"Problem setting up connection or channel: {repr(e)}."
                ) from e
            try:
                message_body = make_payload(data=event_payload)
                log.debug(
                    "Sending message to exchange",
                    extra={
                        "message_bytes": len(message_body),
                        "exchange_name": self._mq_exchange_name,
                        "routing_key": routing_key,
                        "queue_name": self._mq_queue_name,
                    },
                )
                self._mq_channel.basic_publish(  # type: ignore
                    exchange=self._mq_exchange_name,
                    routing_key=routing_key,
                    body=message_body,  # type: ignore
                )
                success = True
                # exit loop
                break
            except StreamLostError as e:
                # try again
                if tries < PUBLISH_RETRIES:
                    log.debug("Retrying on lost stream during publish", extra={"error": str(e)})
                else:
                    raise RuntimeWarning("Publish failure after retry.") from e
            except ConnectionClosedByBroker as e:
                raise ResourceWarning() from e
            finally:
                if close_channel or not success:
                    log.debug(
                        "Closing potentially stale channel", extra={"successful_attempt": success}
                    )
                    self._close_channel()
                    if tries > 1 and (close_connection or not success):
                        log.debug(
                            "Closing potentially stale connection",
                            extra={"successful_attempt": success},
                        )
                        self._close_connection()
                tries += 1
        if not success:
            raise AssertionError("No success after publish attempt.")

    def _on_connection_closed(self, connection, reason):
        if connection is not self._mq_connection:
            return
        self._mq_close_reason = reason
        self._mq_closed.set()

    def _setup_connection(self):
        if self._mq_connection is None or self._mq_connection.is_closed:
            if self._mq_connection:
                log.debug("Recreating RabbitMQ connection...")
            self._mq_connection = None
            self._mq_close_reason = None
            self._mq_closed.clear()
            errors: list[Exception] = []
            for parameters in self._pika_parameters:
                try:
                    self._mq_connection = pika.Connection(
                        parameters=parameters,
                        on_close_callback=self._on_connection_closed,
                    )
                    break
                except (AMQPConnectionError, TimeoutError) as e:
                    errors.append(e)
            if self._mq_connection is None:
                if errors and isinstance(errors[-1], AMQPConnectionError):
                    raise errors[-1]
                if errors:
                    raise AMQPConnectionError(str(errors[-1])) from errors[-1]
                raise AMQPConnectionError("No RabbitMQ server parameters configured")

    def _setup_channel(self):
        self._setup_connection()
        if self._mq_channel is None or self._mq_channel.is_closed:
            if self._mq_channel:
                log.debug("Recreating RabbitMQ channel...")
            self._mq_channel = self._mq_connection.channel()  # type: ignore
            self._mq_channel.exchange_declare(
                exchange=self._mq_exchange_name,
                exchange_type=self._mq_exchange_type,
                arguments=self._mq_arguments,
            )
            mq_result = self._mq_channel.queue_declare("", exclusive=True)
            self._mq_queue_name = mq_result.method.queue
            log.debug(
                "Using RabbitMQ server(s)",
                extra={
                    "server_list": self._mq_server_list,
                    "exchange_type": self._mq_exchange_type,
                    "exchange_name": self._mq_exchange_name,
                    "queue_name": self._mq_queue_name,
                },
            )

    def _close_connection(self):
        if self._mq_connection and self._mq_connection.is_open:
            log.debug("Closing RabbitMQ connection...")
            try:
                self._mq_connection.close()
            except Exception:
                log.debug(self.__class__.__name__, exc_info=True)

    def _close_channel(self):
        if self._mq_channel and self._mq_channel.is_open:
            log.debug("Closing RabbitMQ channel...")
            try:
                self._mq_channel.close()
            except Exception:
                log.debug(self.__class__.__name__, exc_info=True)

    def stop(self):
        self._mq_stopping = True
        self._mq_closed.set()
        self._close_channel()
        self._close_connection()


class ZMQListener(MQConnection):
    def __init__(
        self,
        zmq_url,
        mq_server_address,
        mq_exchange_name,
        mq_topic_filter,
        mq_exchange_type,
    ):
        MQConnection.__init__(
            self,
            name=f"{self.__class__.__name__} ({zmq_url})",
            mq_server_address=mq_server_address,
            mq_exchange_name=mq_exchange_name,
            mq_topic_filter=mq_topic_filter,
            mq_exchange_type=mq_exchange_type,
        )
        self._zmq_url = zmq_url
        self._mq_messages: queue.Queue[tuple[object, object, object, bytes]] = queue.Queue()

    def _setup_channel(self):
        MQConnection._setup_channel(self)
        self._mq_channel.queue_bind(  # type: ignore
            exchange=self._mq_exchange_name,
            queue=self._mq_queue_name,
            routing_key=self._mq_topic_filter,
        )
        self._mq_channel.basic_consume(  # type: ignore
            queue=self._mq_queue_name, on_message_callback=self._on_message, auto_ack=True
        )

    def _on_message(self, ch, method, properties, body):
        # pika dispatches deliveries on its own worker thread; forward from the
        # listener thread so the ZMQ socket is only used by its owning thread.
        self._mq_messages.put((ch, method, properties, body))

    def _drain_messages(self):
        while True:
            try:
                message = self._mq_messages.get_nowait()
            except queue.Empty:
                return
            self.callback(*message)

    def _raise_if_interrupted(self):
        if threads.shutting_down or self._mq_stopping:
            return
        reason = self._mq_close_reason
        if reason is not None:
            raise ResourceWarning(f"Consumer interrupted: {repr(reason)}") from reason
        raise ResourceWarning("Consumer interrupted: channel closed")

    def _wait_for_consumer(self):
        while not threads.shutting_down:
            if self._mq_stopping:
                break
            try:
                message = self._mq_messages.get(timeout=1)
            except queue.Empty:
                if (
                    self._mq_closed.is_set()
                    or self._mq_channel is None
                    or self._mq_channel.is_closed
                ):
                    break
                continue
            self.callback(*message)
        if not threads.shutting_down and not self._mq_stopping:
            self._drain_messages()
        self._raise_if_interrupted()

    # noinspection PyBroadException
    def run(self):
        with exception_handler(
            connect_url=self._zmq_url, and_raise=False, shutdown_on_error=True
        ) as zmq_socket:
            self.processor = zmq_socket
            try:
                self._setup_channel()
                log.debug("Ready for RabbitMQ messages.")
                self._wait_for_consumer()
            except (
                AMQPConnectionError,
                ConnectionClosedByBroker,
                StreamLostError,
            ) as e:
                # handled error due to already shutting down
                raise ResourceWarning(f"Consumer interrupted: {repr(e)}") from e
            finally:
                log.debug("RabbitMQ listener has finished.")

    def _decode(self, topic, body):
        """Unpack one RabbitMQ body, or log (without the body) and report failure."""
        try:
            return msgpack.unpackb(body)
        except UnpackException:
            # never log the body: a camera event is an entire frame
            log.exception("Bad message", extra={"topic": topic, "message_bytes": len(body)})
            return _DECODE_FAILED

    def _forward(self, topic_parts, device_event):
        """Hand one decoded event to the in-process pipeline."""
        self.processor.send_pyobj({topic_parts[2]: device_event})

    def callback(self, ch, method, properties, body):
        topic = method.routing_key
        log.debug("Message received", extra={"topic": topic, "message_bytes": len(body)})
        topic_parts = topic.split(".")
        if len(topic_parts) < 3:
            log.debug(
                "Ignoring non-routable message due to unsufficient topic parts",
                extra={"topic": topic},
            )
            return
        if topic_parts[1] not in ["heartbeat", "leader"]:
            log.debug("Device event on topic", extra={"topic": topic})
        device_event = self._decode(topic, body)
        if device_event is _DECODE_FAILED:
            return
        try:
            self._forward(topic_parts, device_event)
        except Exception as e:
            log.debug(self.__class__.__name__, exc_info=True)
            if not threads.shutting_down:
                raise e


class TracingZMQListener(ZMQListener):
    """``ZMQListener`` that keeps the W3C carrier beside the payload, not inside it.

    The base listener forwards ``{<topic>: <body>}`` and leaves the carrier where
    the producer put it — inside the body — so a consumer that looks for a
    top-level ``traceparent`` silently loses the trace. This variant removes the
    carrier from the body and forwards ``({<topic>: <payload>}, carrier)``, which
    ``tailucas_pylib.tracing.split_zmq_message`` splits on the other side.

    A body that is not a mapping has no carrier to detach and is forwarded
    unchanged.
    """

    def _forward(self, topic_parts, device_event):
        if not isinstance(device_event, Mapping):
            super()._forward(topic_parts, device_event)
            return
        payload, carrier = detach_carrier(device_event)
        self.processor.send_pyobj(({topic_parts[2]: payload}, carrier))


class RabbitMQRelay(AppThread):
    def __init__(
        self,
        zmq_url,
        mq_server_address,
        mq_exchange_name,
        mq_topic_filter,
        mq_exchange_type,
    ):
        AppThread.__init__(self, name=f"{self.__class__.__name__} ({zmq_url})")
        self._source_zmq_url = zmq_url
        self._source_socket_type = zmq.PULL

        self._mq_config_server = mq_server_address
        self._mq_connection = pika.Connection(
            parameters=pika.ConnectionParameters(
                host=self._mq_config_server,
                blocked_connection_timeout=BLOCKED_CONNECTION_TIMEOUT,
            )
        )
        self._mq_channel = self._mq_connection.channel()
        self._mq_config_exchange = mq_exchange_name
        self._mq_exchange_type = mq_exchange_type
        self._mq_channel.exchange_declare(
            exchange=self._mq_config_exchange, exchange_type=self._mq_exchange_type
        )
        self._mq_device_topic = mq_topic_filter

    @property
    def device_topic(self):
        return self._mq_device_topic

    def close(self):
        self._mq_connection.close()

    def prepare(self, event_payload, carrier=None):
        """Return the payload to publish; a subclass may add a trace carrier.

        ``carrier`` is the third element of a ``(topic, payload, carrier)``
        message and is ``None`` for the plain two-element form.
        """
        return event_payload

    def process_message(self, zmq_socket):
        received = zmq_socket.recv_pyobj()
        carrier = None
        if isinstance(received, tuple) and len(received) == 3:
            event_topic, event_payload, carrier = received
        else:
            event_topic, event_payload = received
        event_payload = self.prepare(event_payload, carrier)
        try:
            self._mq_channel.basic_publish(
                exchange=self._mq_config_exchange,
                routing_key=event_topic,
                body=make_payload(data=event_payload),  # type: ignore
            )
        except (ConnectionClosedByBroker, StreamLostError) as e:
            raise ResourceWarning() from e

    def startup(self):
        log.debug(
            "Using RabbitMQ server",
            extra={
                "server_address": self._mq_config_server,
                "exchange_type": self._mq_exchange_type,
                "device_topic": self._mq_device_topic,
                "exchange_name": self._mq_config_exchange,
            },
        )

    def run(self):
        self.startup()
        with exception_handler(
            connect_url=self._source_zmq_url,
            socket_type=self._source_socket_type,
            and_raise=False,
            shutdown_on_error=True,
        ) as zmq_socket:
            while not threads.shutting_down:
                self.process_message(zmq_socket=zmq_socket)


class TracingRabbitMQRelay(RabbitMQRelay):
    """``RabbitMQRelay`` that carries the trace context forward with the payload.

    A producer stage hands the relay ``(topic, payload, carrier)``, where the
    carrier is the context of the work that produced the payload. The relay
    extracts that context and writes it back into the body, so the next consumer
    parents on the producing span instead of starting an unrelated trace.

    With no carrier the current context is used, and with no active span the body
    is published unchanged — an untraced message stays untraced rather than
    acquiring a partial one.
    """

    def prepare(self, event_payload, carrier=None):
        if not isinstance(event_payload, Mapping):
            return event_payload
        payload = dict(event_payload)
        inject_into(payload, extract_context(carrier) if carrier else None)
        return payload
