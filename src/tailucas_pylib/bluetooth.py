from . import log
from .process import exec_cmd
from .tracing import record_exception


def bluetooth_init():
    # first test for a Bluetooth adaptor and format this type of output
    # Devices:
    # hci0    00:09:DD:50:17:18
    out, err, rc = exec_cmd(["hcitool", "dev"])
    if rc != 0 or out is None:
        raise RuntimeError(f"Cannot query hcitool to find Bluetooth adaptors: {out} {err}")
    hcitool = out.decode().rstrip().split("\n")
    if len(hcitool) < 2:
        raise RuntimeError("No Bluetooth adaptors found using hcitool.")
    for line in hcitool[1:]:
        adapter = " ".join(line.split())
        log.debug("Bluetooth adaptor found", extra={"adapter": adapter})


def l2ping(owner, device):
    log.debug("l2ping started", extra={"owner": owner, "device": device})
    out, err, rc = exec_cmd(["sudo", "/usr/bin/l2ping", "-t1", "-c1", device])
    l2pingo = None
    if out is not None:
        l2pingo = out.decode()
    else:
        raise RuntimeError(f"Cannot perform l2ping of {owner} @ {device}: {err}")
    if rc == 0:
        log.debug("l2ping completed", extra={"output": l2pingo})
        return l2pingo
    else:
        log.debug(
            "l2ping exited non-zero",
            extra={
                "exit_code": rc,
                "output": l2pingo,
                "error": err.decode(errors="replace") if err else "",
            },
        )
    return None


def ping_bluetooth_devices(owner_device_list):
    owner_devices = []
    ping_response = {}
    try:
        log.debug("Owner device list received", extra={"owner_device_list": owner_device_list})
        if isinstance(owner_device_list, str):
            owner_device_string = owner_device_list.split(",")
            for ods in owner_device_string:
                od = ods.split(";")
                owner_devices.append((od[0], od[1]))
        elif isinstance(owner_device_list, tuple):
            owner_devices.append(owner_device_list)
        elif isinstance(owner_device_list, list):
            owner_devices = owner_device_list
        else:
            raise Exception(
                f"Unsupported type {type(owner_device_list)} for parameters {owner_device_list}."
            )
        log.debug("l2ping using owner devices", extra={"owner_devices": owner_devices})
        for owner, device in owner_devices:
            sample_value = l2ping(owner, device)
            log.debug(
                "ping response",
                extra={"owner": owner, "device": device, "sample_value": sample_value},
            )
            if sample_value:
                ping_response[owner] = sample_value
    except Exception as e:
        log.exception("ping_bluetooth_devices")
        record_exception(e)
        raise

    if len(ping_response) > 0:
        return ping_response
    return None
