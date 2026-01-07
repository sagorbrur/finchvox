"""
Finchvox - Voice AI observability for Pipecat and LiveKit Agents.

For Pipecat:
    import finchvox
    finchvox.init(service_name="my-app")
    from finchvox import FinchvoxProcessor

For LiveKit Agents:
    from finchvox.livekit import init, FinchvoxPlugin
"""

from loguru import logger

_initialized = False


def init(
    service_name: str = "pipecat-app",
    endpoint: str = "http://localhost:4317",
    insecure: bool = True,
) -> None:
    """
    Initialize Finchvox for Pipecat applications.

    This sets up OpenTelemetry tracing to export spans to the Finchvox collector.
    Must be called before creating your pipeline.

    Args:
        service_name: Name to identify your service in traces
        endpoint: Finchvox collector gRPC endpoint
        insecure: Whether to use insecure connection
    """
    global _initialized

    if _initialized:
        logger.warning("finchvox.init() already called, skipping")
        return

    from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
    from pipecat.utils.tracing.setup import setup_tracing

    exporter = OTLPSpanExporter(endpoint=endpoint, insecure=insecure)
    setup_tracing(service_name=service_name, exporter=exporter)
    _initialized = True

    logger.info(f"finchvox initialized with service_name='{service_name}', endpoint='{endpoint}'")


def __getattr__(name: str):
    """Lazy import for FinchvoxProcessor to avoid requiring pipecat for livekit users."""
    if name == "FinchvoxProcessor":
        from finchvox.processor import FinchvoxProcessor
        return FinchvoxProcessor
    raise AttributeError(f"module 'finchvox' has no attribute '{name}'")


__all__ = ["init", "FinchvoxProcessor"]
