"""OpenTelemetry helpers shared by the applications.

Two groups live here:

* :func:`record_exception` / :func:`shutdown` — span error reporting and a
  guarded provider flush, both no-ops when the SDK is absent or disabled.
* W3C trace-context carrier helpers — the transport-neutral plumbing that lets a
  message carry its trace across a boundary: ``carrier_from_message``,
  ``split_zmq_message``, ``detach_carrier``, ``extract_context``,
  ``has_remote_parent``, ``inject_context`` and ``inject_into``.

The carrier helpers are the single implementation of a rule every application
otherwise re-derives: a producer injects the context into the carrier, a consumer
extracts it and parents its span, and a forwarder re-injects a refreshed context.
The RabbitMQ bridges in ``tailucas_pylib.rabbit`` (``TracingZMQListener``,
``TracingRabbitMQRelay``) are built on them.

OpenTelemetry is the optional ``monitoring`` extra, so the import is guarded: the
carrier functions that only read or reshape a dict keep working, and the ones that
need the API degrade to "no parent" / "no carrier" rather than raising.
"""

from __future__ import annotations

import contextlib
from collections.abc import Mapping, MutableMapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover - annotations only
    from opentelemetry.context import Context

try:  # pragma: no cover - exercised by the extras matrix, not the default env
    from opentelemetry import context as otel_context
    from opentelemetry import propagate, trace
except ImportError:  # pragma: no cover - only without the monitoring extra
    otel_context = propagate = trace = None  # type: ignore[assignment]

#: The carrier keys of a W3C Trace Context. Everything else is payload.
TRACEPARENT = "traceparent"
BAGGAGE = "baggage"
CARRIER_KEYS: tuple[str, ...] = (TRACEPARENT, BAGGAGE)


def record_exception(exc: BaseException) -> None:
    """Record an exception on the current OpenTelemetry span.

    This is a no-op when OpenTelemetry is not installed or when the SDK is
    disabled, since the API returns no-op spans/providers in those cases.
    """
    if trace is None:
        return
    span = trace.get_current_span()
    span.set_attribute("error.type", exc.__class__.__name__)
    span.set_status(trace.Status(trace.StatusCode.ERROR))
    span.record_exception(exc)


def carrier_from_message(message: Mapping[str, Any] | None) -> dict[str, str]:
    """The W3C carrier a message carries at its top level, if any.

    An empty value is not a carrier: a producer without an active span (a
    heartbeat, a test with telemetry off) sends ``traceparent: ""`` so the key is
    always present, and treating that as usable would make a consumer try to
    parent on nothing.
    """
    if not isinstance(message, Mapping):
        return {}
    return {key: str(message[key]) for key in CARRIER_KEYS if message.get(key)}


def split_zmq_message(received: Any) -> tuple[Any, dict[str, str]]:
    """Separate a ZMQ-delivered payload from its carrier.

    ``TracingZMQListener`` sends ``(payload, carrier)`` so the device payload is
    never mutated by the transport. A plain mapping is read as a payload that may
    carry the context itself — a producer that still puts it in the body.
    """
    if (
        isinstance(received, tuple)
        and len(received) == 2
        and isinstance(received[0], Mapping)
        and isinstance(received[1], Mapping)
    ):
        payload, carrier = received
        return payload, carrier_from_message(carrier)
    return received, carrier_from_message(received)


def detach_carrier(body: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    """Remove the W3C carrier from a decoded message body.

    The body is the carrier for transports that have no metadata channel of their
    own (a MessagePack payload with no AMQP headers). Removing it here gives the
    in-process hop exactly one source of trace context, so nothing downstream can
    re-parent on a stale value.
    """
    carrier = carrier_from_message(body)
    if not carrier:
        return dict(body), {}
    return {key: value for key, value in body.items() if key not in CARRIER_KEYS}, carrier


def extract_context(carrier: Mapping[str, Any] | None) -> Context | None:
    """The parent context a carrier names, or ``None`` when it names none.

    A malformed or all-zero ``traceparent`` is ignored by the propagator, so the
    result is an empty context; :func:`has_remote_parent` is the test for that. A
    caller that starts a span from an empty context starts a root span, which is
    the intended behaviour for an untraced message.
    """
    if propagate is None:
        return None
    return propagate.extract(carrier_from_message(carrier))


def has_remote_parent(context: Context | None) -> bool:
    """True when ``context`` holds a valid, non-zero span context."""
    if trace is None or context is None:
        return False
    return trace.get_current_span(context).get_span_context().is_valid


def inject_context(context: Context | None = None) -> dict[str, str]:
    """Return a carrier for ``context`` (default: the current context).

    The returned dict is what a message carries across a boundary. With no active
    span it is empty, so a consumer knows there is nothing to parent on.
    """
    if propagate is None:
        return {}
    carrier: dict[str, str] = {}
    propagate.inject(carrier, context=context)
    return carrier


def inject_into(message: MutableMapping[str, Any], context: Context | None = None) -> None:
    """Write the trace context of ``context`` into ``message`` in place."""
    for key, value in inject_context(context).items():
        message[key] = value


def shutdown() -> None:
    """Shut down the OpenTelemetry providers so pending telemetry is flushed.

    Intended to be called during application shutdown so that pending telemetry
    is flushed before the process exits. Each provider is shut down defensively
    so that a partially configured or disabled SDK cannot break shutdown.
    """
    try:
        from opentelemetry import metrics, trace
        from opentelemetry._logs import get_logger_provider
    except ImportError:
        return
    with contextlib.suppress(Exception):
        trace.get_tracer_provider().shutdown()  # type: ignore[attr-defined]
    with contextlib.suppress(Exception):
        metrics.get_meter_provider().shutdown()  # type: ignore[attr-defined]
    with contextlib.suppress(Exception):
        get_logger_provider().shutdown()  # type: ignore[attr-defined]
