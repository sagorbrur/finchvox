"""
Tests for LiveKit Agents integration.
"""

import pytest
from unittest.mock import Mock, AsyncMock, patch, MagicMock
from io import StringIO
import asyncio

from loguru import logger


@pytest.fixture
def reset_livekit_state():
    """Reset the module state before/after each test."""
    import finchvox.livekit.integration as integration
    original_initialized = integration._initialized
    original_provider = integration._tracer_provider
    yield
    integration._initialized = original_initialized
    integration._tracer_provider = original_provider


@pytest.fixture
def capture_logs():
    """Capture loguru output for assertions."""
    log_output = StringIO()
    handler_id = logger.add(log_output, format="{message}", level="DEBUG")
    yield log_output
    logger.remove(handler_id)


class TestInit:
    """Tests for the init() function."""

    def test_init_creates_tracer_provider(self, reset_livekit_state):
        """Test that init creates and returns a TracerProvider."""
        from finchvox.livekit import init

        provider = init(service_name="test-service")

        assert provider is not None
        from opentelemetry.sdk.trace import TracerProvider
        assert isinstance(provider, TracerProvider)

    def test_init_sets_initialized_flag(self, reset_livekit_state):
        """Test that init sets the _initialized flag."""
        import finchvox.livekit.integration as integration
        from finchvox.livekit import init

        assert integration._initialized is False
        init(service_name="test-service")
        assert integration._initialized is True

    def test_init_returns_same_provider_on_second_call(self, reset_livekit_state, capture_logs):
        """Test that calling init twice returns the same provider."""
        from finchvox.livekit import init

        provider1 = init(service_name="test-service")
        provider2 = init(service_name="different-service")

        assert provider1 is provider2
        assert "already called" in capture_logs.getvalue()

    def test_init_logs_configuration(self, reset_livekit_state, capture_logs):
        """Test that init logs the configuration."""
        from finchvox.livekit import init

        init(service_name="my-agent", endpoint="http://custom:4317")

        assert "my-agent" in capture_logs.getvalue()
        assert "http://custom:4317" in capture_logs.getvalue()


class TestFinchvoxPlugin:
    """Tests for the FinchvoxPlugin class."""

    def test_plugin_initialization(self):
        """Test plugin initializes with correct defaults."""
        from finchvox.livekit import FinchvoxPlugin

        plugin = FinchvoxPlugin()

        assert plugin._endpoint == "http://localhost:3000"
        assert plugin._chunk_duration == 5
        assert plugin._sample_rate == 16000
        assert plugin._disabled is False

    def test_plugin_custom_config(self):
        """Test plugin accepts custom configuration."""
        from finchvox.livekit import FinchvoxPlugin

        plugin = FinchvoxPlugin(
            endpoint="http://custom:3001",
            chunk_duration_seconds=10,
            sample_rate=24000,
        )

        assert plugin._endpoint == "http://custom:3001"
        assert plugin._chunk_duration == 10
        assert plugin._sample_rate == 24000

    @pytest.mark.asyncio
    async def test_connect_disabled_when_not_initialized(self, reset_livekit_state, capture_logs):
        """Test that connect disables plugin when init not called."""
        import finchvox.livekit.integration as integration
        from finchvox.livekit import FinchvoxPlugin

        integration._initialized = False

        plugin = FinchvoxPlugin()
        mock_session = Mock()
        mock_room = Mock()

        await plugin.connect(mock_session, mock_room)

        assert plugin._disabled is True
        assert "init() was not called" in capture_logs.getvalue()

    @pytest.mark.asyncio
    async def test_connect_succeeds_when_initialized(self, reset_livekit_state):
        """Test that connect succeeds when properly initialized."""
        import finchvox.livekit.integration as integration
        from finchvox.livekit import FinchvoxPlugin

        # Simulate initialization
        integration._initialized = True

        plugin = FinchvoxPlugin()
        mock_session = Mock()
        mock_session.on = Mock(return_value=lambda f: f)
        mock_room = Mock()
        mock_room.on = Mock(return_value=lambda f: f)

        await plugin.connect(mock_session, mock_room)

        assert plugin._disabled is False
        assert plugin._session is mock_session
        assert plugin._room is mock_room
        assert plugin._running is True

    @pytest.mark.asyncio
    async def test_disconnect_flushes_audio(self, reset_livekit_state):
        """Test that disconnect flushes remaining audio."""
        import finchvox.livekit.integration as integration
        from finchvox.livekit import FinchvoxPlugin

        integration._initialized = True

        plugin = FinchvoxPlugin()

        # Add some test data
        plugin._user_audio_buffer = bytearray(b"\x00" * 100)
        plugin._running = True
        plugin._upload_task = None

        # Mock the upload method
        plugin._upload_chunk = AsyncMock(return_value=True)

        await plugin.disconnect()

        assert plugin._running is False

    def test_add_timing_event(self, reset_livekit_state):
        """Test adding timing events."""
        from finchvox.livekit import FinchvoxPlugin
        from datetime import datetime

        plugin = FinchvoxPlugin()
        plugin._conversation_start_time = datetime.now()

        plugin.add_timing_event("test_event", {"key": "value"})

        assert len(plugin._timing_events) == 1
        assert plugin._timing_events[0]["type"] == "test_event"
        assert plugin._timing_events[0]["metadata"]["key"] == "value"

    def test_combine_channels(self):
        """Test audio channel combination."""
        from finchvox.livekit import FinchvoxPlugin

        plugin = FinchvoxPlugin()

        # 4 samples of 16-bit audio for each channel
        user_audio = bytes([0x01, 0x00, 0x02, 0x00, 0x03, 0x00, 0x04, 0x00])
        agent_audio = bytes([0x11, 0x00, 0x12, 0x00, 0x13, 0x00, 0x14, 0x00])

        combined = plugin._combine_channels(user_audio, agent_audio)

        # Should interleave: user sample, agent sample, user sample, agent sample...
        assert len(combined) == 16  # 4 samples * 2 channels * 2 bytes
        # First user sample
        assert combined[0:2] == bytes([0x01, 0x00])
        # First agent sample
        assert combined[2:4] == bytes([0x11, 0x00])

    def test_combine_channels_pads_shorter(self):
        """Test that shorter channel is padded with silence."""
        from finchvox.livekit import FinchvoxPlugin

        plugin = FinchvoxPlugin()

        user_audio = bytes([0x01, 0x00, 0x02, 0x00])  # 2 samples
        agent_audio = bytes([0x11, 0x00, 0x12, 0x00, 0x13, 0x00, 0x14, 0x00])  # 4 samples

        combined = plugin._combine_channels(user_audio, agent_audio)

        assert len(combined) == 16  # Padded to match longer channel

    def test_set_trace_id(self):
        """Test manually setting trace ID."""
        from finchvox.livekit import FinchvoxPlugin

        plugin = FinchvoxPlugin()

        plugin.set_trace_id("abc123def456")

        assert plugin._trace_id == "abc123def456"

    @pytest.mark.asyncio
    async def test_upload_chunk_handles_connection_error(self, reset_livekit_state, capture_logs):
        """Test that upload handles connection errors gracefully."""
        from finchvox.livekit import FinchvoxPlugin

        plugin = FinchvoxPlugin(endpoint="http://localhost:59999")

        success = await plugin._upload_chunk(
            trace_id="test_trace",
            chunk_number=0,
            audio_data=b"\x00" * 100,
            metadata={"sample_rate": 16000, "num_channels": 2},
        )

        assert success is False
        assert "Could not reach finchvox collector" in capture_logs.getvalue()

    @pytest.mark.asyncio
    async def test_upload_chunk_shows_warning_once(self, reset_livekit_state, capture_logs):
        """Test that connection warning is only shown once."""
        from finchvox.livekit import FinchvoxPlugin

        plugin = FinchvoxPlugin(endpoint="http://localhost:59999")

        # First upload
        await plugin._upload_chunk(
            trace_id="test_trace",
            chunk_number=0,
            audio_data=b"\x00" * 100,
            metadata={"sample_rate": 16000, "num_channels": 2},
        )

        log_after_first = capture_logs.getvalue()

        # Second upload
        await plugin._upload_chunk(
            trace_id="test_trace",
            chunk_number=1,
            audio_data=b"\x00" * 100,
            metadata={"sample_rate": 16000, "num_channels": 2},
        )

        log_after_second = capture_logs.getvalue()
        new_logs = log_after_second[len(log_after_first):]

        # Warning should not appear again
        assert "Could not reach finchvox collector" not in new_logs


class TestMetricsCallback:
    """Tests for the metrics callback utility."""

    def test_create_metrics_callback(self):
        """Test creating a metrics callback."""
        from finchvox.livekit import FinchvoxPlugin
        from finchvox.livekit.integration import create_metrics_callback
        from datetime import datetime

        plugin = FinchvoxPlugin()
        plugin._conversation_start_time = datetime.now()

        callback = create_metrics_callback(plugin)

        # Create a mock metrics object
        mock_metrics = Mock()
        mock_metrics.__class__.__name__ = "LLMMetrics"
        mock_metrics.duration = 1.5
        mock_metrics.ttft = 0.2

        callback(mock_metrics)

        assert len(plugin._timing_events) == 1
        assert plugin._timing_events[0]["type"] == "metrics.LLMMetrics"
        assert plugin._timing_events[0]["metadata"]["duration"] == 1.5
        assert plugin._timing_events[0]["metadata"]["ttft"] == 0.2
