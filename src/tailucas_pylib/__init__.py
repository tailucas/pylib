import locale
import logging
import logging.handlers
import os
import os.path
import socket
import sys
from configparser import ConfigParser
from locale import Error as LocaleError
from logging import Handler, Logger
from os import getenv
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import sentry_sdk
from pythonjsonlogger.json import JsonFormatter
from sentry_sdk.integrations.logging import ignore_logger

APP_NAME = getenv("APP_NAME", "test")
WORK_DIR = getenv("WORK_DIR", "/opt/app")
DEVICE_NAME = getenv("DEVICE_NAME")
DEVICE_NAME_BASE = None

log: Logger = logging.getLogger(APP_NAME)
try:
    log_level_name = os.environ["LOG_LEVEL"]
    log.setLevel(log_level_name.upper())
except KeyError:
    pass

log_handler: Handler = None  # type: ignore
syslog_server = None
_syslog_warning = None
_syslog_warning_extra = None
try:
    syslog_address = os.environ["SYSLOG_ADDRESS"]
    syslog_server = urlparse(syslog_address)
except KeyError:
    pass
if syslog_server and len(syslog_server.netloc) > 0:
    protocol = None
    if syslog_server.scheme == "udp":
        protocol = socket.SOCK_DGRAM
    if syslog_server.hostname is not None and syslog_server.port is not None:
        log_handler = logging.handlers.SysLogHandler(
            address=(syslog_server.hostname, syslog_server.port), socktype=protocol
        )
        # only INFO to syslog
        log_handler.addFilter(lambda record: record.levelno >= logging.INFO)
    else:
        _syslog_warning = "Invalid SYSLOG_ADDRESS: hostname or port is missing."
        _syslog_warning_extra = {"syslog_address": syslog_address}

# define the log format
formatter = JsonFormatter(
    "{asctime}{name}{levelname}{message}{exc_info}{stack_info}",
    style="{",
    rename_fields={
        "asctime": "timestamp",
        "name": "logger",
        "levelname": "level",
    },
    datefmt="%Y-%m-%dT%H:%M:%S%z",
    json_default=str,  # coerce bytes/datetime/POJOs safely instead of crashing
)

if log_handler:
    log_handler.setFormatter(formatter)
    log.addHandler(log_handler)
else:
    stdout_handler = logging.StreamHandler(stream=sys.stdout)
    stdout_handler.setFormatter(formatter)
    stdout_handler.addFilter(lambda record: record.levelno < logging.ERROR)
    log.addHandler(stdout_handler)

    # Route ERROR and above to stderr
    stderr_handler = logging.StreamHandler(stream=sys.stderr)
    stderr_handler.setFormatter(formatter)
    stderr_handler.addFilter(lambda record: record.levelno >= logging.ERROR)
    log.addHandler(stderr_handler)


if syslog_server:
    log.debug(
        "Logging will be sent directly to remote address",
        extra={"syslog_address": syslog_address},
    )
elif _syslog_warning:
    log.debug(_syslog_warning, extra=_syslog_warning_extra)

# Sentry

sentry_sdk.init(send_default_pii=True)

# OTEL is optional: only the `monitoring` extra installs it. A credentials-only
# install (`tailucas-pylib[creds]`, e.g. the dot_env tool on a deployment host)
# imports this package as well, so the exporters are set up behind a check
# instead of being imported unconditionally.
_OTEL_EXPORTER_LOGGERS = (
    "opentelemetry.exporter.otlp.proto.http.log_exporter",
    "opentelemetry.exporter.otlp.proto.http.metric_exporter",
    "opentelemetry.exporter.otlp.proto.http.trace_exporter",
    "opentelemetry.exporter.otlp.proto.grpc.log_exporter",
    "opentelemetry.exporter.otlp.proto.grpc.metric_exporter",
    "opentelemetry.exporter.otlp.proto.grpc.trace_exporter",
)


def otel_available() -> bool:
    """True when the optional `monitoring` extra is installed."""
    try:
        import opentelemetry.sdk  # noqa: F401
    except ImportError:
        return False
    return True


def setup_telemetry() -> None:
    """Configure OTLP export for traces, metrics and logs.

    Everything the SDK needs is imported here, not at module scope: a process
    that only needs credentials must not require the `monitoring` extra.
    """
    from opentelemetry import metrics, trace
    from opentelemetry.logs import set_logger_provider
    from opentelemetry.sdk.logs import LoggerProvider

    logging_handler_cls: Any
    try:
        from opentelemetry.instrumentation.logging.handler import LoggingHandler

        logging_handler_cls = LoggingHandler
    except ImportError:  # instrumentation package not installed
        logging_handler_cls = None
    from opentelemetry.sdk.logs.export import BatchLogRecordProcessor
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    # The exporters log their own transport failures. Sentry is initialised above
    # with PII on, so each of those records would become an event; a collector
    # that is briefly unreachable must not page anyone. Both protocols are
    # ignored because OTEL_EXPORTER_OTLP_PROTOCOL selects between them at run
    # time.
    for exporter_logger in _OTEL_EXPORTER_LOGGERS:
        ignore_logger(exporter_logger)

    otel_protocol = os.environ.get("OTEL_EXPORTER_OTLP_PROTOCOL", "grpc").strip().lower()

    # A missing endpoint is the difference between "telemetry is collected" and
    # "every export is refused by 127.0.0.1" (the SDK default). Warn only when
    # the process declares a service identity: the CLI tools import this package
    # too and have nothing to export, so they must stay quiet.
    _otel_endpoint_configured = any(
        os.environ.get(key, "").strip()
        for key in (
            "OTEL_EXPORTER_OTLP_ENDPOINT",
            "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT",
            "OTEL_EXPORTER_OTLP_METRICS_ENDPOINT",
            "OTEL_EXPORTER_OTLP_LOGS_ENDPOINT",
        )
    )
    _otel_service_identity = any(
        os.environ.get(key, "").strip() for key in ("OTEL_SERVICE_NAME", "OTEL_RESOURCE_ATTRIBUTES")
    )
    if not _otel_endpoint_configured and _otel_service_identity:
        log.warning(
            "No OTLP endpoint configured; the exporter will use the SDK default (localhost)",
            extra={"protocol": otel_protocol},
        )
    span_exporter: Any
    metric_exporter: Any
    log_exporter: Any
    if otel_protocol == "grpc":
        from opentelemetry.exporter.otlp.proto.grpc.log_exporter import (
            OTLPLogExporter as GrpcOTLPLogExporter,
        )
        from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import (
            OTLPMetricExporter as GrpcOTLPMetricExporter,
        )
        from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import (
            OTLPSpanExporter as GrpcOTLPSpanExporter,
        )

        span_exporter = GrpcOTLPSpanExporter()
        metric_exporter = GrpcOTLPMetricExporter()
        log_exporter = GrpcOTLPLogExporter()
    elif otel_protocol == "http/protobuf":
        from opentelemetry.exporter.otlp.proto.http.log_exporter import (
            OTLPLogExporter as HttpOTLPLogExporter,
        )
        from opentelemetry.exporter.otlp.proto.http.metric_exporter import (
            OTLPMetricExporter as HttpOTLPMetricExporter,
        )
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
            OTLPSpanExporter as HttpOTLPSpanExporter,
        )

        span_exporter = HttpOTLPSpanExporter()
        metric_exporter = HttpOTLPMetricExporter()
        log_exporter = HttpOTLPLogExporter()
    else:
        raise ValueError(
            f"Unsupported OTEL_EXPORTER_OTLP_PROTOCOL {otel_protocol!r}: "
            f"expected 'grpc' or 'http/protobuf'"
        )
    log.debug(
        "Configuring OpenTelemetry export",
        extra={"protocol": otel_protocol},
    )
    # service.name comes from OTEL_SERVICE_NAME via the SDK's resource detector;
    # an explicit attribute would override it (and an empty value would become
    # "unknown_service"). OTEL_RESOURCE_ATTRIBUTES is honored the same way.
    resource = Resource.create(
        {
            "service.instance.id": APP_NAME,
        }
    )
    # traces
    tracer_provider = TracerProvider(resource=resource)
    tracer_provider.add_span_processor(BatchSpanProcessor(span_exporter))
    trace.set_tracer_provider(tracer_provider)
    # metrics
    meter_provider = MeterProvider(
        resource=resource,
        metric_readers=[PeriodicExportingMetricReader(metric_exporter)],
    )
    metrics.set_meter_provider(meter_provider)
    # logs
    logger_provider = LoggerProvider(resource=resource)
    logger_provider.add_log_record_processor(BatchLogRecordProcessor(log_exporter))
    set_logger_provider(logger_provider)
    if logging_handler_cls is not None:
        log.addHandler(logging_handler_cls(level=logging.NOTSET, logger_provider=logger_provider))
    log.debug("Bridged logger into OpenTelemetry", extra={"logger": log.name})


if otel_available():
    setup_telemetry()
else:
    log.debug("OpenTelemetry is not installed; skipping telemetry setup")

# use parent of this module's top-level __init__.py

app_path = Path(os.path.abspath(os.path.dirname(__file__))).parent
log.debug("Running from application path", extra={"app_path": str(app_path)})
if os.path.exists(WORK_DIR):
    log.debug("Using working directory", extra={"work_dir": WORK_DIR})
    # assert working directory for assumptions made (such as PyDrive)
    current_work_dir = os.getcwd()
    if current_work_dir != WORK_DIR:
        log.debug(
            "Changing working directory",
            extra={"current_work_dir": current_work_dir, "work_dir": WORK_DIR},
        )
        os.chdir(WORK_DIR)

# locale settings
local_env = "LC_ALL"
locale_lc_all = os.getenv(local_env)
if locale_lc_all:
    log.debug("Using locale LC_ALL", extra={"lc_all": locale_lc_all})
    try:
        locale.setlocale(locale.LC_ALL, locale_lc_all)
    except LocaleError as e:
        log.debug(
            "Cannot apply locale setting",
            extra={"locale_env": local_env, "locale_value": locale_lc_all, "error": str(e)},
        )

app_config: ConfigParser = ConfigParser()
app_config.optionxform = str  # type: ignore
app_config_path = os.path.join(WORK_DIR, "app.conf")
if os.path.exists(app_config_path) and os.path.getsize(app_config_path) > 0:
    log.debug("Loading application configuration", extra={"app_config_path": app_config_path})
    app_config.read([app_config_path])
    if app_config.has_option("app", "device_name"):
        device_name = app_config.get("app", "device_name")
        DEVICE_NAME = device_name  # type: ignore
        device_name_base = device_name
        device_name_parts = device_name.split("-")
        if len(device_name_parts) > 2:
            # throw away any suffixes
            device_name_base = "-".join(device_name_parts[0:2])
        DEVICE_NAME_BASE = device_name_base  # type: ignore
if DEVICE_NAME is None:
    log.debug(
        "Setting DEVICE_NAME and DEVICE_NAME_BASE due to missing configuration",
        extra={"app_name": APP_NAME},
    )
    DEVICE_NAME = APP_NAME
    DEVICE_NAME_BASE = APP_NAME

from .health import HealthServer as HealthServer  # noqa: E402
from .health import HealthState as HealthState  # noqa: E402
