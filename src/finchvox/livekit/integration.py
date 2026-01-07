"""
LiveKit Agents integration for Finchvox observability.

This module provides:
- init(): Configure OpenTelemetry to export spans to Finchvox collector
- FinchvoxPlugin: Plugin class to capture audio and metrics from LiveKit sessions
"""

import asyncio
import io
import json
import wave
from datetime import datetime
from typing import Optional, Callable, Any

import aiohttp
from loguru import logger
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter

_initialized = False
_tracer_provider: Optional[TracerProvider] = None


def init(
    service_name: str = "livekit-agent",
    endpoint: str = "http://localhost:4317",
    insecure: bool = True,
) -> TracerProvider:
    """
    Initialize Finchvox for LiveKit Agents.

    This configures OpenTelemetry to export spans to the Finchvox collector.
    Call this early in your application, before creating AgentSession.

    Args:
        service_name: Name to identify your service in traces
        endpoint: Finchvox collector gRPC endpoint (default: http://localhost:4317)
        insecure: Whether to use insecure connection (default: True for local dev)

    Returns:
        TracerProvider: The configured tracer provider to pass to LiveKit's set_tracer_provider()

    Example:
        from finchvox.livekit import init
        from livekit.agents.telemetry import set_tracer_provider

        tracer_provider = init(service_name="my-agent")
        set_tracer_provider(tracer_provider)
    """
    global _initialized, _tracer_provider

    if _initialized:
        logger.warning("finchvox.livekit.init() already called, returning existing provider")
        return _tracer_provider

    from opentelemetry.sdk.resources import Resource, SERVICE_NAME

    # Create resource with service name
    resource = Resource.create({SERVICE_NAME: service_name})

    # Create OTLP exporter pointing to Finchvox collector
    exporter = OTLPSpanExporter(endpoint=endpoint, insecure=insecure)

    # Create and configure tracer provider
    _tracer_provider = TracerProvider(resource=resource)
    _tracer_provider.add_span_processor(BatchSpanProcessor(exporter))

    _initialized = True
    logger.info(f"finchvox.livekit initialized with service_name='{service_name}', endpoint='{endpoint}'")

    return _tracer_provider


class FinchvoxPlugin:
    """
    LiveKit Agents plugin for Finchvox observability.

    This plugin captures audio streams and metrics from LiveKit agent sessions,
    uploading them to the Finchvox collector for visualization.

    Usage:
        from finchvox.livekit import FinchvoxPlugin

        plugin = FinchvoxPlugin()

        # Register callbacks on your AgentSession
        session = AgentSession(...)

        # Connect the plugin
        await plugin.connect(session, room)

    The plugin will:
    - Capture user and agent audio from the room
    - Upload audio chunks to Finchvox collector
    - Associate audio with OpenTelemetry trace context
    """

    def __init__(
        self,
        endpoint: str = "http://localhost:3000",
        chunk_duration_seconds: int = 5,
        sample_rate: int = 16000,
    ):
        """
        Initialize the Finchvox plugin.

        Args:
            endpoint: Finchvox HTTP collector endpoint
            chunk_duration_seconds: Duration of each audio chunk
            sample_rate: Audio sample rate in Hz
        """
        self._endpoint = endpoint
        self._chunk_duration = chunk_duration_seconds
        self._sample_rate = sample_rate

        # Audio buffers
        self._user_audio_buffer: bytearray = bytearray()
        self._agent_audio_buffer: bytearray = bytearray()

        # State
        self._disabled = False
        self._collector_warning_shown = False
        self._conversation_start_time: Optional[datetime] = None
        self._chunk_counter = 0
        self._timing_events: list = []
        self._trace_id: Optional[str] = None

        # Session reference
        self._session = None
        self._room = None
        self._upload_task: Optional[asyncio.Task] = None
        self._running = False

    async def connect(
        self,
        session: Any,
        room: Any,
        trace_id: Optional[str] = None,
    ) -> None:
        """
        Connect the plugin to a LiveKit AgentSession.

        Args:
            session: The AgentSession instance
            room: The LiveKit Room instance
            trace_id: Optional trace ID to associate with this session.
                     If not provided, will attempt to get from current span context.
        """
        if not _initialized:
            logger.error(
                "finchvox.livekit.init() was not called before connecting plugin. "
                "Call init(service_name='your-app') early in your application."
            )
            self._disabled = True
            return

        self._session = session
        self._room = room
        self._conversation_start_time = datetime.now()
        self._trace_id = trace_id or self._get_trace_id()

        if not self._trace_id or self._trace_id == "no_trace":
            logger.warning(
                "No trace context available. Audio will not be linked to spans. "
                "Make sure set_tracer_provider() is called with the finchvox tracer provider."
            )

        self._running = True

        # Register event handlers
        self._register_session_events(session)
        self._register_room_events(room)

        # Start periodic upload task
        self._upload_task = asyncio.create_task(self._periodic_upload())

        logger.info(f"FinchvoxPlugin connected to session (trace_id={self._trace_id[:8] if self._trace_id else 'none'}...)")

    async def disconnect(self) -> None:
        """Disconnect the plugin and flush remaining audio."""
        self._running = False

        if self._upload_task:
            self._upload_task.cancel()
            try:
                await self._upload_task
            except asyncio.CancelledError:
                pass

        # Upload any remaining audio
        await self._flush_audio()

        logger.info(
            f"FinchvoxPlugin disconnected. Captured {self._chunk_counter} chunks "
            f"with {len(self._timing_events)} timing events"
        )

    def _get_trace_id(self) -> str:
        """Get trace ID from current OpenTelemetry span context."""
        try:
            span = trace.get_current_span()
            span_context = span.get_span_context()
            if span_context.trace_id != 0:
                return format(span_context.trace_id, "032x")
        except Exception:
            pass
        return "no_trace"

    def _register_session_events(self, session: Any) -> None:
        """Register event handlers on the AgentSession."""
        try:
            # Listen for state changes
            @session.on("agent_state_changed")
            def on_agent_state_changed(state: str):
                self.add_timing_event("agent_state_changed", {"state": state})

            @session.on("user_state_changed")
            def on_user_state_changed(state: str):
                self.add_timing_event("user_state_changed", {"state": state})

            @session.on("user_input_transcribed")
            def on_user_input_transcribed(transcript: str):
                self.add_timing_event("user_input_transcribed", {"transcript": transcript})

            @session.on("conversation_item_added")
            def on_conversation_item_added(item: Any):
                item_type = getattr(item, "type", "unknown")
                self.add_timing_event("conversation_item_added", {"type": item_type})

            @session.on("close")
            async def on_close():
                await self.disconnect()

        except Exception as e:
            logger.debug(f"Could not register some session events: {e}")

    def _register_room_events(self, room: Any) -> None:
        """Register event handlers on the LiveKit Room for audio capture."""
        try:
            @room.on("track_subscribed")
            def on_track_subscribed(track, publication, participant):
                if track.kind == "audio":
                    self._setup_audio_capture(track, participant)

        except Exception as e:
            logger.debug(f"Could not register room events: {e}")

    def _setup_audio_capture(self, track: Any, participant: Any) -> None:
        """Set up audio capture from a track."""
        try:
            # Determine if this is user or agent audio
            is_local = getattr(participant, "is_local", False)
            source = "agent" if is_local else "user"

            async def on_audio_frame(frame):
                if self._disabled or not self._running:
                    return

                # Convert frame to raw PCM bytes
                audio_data = self._frame_to_bytes(frame)
                if audio_data:
                    if source == "user":
                        self._user_audio_buffer.extend(audio_data)
                    else:
                        self._agent_audio_buffer.extend(audio_data)

            # Attach frame handler
            track.on("frame_received", on_audio_frame)

        except Exception as e:
            logger.debug(f"Could not set up audio capture: {e}")

    def _frame_to_bytes(self, frame: Any) -> Optional[bytes]:
        """Convert a LiveKit audio frame to raw PCM bytes."""
        try:
            # LiveKit audio frames have data attribute with PCM bytes
            if hasattr(frame, "data"):
                return bytes(frame.data)
            elif hasattr(frame, "to_bytes"):
                return frame.to_bytes()
        except Exception as e:
            logger.debug(f"Could not convert audio frame: {e}")
        return None

    async def _periodic_upload(self) -> None:
        """Periodically upload audio chunks."""
        chunk_samples = self._sample_rate * self._chunk_duration * 2  # 2 bytes per sample

        while self._running:
            try:
                await asyncio.sleep(self._chunk_duration)

                if self._disabled:
                    continue

                # Check if we have enough audio
                if len(self._user_audio_buffer) >= chunk_samples or len(self._agent_audio_buffer) >= chunk_samples:
                    await self._upload_current_chunk()

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Error in periodic upload: {e}")

    async def _flush_audio(self) -> None:
        """Flush any remaining audio buffers."""
        if len(self._user_audio_buffer) > 0 or len(self._agent_audio_buffer) > 0:
            await self._upload_current_chunk()

    async def _upload_current_chunk(self) -> None:
        """Upload current audio buffers as a chunk."""
        if self._disabled:
            return

        trace_id = self._trace_id or self._get_trace_id()

        # Create 2-channel audio (user=ch0, agent=ch1)
        combined_audio = self._combine_channels(
            bytes(self._user_audio_buffer),
            bytes(self._agent_audio_buffer),
        )

        # Clear buffers
        self._user_audio_buffer.clear()
        self._agent_audio_buffer.clear()

        if not combined_audio:
            return

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        metadata = {
            "trace_id": trace_id,
            "chunk_number": self._chunk_counter,
            "timestamp": timestamp,
            "sample_rate": self._sample_rate,
            "num_channels": 2,
            "channels": {"0": "user", "1": "bot"},
            "timing_events": self._timing_events.copy(),
            "conversation_start": (
                self._conversation_start_time.isoformat()
                if self._conversation_start_time
                else None
            ),
            "provider": "livekit",
        }

        success = await self._upload_chunk(
            trace_id=trace_id,
            chunk_number=self._chunk_counter,
            audio_data=combined_audio,
            metadata=metadata,
        )

        if success:
            logger.info(
                f"Uploaded audio chunk {self._chunk_counter} for trace {trace_id[:8]}... "
                f"({len(self._timing_events)} timing events)"
            )
        else:
            logger.error(f"Failed to upload chunk {self._chunk_counter} for trace {trace_id[:8]}...")

        self._chunk_counter += 1

        # Trim timing events
        if len(self._timing_events) > 100:
            self._timing_events = self._timing_events[-50:]

    def _combine_channels(self, user_audio: bytes, agent_audio: bytes) -> bytes:
        """Combine user and agent audio into 2-channel interleaved format."""
        if not user_audio and not agent_audio:
            return b""

        # Pad shorter channel with silence
        max_len = max(len(user_audio), len(agent_audio))
        user_padded = user_audio.ljust(max_len, b"\x00")
        agent_padded = agent_audio.ljust(max_len, b"\x00")

        # Interleave channels (assuming 16-bit samples)
        combined = bytearray()
        for i in range(0, max_len, 2):
            # User sample (channel 0)
            combined.extend(user_padded[i : i + 2])
            # Agent sample (channel 1)
            combined.extend(agent_padded[i : i + 2])

        return bytes(combined)

    async def _upload_chunk(
        self,
        trace_id: str,
        chunk_number: int,
        audio_data: bytes,
        metadata: dict,
    ) -> bool:
        """Upload audio chunk to Finchvox collector."""
        try:
            url = f"{self._endpoint}/collector/audio/{trace_id}/chunk"

            # Create WAV buffer
            wav_buffer = io.BytesIO()
            with wave.open(wav_buffer, "wb") as wav_file:
                wav_file.setnchannels(metadata["num_channels"])
                wav_file.setsampwidth(2)
                wav_file.setframerate(metadata["sample_rate"])
                wav_file.writeframes(audio_data)

            wav_buffer.seek(0)

            async with aiohttp.ClientSession() as session:
                form = aiohttp.FormData()
                form.add_field(
                    "audio",
                    wav_buffer,
                    filename=f"chunk_{chunk_number:04d}.wav",
                    content_type="audio/wav",
                )
                form.add_field(
                    "metadata",
                    json.dumps(metadata),
                    content_type="application/json",
                )

                async with session.post(
                    url,
                    data=form,
                    timeout=aiohttp.ClientTimeout(total=30),
                ) as response:
                    if response.status == 201:
                        return True
                    else:
                        error_text = await response.text()
                        logger.error(
                            f"Failed to upload chunk {chunk_number}: "
                            f"HTTP {response.status}: {error_text}"
                        )
                        return False

        except aiohttp.ClientConnectorError:
            if not self._collector_warning_shown:
                logger.warning(
                    f"Could not reach finchvox collector at {self._endpoint}. "
                    "Is the finchvox server running? (uv run finchvox start)"
                )
                self._collector_warning_shown = True
            return False
        except asyncio.TimeoutError:
            logger.error(f"Timeout uploading chunk {chunk_number} to endpoint")
            return False
        except Exception as e:
            logger.error(f"Error uploading chunk {chunk_number} to endpoint: {e}", exc_info=True)
            return False

    def add_timing_event(self, event_type: str, metadata: Optional[dict] = None) -> None:
        """Add a timing event for debugging."""
        event = {
            "type": event_type,
            "timestamp": datetime.now().isoformat(),
            "relative_time": (
                (datetime.now() - self._conversation_start_time).total_seconds()
                if self._conversation_start_time
                else 0
            ),
            "metadata": metadata or {},
        }
        self._timing_events.append(event)
        logger.debug(f"Timing event: {event_type}")

    def set_trace_id(self, trace_id: str) -> None:
        """Manually set the trace ID for this session."""
        self._trace_id = trace_id
        logger.debug(f"Trace ID set to: {trace_id[:8]}...")


# Convenience function for metrics callback registration
def create_metrics_callback(plugin: FinchvoxPlugin) -> Callable:
    """
    Create a metrics callback for use with LiveKit's usage collector.

    Usage:
        from livekit.agents.metrics import UsageCollector

        plugin = FinchvoxPlugin()
        collector = UsageCollector()
        collector.on("metrics", create_metrics_callback(plugin))
    """

    def on_metrics(metrics: Any) -> None:
        metrics_type = type(metrics).__name__
        metrics_data = {}

        # Extract common fields
        if hasattr(metrics, "duration"):
            metrics_data["duration"] = metrics.duration
        if hasattr(metrics, "ttfb"):
            metrics_data["ttfb"] = metrics.ttfb
        if hasattr(metrics, "ttft"):
            metrics_data["ttft"] = metrics.ttft
        if hasattr(metrics, "tokens_per_second"):
            metrics_data["tokens_per_second"] = metrics.tokens_per_second

        plugin.add_timing_event(f"metrics.{metrics_type}", metrics_data)

    return on_metrics
