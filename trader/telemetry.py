"""Restrict exported diagnostics to bounded operation names and outcomes."""

import logging
import os
from contextlib import contextmanager

from opentelemetry import metrics, trace

from . import config

logger = logging.getLogger("arcturus")


def configure(service):
    if not os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT"):
        return
    from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
    from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
    from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    resource = Resource.create(
        {"service.name": "arcturus-" + service, "deployment.environment.name": config.PROFILE}
    )
    provider = TracerProvider(resource=resource)
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)
    reader = PeriodicExportingMetricReader(OTLPMetricExporter())
    metrics.set_meter_provider(MeterProvider(resource=resource, metric_readers=[reader]))
    logs = LoggerProvider(resource=resource)
    logs.add_log_record_processor(BatchLogRecordProcessor(OTLPLogExporter()))
    logger.addHandler(LoggingHandler(logger_provider=logs))
    logger.setLevel(logging.INFO)


@contextmanager
def operation(name):
    counter = metrics.get_meter("trader").create_counter("arcturus.operations")
    with trace.get_tracer("trader").start_as_current_span(
        name, record_exception=False, set_status_on_exception=False
    ) as span:
        outcome = "ok"
        try:
            yield
        except Exception:
            outcome = "error"
            span.set_status(trace.StatusCode.ERROR)
            raise
        finally:
            counter.add(1, {"operation": name, "outcome": outcome})
            logger.info("%s %s", name, outcome)
