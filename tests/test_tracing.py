"""Tests for the W3C trace-context carrier helpers (pure: no network, no export)."""

import pytest

pytest.importorskip("opentelemetry", reason="requires the 'monitoring' extra")

from opentelemetry import trace  # noqa: E402

from tailucas_pylib.tracing import (  # noqa: E402
    BAGGAGE,
    TRACEPARENT,
    carrier_from_message,
    detach_carrier,
    extract_context,
    has_remote_parent,
    inject_context,
    inject_into,
    split_zmq_message,
)

TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736"
SPAN_ID = "00f067aa0ba902b7"
TRACEPARENT_VALUE = f"00-{TRACE_ID}-{SPAN_ID}-01"


def _active_span(span_id: str = SPAN_ID, trace_id: str = TRACE_ID):
    """Make a non-recording span current; the SDK is disabled in tests."""
    return trace.use_span(
        trace.NonRecordingSpan(
            trace.SpanContext(
                trace_id=int(trace_id, 16),
                span_id=int(span_id, 16),
                is_remote=False,
                trace_flags=trace.TraceFlags(0x01),
            )
        ),
        end_on_exit=False,
    )


# -- reading a carrier -------------------------------------------------------


def test_carrier_is_read_from_the_top_level_only():
    assert carrier_from_message({TRACEPARENT: TRACEPARENT_VALUE}) == {TRACEPARENT: TRACEPARENT_VALUE}
    # a listener envelope buries a body carrier; guessing at it is how a receive
    # span goes missing, so it must not happen here
    assert carrier_from_message({"sms": {TRACEPARENT: TRACEPARENT_VALUE}}) == {}


def test_an_empty_traceparent_is_not_a_carrier():
    # a producer with no active span still sends the key, as an empty string
    assert carrier_from_message({TRACEPARENT: "", BAGGAGE: ""}) == {}


def test_baggage_travels_with_the_carrier():
    carrier = {TRACEPARENT: TRACEPARENT_VALUE, BAGGAGE: "device.name=pool"}
    assert carrier_from_message(carrier) == carrier


def test_a_non_mapping_is_not_a_carrier():
    assert carrier_from_message(None) == {}
    assert carrier_from_message(["traceparent"]) == {}


# -- the ZMQ envelope --------------------------------------------------------


def test_a_tracing_listener_pair_is_split():
    payload = {"sms": {"active_input": {"device_key": "Test Camera"}}}
    assert split_zmq_message((payload, {TRACEPARENT: TRACEPARENT_VALUE})) == (
        payload,
        {TRACEPARENT: TRACEPARENT_VALUE},
    )


def test_a_plain_message_is_its_own_payload():
    body = {TRACEPARENT: TRACEPARENT_VALUE, "inputs": []}
    payload, carrier = split_zmq_message({"input": body})
    assert payload == {"input": body}
    # the carrier inside the body belongs to the body, not to the envelope
    assert carrier == {}


def test_a_tuple_that_is_not_a_payload_pair_is_left_alone():
    payload = ("switches", {"device_key": "Inverter"})
    assert split_zmq_message(payload) == (payload, {})


def test_detach_carrier_removes_only_the_carrier():
    payload, carrier = detach_carrier({TRACEPARENT: TRACEPARENT_VALUE, BAGGAGE: "a=b", "active_input": {}})
    assert payload == {"active_input": {}}
    assert carrier == {TRACEPARENT: TRACEPARENT_VALUE, BAGGAGE: "a=b"}


def test_detach_carrier_leaves_a_body_without_one_untouched():
    body = {"active_input": {"device_key": "Pool Camera"}}
    detached, carrier = detach_carrier(body)
    assert detached == body
    assert carrier == {}


# -- parenting ---------------------------------------------------------------


def test_a_valid_carrier_is_a_remote_parent():
    context = extract_context({TRACEPARENT: TRACEPARENT_VALUE})
    assert has_remote_parent(context)
    assert context is not None
    span_context = trace.get_current_span(context).get_span_context()
    assert span_context.is_remote
    assert format(span_context.trace_id, "032x") == TRACE_ID
    assert format(span_context.span_id, "016x") == SPAN_ID


@pytest.mark.parametrize(
    "value",
    [
        "",
        "not-a-traceparent",
        "00-00000000000000000000000000000000-0000000000000000-01",
    ],
)
def test_an_unusable_carrier_has_no_parent(value):
    assert not has_remote_parent(extract_context({TRACEPARENT: value}))


def test_an_absent_carrier_has_no_parent():
    assert extract_context(None) is not None  # an empty context, not None
    assert not has_remote_parent(extract_context(None))
    assert not has_remote_parent(extract_context({}))


# -- writing a carrier -------------------------------------------------------


def test_inject_context_serialises_the_current_span():
    with _active_span():
        assert inject_context() == {TRACEPARENT: TRACEPARENT_VALUE}


def test_inject_context_without_a_span_is_empty():
    assert inject_context() == {}


def test_inject_into_writes_the_carrier_into_the_message():
    message: dict[str, object] = {"device_key": "Test Camera"}
    with _active_span():
        inject_into(message)
    assert message[TRACEPARENT] == TRACEPARENT_VALUE
    assert message["device_key"] == "Test Camera"
