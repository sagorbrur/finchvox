"""
LiveKit Agents integration for Finchvox.

This module provides observability tools for LiveKit Agents voice pipelines,
similar to the Pipecat integration but adapted for LiveKit's architecture.

Usage:
    from finchvox.livekit import init, FinchvoxPlugin

    # In your entrypoint function:
    init(service_name="my-livekit-agent")

    # Create session with the plugin:
    session = AgentSession(
        ...,
        plugins=[FinchvoxPlugin()]
    )
"""

from finchvox.livekit.integration import init, FinchvoxPlugin

__all__ = ["init", "FinchvoxPlugin"]
