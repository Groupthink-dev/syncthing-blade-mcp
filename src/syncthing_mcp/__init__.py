"""Syncthing MCP Server — manage Syncthing instances via MCP tools."""

__version__ = "0.9.0"


class ConfigError(ValueError):
    """The blade refuses its instance configuration at start.

    The message is one line and never holds an API key.
    """
