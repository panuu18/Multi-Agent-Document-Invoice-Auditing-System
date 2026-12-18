"""OpenTelemetry instrumentation and log/trace secret redaction."""

from __future__ import annotations

import logging
import re

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider

_SECRET_PATTERN = re.compile(
    r"(AQ\.[A-Za-z0-9_\-]{12,}|AIza[0-9A-Za-z_\-]{20,}|Bearer\s+[A-Za-z0-9\-_\.]+)",
    re.IGNORECASE,
)


def redact_secrets(text: str) -> str:
    return _SECRET_PATTERN.sub("[REDACTED]", text)


class SecretRedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_secrets(record.msg)
        return True


def configure_telemetry(service_name: str = "invoice-auditor", enabled: bool = False) -> None:
    root_logger = logging.getLogger()
    if not any(isinstance(f, SecretRedactingFilter) for f in root_logger.filters):
        root_logger.addFilter(SecretRedactingFilter())
    if not enabled:
        return
    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    trace.set_tracer_provider(provider)
