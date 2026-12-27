import logging

import umsgpack as msgpack

from . import log
from .datetime import make_iso_timestamp


def make_payload(timestamp=None, data=None, pack=True):
    payload = {"timestamp": make_iso_timestamp(timestamp=timestamp)}
    if data is not None:
        try:
            has_data = len(data) > 0
        except TypeError:
            has_data = bool(data)
        if has_data:
            if isinstance(data, dict):
                payload.update(data)
            else:
                payload["data"] = data
    if pack:
        packed = msgpack.packb(payload)
        # never log the payload itself: a camera event is an entire frame
        if log.level == logging.DEBUG:
            log.debug(
                "Payload created",
                extra={"payload_bytes": len(packed), "payload_keys": len(payload)},
            )
        return packed
    if log.level == logging.DEBUG:
        log.debug("Payload created", extra={"payload_keys": len(payload)})
    return payload
