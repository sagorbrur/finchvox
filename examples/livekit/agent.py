"""
Example LiveKit Agents bot with Finchvox observability.

This example demonstrates how to integrate Finchvox with LiveKit Agents
for voice AI observability.

Requirements:
    pip install livekit-agents livekit-plugins-openai livekit-plugins-deepgram livekit-plugins-silero

Environment variables:
    LIVEKIT_URL - Your LiveKit server URL
    LIVEKIT_API_KEY - LiveKit API key
    LIVEKIT_API_SECRET - LiveKit API secret
    OPENAI_API_KEY - OpenAI API key
    DEEPGRAM_API_KEY - Deepgram API key (for STT)

Usage:
    # Start Finchvox server first
    uv run finchvox start

    # Then run this agent
    python agent.py dev
"""

import os
from dotenv import load_dotenv
from loguru import logger

from livekit import agents
from livekit.agents import Agent, AgentSession, RoomInputOptions
from livekit.agents.telemetry import set_tracer_provider
from livekit.plugins import openai, deepgram, silero

# Import Finchvox LiveKit integration
from finchvox.livekit import init as finchvox_init, FinchvoxPlugin

load_dotenv(override=True)

# Initialize Finchvox and get the tracer provider
tracer_provider = finchvox_init(service_name="livekit-demo")

# Set up LiveKit to use Finchvox's tracer provider
set_tracer_provider(tracer_provider)


class WeatherAgent(Agent):
    """A simple voice agent that can answer questions and check weather."""

    def __init__(self):
        super().__init__(
            instructions="""You are a helpful voice assistant. Your goal is to demonstrate
            your capabilities in a succinct way. Your output will be converted to audio
            so don't include special characters in your answers. Respond to what the user
            said in a creative and helpful way. Keep responses brief and conversational.""",
        )

    async def on_enter(self):
        """Called when the agent enters the session."""
        # Greet the user
        self.session.say("Hello! I'm your voice assistant. How can I help you today?")

    @agents.function_tool
    async def get_weather(self, location: str) -> str:
        """
        Get the current weather for a location.

        Args:
            location: The city and state, e.g. "San Francisco, CA"
        """
        # Mock weather response
        logger.info(f"Getting weather for {location}")
        return f"The weather in {location} is currently sunny with a temperature of 72°F."


async def entrypoint(ctx: agents.JobContext):
    """
    Main entrypoint for the LiveKit agent.

    This function is called when a new room is created and the agent joins.
    """
    logger.info(f"Agent joining room: {ctx.room.name}")

    # Create Finchvox plugin for audio capture
    finchvox_plugin = FinchvoxPlugin(
        endpoint="http://localhost:3000",
        chunk_duration_seconds=5,
        sample_rate=16000,
    )

    # Create the agent session
    session = AgentSession(
        stt=deepgram.STT(),
        llm=openai.LLM(model="gpt-4o-mini"),
        tts=openai.TTS(voice="nova"),
        vad=silero.VAD.load(),
    )

    # Connect Finchvox plugin to capture audio
    await finchvox_plugin.connect(session, ctx.room)

    # Register shutdown callback to disconnect plugin
    async def on_shutdown():
        await finchvox_plugin.disconnect()

    ctx.add_shutdown_callback(on_shutdown)

    # Start the session with the agent
    await session.start(
        room=ctx.room,
        agent=WeatherAgent(),
        room_input_options=RoomInputOptions(
            # Enable audio input from participants
        ),
    )

    logger.info("Agent session started")


if __name__ == "__main__":
    # Run the agent worker
    agents.cli.run_app(
        agents.WorkerOptions(
            entrypoint_fnc=entrypoint,
        ),
    )
