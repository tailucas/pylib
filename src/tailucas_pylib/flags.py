from . import log

_creds = None  # type: ignore


def is_flag_enabled(flag_name: str) -> bool:
    """
    Check if a feature flag is enabled.

    Args:
        flag_name (str): The name of the feature flag to check.

    Returns:
        bool: True if the feature flag is enabled, False otherwise.
    """
    global _creds
    if _creds is None:
        from .creds import Creds  # type: ignore

        creds = Creds()  # type: ignore
        creds.validate_creds()  # type: ignore
        _creds = creds
    flag_value = (_creds.get_creds(f"flags/{flag_name}/value") or "").strip().lower()
    is_enabled = flag_value in ["true", "1", "yes"]
    log.debug(
        "Feature flag evaluated",
        extra={"flag_name": flag_name, "flag_value": flag_value, "enabled": is_enabled},
    )
    return is_enabled
