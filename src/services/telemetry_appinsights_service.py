"""Application Insights sink for utils/telemetry.py: one OpenTelemetry span per AI interaction.

Why our own TracerProvider and the bare Azure Monitor exporter, rather than the
azure-monitor-opentelemetry distro: the distro also exports every log record and auto-instruments
HTTP libraries. Our log lines and URLs can carry item wording, and item text must stay in
ABP-controlled stores, so only the spans built in services/telemetry_otel_service.py are exported,
and they carry metadata only. Connection string: ApplicationInsights:ConnectionString in config.

The exporter also sends Microsoft its own health counters ("statsbeat": request counts and SDK
version, no span data). It can only be switched off with an environment variable, which our
config rule does not allow, so it stays on.
"""

from services.telemetry_otel_service import (SERVICE_NAME, SpanSink, interaction_attributes,  # noqa: F401
                                             run_attributes)
from utils import telemetry
from utils.config_loader import config


def connection_string() -> str:
    value = config.get("ApplicationInsights:ConnectionString", "")
    if not isinstance(value, str) or not value.strip() or "XXXX" in value or "InstrumentationKey=" not in value:
        raise telemetry.TelemetryConfigError(
            "Telemetry:AppInsights:Enabled is true but ApplicationInsights:ConnectionString is missing, a "
            "placeholder, or not a connection string (copy it from the resource's Overview page)")
    return value.strip()


class AppInsightsSink(SpanSink):
    @classmethod
    def from_config(cls) -> "AppInsightsSink":
        from azure.monitor.opentelemetry.exporter import AzureMonitorTraceExporter

        value = connection_string()
        try:
            return cls(exporter_factory=lambda provider: AzureMonitorTraceExporter(connection_string=value,
                                                                                   tracer_provider=provider))
        except ValueError as exc:
            raise telemetry.TelemetryConfigError("ApplicationInsights:ConnectionString is not valid: %s" % exc) from exc
