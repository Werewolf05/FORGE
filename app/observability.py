from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from typing import Any


def configure_telemetry(
    enabled: bool,
    service_name: str,
    exporter_endpoint: str | None = None,
) -> None:
    """Configure optional OpenTelemetry export without making it a runtime dependency."""
    if not enabled:
        return
    try:
        from opentelemetry import trace  # type: ignore[import-not-found]
        from opentelemetry.sdk.resources import Resource  # type: ignore[import-not-found]
        from opentelemetry.sdk.trace import TracerProvider  # type: ignore[import-not-found]
        from opentelemetry.sdk.trace.export import (  # type: ignore[import-not-found]
            BatchSpanProcessor,
        )
    except ImportError:
        return

    provider = TracerProvider(
        resource=Resource.create({"service.name": service_name})
    )
    if exporter_endpoint:
        try:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import (  # type: ignore[import-not-found]
                OTLPSpanExporter,
            )
        except ImportError:
            return
        provider.add_span_processor(
            BatchSpanProcessor(OTLPSpanExporter(endpoint=exporter_endpoint))
        )
    trace.set_tracer_provider(provider)


@contextmanager
def span(name: str, **attributes: Any) -> Iterator[Any]:
    """Create a span when OpenTelemetry is installed, otherwise do nothing."""
    try:
        from opentelemetry import trace  # type: ignore[import-not-found]
    except ImportError:
        with nullcontext() as context:
            yield context
        return

    tracer = trace.get_tracer("asep")
    with tracer.start_as_current_span(name, attributes=attributes) as current:
        yield current
