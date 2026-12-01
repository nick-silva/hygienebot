"""Hygiene Bot: keeps the tracker in step with what the team says."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("hygienebot")
except PackageNotFoundError:  # running from a source tree that was never installed
    __version__ = "0.0.0"

__all__ = ["__version__"]
