"""Agent, retrieval, MCP, evaluation and observability services."""

AGENT_MODULE_VERSION = "agent-core-2026.12-v1"


def __getattr__(name: str):
    if name == "router":
        from .router import router

        return router
    raise AttributeError(name)


__all__ = ["AGENT_MODULE_VERSION", "router"]
