"""The AI agents: a separate program that talks to the service only through its API. See docs/agents-design.md."""


class AgentError(Exception):
    """Stops the program. The message says what is wrong and what to do."""
