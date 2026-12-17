"""Tym — self-hosted Telegram time-blocking & productivity service.

``__version__`` is the single source of truth for the application version.
It follows Semantic Versioning (https://semver.org/). The build backend reads
this attribute dynamically (see ``pyproject.toml``) and runtime surfaces
(``/health``, OpenAPI, MCP ``serverInfo``, CLI ``--version``) expose it.
"""

__version__ = "0.3.0"

__all__ = ["__version__"]
