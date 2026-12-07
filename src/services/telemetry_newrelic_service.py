"""New Relic sink for utils/telemetry.py, and the web UI's request spans (build step 4h).

Why OTLP and not the New Relic Python agent: New Relic ingests OpenTelemetry natively, so it gets
exactly the spans App Insights gets, built in services/telemetry_otel_service.py from our own
records. The agent instruments everything it can find and, by default, forwards log lines and
can capture request data; our logs and pages can carry item wording, and item text must stay in
ABP-controlled stores. New Relic is a third-party service, so it gets less than App Insights:
error types but not error messages (an error message can quote what was sent to a model) unless
Telemetry:NewRelic:SendErrorMessages is true.

Settings: Telemetry:NewRelic (Enabled, Region US | EU | FedRAMP or Endpoint, ServiceName,
WebApm, SendErrorMessages) and NewRelic:LicenseKey (an ingest license key, sent as the api-key
header; never logged). A sink switched on but not configured raises TelemetryConfigError before
any model call, like App Insights.
"""

from services.telemetry_otel_service import SERVICE_NAME, SpanSink
from utils import telemetry
from utils.config_loader import config

# New Relic's OTLP endpoints (HTTP/protobuf on 4318). The API key header is the license key.
ENDPOINTS = {
    "US": "https://otlp.nr-data.net:4318",
    "EU": "https://otlp.eu01.nr-data.net:4318",
    "FEDRAMP": "https://gov-otlp.nr-data.net:4318",
}
WEB_SERVICE_SUFFIX = "-web"


def endpoint() -> str:
    """The traces URL: Telemetry:NewRelic:Endpoint if set, otherwise the Region's endpoint."""
    custom = str(config.get("Telemetry:NewRelic:Endpoint", "") or "").strip()
    if custom:
        if not custom.startswith("https://"):
            raise telemetry.TelemetryConfigError("Telemetry:NewRelic:Endpoint must be an https:// URL")
        base = custom
    else:
        region = str(config.get("Telemetry:NewRelic:Region", "US") or "US").strip().upper()
        if region not in ENDPOINTS:
            raise telemetry.TelemetryConfigError("Telemetry:NewRelic:Region must be one of %s, got %r"
                                                 % (", ".join(ENDPOINTS), region))
        base = ENDPOINTS[region]
    base = base.rstrip("/")
    return base if base.endswith("/v1/traces") else base + "/v1/traces"


def license_key() -> str:
    value = config.get("NewRelic:LicenseKey", "")
    if not isinstance(value, str) or len(value.strip()) < 32 or "XXXX" in value:
        raise telemetry.TelemetryConfigError(
            "Telemetry:NewRelic:Enabled is true but NewRelic:LicenseKey is missing, a placeholder, or too short "
            "(use an INGEST - LICENSE key from New Relic: API keys)")
    return value.strip()


def service_name(web: bool = False) -> str:
    name = str(config.get("Telemetry:NewRelic:ServiceName", SERVICE_NAME) or SERVICE_NAME)
    return name + WEB_SERVICE_SUFFIX if web else name


def enabled() -> bool:
    return bool(config.get("Telemetry:NewRelic:Enabled", False))


def web_apm_enabled() -> bool:
    return enabled() and bool(config.get("Telemetry:NewRelic:WebApm", True))


class NewRelicSink(SpanSink):
    @classmethod
    def from_config(cls, web: bool = False) -> "NewRelicSink":
        from opentelemetry.exporter.otlp.proto.http import Compression
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        url, key = endpoint(), license_key()
        timeout = float(config.get("Telemetry:NewRelic:TimeoutSeconds", 10))
        return cls(exporter=OTLPSpanExporter(endpoint=url, headers={"api-key": key}, compression=Compression.Gzip,
                                             timeout=timeout),
                   service_name=service_name(web),
                   error_messages=bool(config.get("Telemetry:NewRelic:SendErrorMessages", False)))
