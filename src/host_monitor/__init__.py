"""Host monitoring library shared by the CLI and server."""

from .collector import Monitor, detect_environment

__all__ = ["Monitor", "detect_environment"]
