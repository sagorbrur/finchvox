"""
Minimal LiveKit Agents integration with Finchvox.

This is the simplest possible example showing how to add Finchvox
observability to a LiveKit agent.

Usage:
    # Start Finchvox server
    uv run finchvox start

    # Run agent
    python minimal_agent.py dev
"""

import os
from livekit import agents
from livekit.agents import Agent, AgentSession, RoomInputOptions
from livekit.agents.telemetry import set_tracer_provider
from livekit.plugins import openai, silero

# Step 1: Import Finchvox LiveKit integration
from finchvox.livekit import init as finchvox_init, FinchvoxPlugin

# Step 2: Initialize Finchvox and configure tracing
tracer_provider = finchvox_init(service_name="my-agent")
set_tracer_provider(tracer_provider)


class MyAgent(Agent):
    def __init__(self):
        super().__init__(
            instructions="You are a helpful assistant. Keep responses brief.",
        )


async def entrypoint(ctx: agents.JobContext):
    # Step 3: Create Finchvox plugin
    finchvox = FinchvoxPlugin()

    session = AgentSession(
        llm=openai.LLM(),
        tts=openai.TTS(),
        vad=silero.VAD.load(),
    )

    # Step 4: Connect plugin to session
    await finchvox.connect(session, ctx.room)

    # Step 5: Cleanup on shutdown
    ctx.add_shutdown_callback(finchvox.disconnect)

    await session.start(
        room=ctx.room,
        agent=MyAgent(),
        room_input_options=RoomInputOptions(),
    )


if __name__ == "__main__":
    agents.cli.run_app(agents.WorkerOptions(entrypoint_fnc=entrypoint))
