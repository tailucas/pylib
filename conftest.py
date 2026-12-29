import os
import time

import pytest

# Test-suite determinism: the tests assume UTC as the local timezone and the
# library's default application name, regardless of the ambient environment.
os.environ["TZ"] = "UTC"
if hasattr(time, "tzset"):  # not available on Windows
    time.tzset()
os.environ["APP_NAME"] = "test"

# Disable the OpenTelemetry SDK during tests; otherwise the gRPC exporters
# attempt to reach localhost:4317 and emit noisy "Connection refused" errors.
os.environ["OTEL_SDK_DISABLED"] = "true"


@pytest.fixture
def require_onepassword():
    """Skip tests needing live 1Password when credentials are not available."""
    from tailucas_pylib.creds import Creds

    try:
        creds = Creds()
    except ImportError:
        pytest.skip("1Password client libraries are not installed")
    if creds.connect_client is None and creds.service_client is None:
        pytest.skip("1Password credentials are not available")
    return creds
