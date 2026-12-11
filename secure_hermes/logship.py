"""Send this process's log records to the OpenTelemetry Collector over OTLP/HTTP (ADR-38).

The gateway's and the portal's logs hold no message content (ADR-34): request ids, states, codes,
counts, model and route names. ``ship_logs`` adds a handler to the root logger that batches every
record at INFO or above to ``SH_OTEL_ENDPOINT/v1/logs``; the collector forwards them to Loki. The
same lines still go to the process's own log file.

Why not let the collector tail the files: on Docker Desktop (macOS) a container that keeps a
bind-mounted file open was seen with a stale size for hours, so appended lines never reached Loki
(9 December). Over OTLP the collector mounts nothing from ``var/``, which also keeps it away from
the users' files.
"""

from __future__ import annotations

import atexit
import logging
from collections.abc import Callable
from typing import cast

from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor, LogRecordExporter
from opentelemetry.sdk.resources import Resource

# The exporter's own loggers (and the HTTP client under it): shipping their records would loop.
_SKIP = ("opentelemetry", "urllib3", "requests")


class _NotTheExporter(logging.Filter):
    """Keeps the log exporter's own records out of what is shipped."""

    def filter(self, record: logging.LogRecord) -> bool:
        """False for a record from the exporter's own loggers, so it is not shipped."""
        return not record.name.startswith(_SKIP)


def ship_logs(
    endpoint: str | None,
    component: str,
    release_id: str = "dev",
    *,
    exporter: LogRecordExporter | None = None,
    level: int = logging.INFO,
) -> Callable[[], None] | None:
    """Attach the OTLP log handler to the root logger; return a function that flushes and detaches it.
    Off (``None``) without an endpoint and an exporter."""
    if not endpoint and exporter is None:
        return None
    if exporter is None:
        assert endpoint is not None
        exporter = cast(LogRecordExporter, OTLPLogExporter(endpoint=endpoint.rstrip("/") + "/v1/logs", timeout=5))
    provider = LoggerProvider(
        resource=Resource.create(
            {"service.name": "secure-hermes", "sh.component": component, "sh.release_id": release_id}
        )
    )
    provider.add_log_record_processor(BatchLogRecordProcessor(exporter))
    handler = LoggingHandler(level=level, logger_provider=provider)
    handler.addFilter(_NotTheExporter())
    root = logging.getLogger()
    root.addHandler(handler)

    stopped = False

    def stop() -> None:
        nonlocal stopped
        if not stopped:
            stopped = True
            root.removeHandler(handler)
            provider.shutdown()

    atexit.register(stop)
    return stop
