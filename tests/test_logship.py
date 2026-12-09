"""Log records to the collector over OTLP (ADR-38, ``secure_hermes/logship.py``)."""

from __future__ import annotations

import logging

from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter

from secure_hermes.logship import ship_logs


def test_off_without_an_endpoint():
    assert ship_logs(None, "gateway") is None


def test_records_are_shipped_with_the_service_and_component():
    exporter = InMemoryLogRecordExporter()
    stop = ship_logs(None, "gateway", "rel-1", exporter=exporter)
    assert stop is not None
    try:
        logging.getLogger("secure_hermes.gateway").warning("request %s refused: %s", "req-1", "SH_POLICY")
    finally:
        stop()  # flushes the batch
    records = exporter.get_finished_logs()
    assert len(records) == 1
    rec = records[0]
    assert rec.log_record.body == "request req-1 refused: SH_POLICY"
    attrs = dict(rec.resource.attributes)
    assert attrs["service.name"] == "secure-hermes"
    assert attrs["sh.component"] == "gateway" and attrs["sh.release_id"] == "rel-1"


def test_the_exporters_own_records_are_not_shipped_and_stop_detaches():
    exporter = InMemoryLogRecordExporter()
    stop = ship_logs(None, "portal", exporter=exporter)
    assert stop is not None
    root = logging.getLogger()
    before = len(root.handlers)
    try:
        logging.getLogger("opentelemetry.exporter.otlp").warning("export failed")
        logging.getLogger("urllib3.connectionpool").warning("retrying")
    finally:
        stop()
        stop()  # idempotent
    assert len(root.handlers) == before - 1
    bodies = [r.log_record.body for r in exporter.get_finished_logs()]
    assert "export failed" not in bodies and "retrying" not in bodies
