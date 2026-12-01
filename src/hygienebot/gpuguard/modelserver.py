"""The local model server: what it holds in memory, and how to make it let go.

This speaks Ollama's HTTP interface. It never runs the `ollama` command, which
can start a desktop app as a side effect.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Protocol

from hygienebot.gpuguard.http import BadReply, NoAnswer, NotListening, get_json, post_json

REQUEST_SECONDS = 15.0
SETTLE_SECONDS = 20.0
POLL_SECONDS = 0.5


class ModelServerError(Exception):
    """The server is there but did not do what was asked. The message is safe to show."""


class ModelServer(Protocol):
    def loaded(self) -> list[str] | None:
        """Names of the models in memory. None means the server is not running."""
        ...

    def unload_all(self) -> list[str]:
        """Free every model's memory and return their names, or raise ModelServerError."""
        ...


class OllamaServer:
    def __init__(
        self,
        base_url: str,
        *,
        settle_seconds: float = SETTLE_SECONDS,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._settle_seconds = settle_seconds
        self._sleep = sleep
        self._monotonic = monotonic

    def loaded(self) -> list[str] | None:
        try:
            reply = get_json(f"{self._base_url}/api/ps", REQUEST_SECONDS)
        except NotListening:
            return None
        except NoAnswer as error:
            raise ModelServerError("the model server did not answer") from error
        except BadReply as error:
            raise ModelServerError(f"the model server {error}") from error
        models = reply.get("models") if isinstance(reply, dict) else None
        if not isinstance(models, list):
            raise ModelServerError("the model server's list of loaded models was unreadable")
        names = [entry.get("name") for entry in models if isinstance(entry, dict)]
        if len(names) != len(models) or not all(isinstance(name, str) for name in names):
            raise ModelServerError("the model server's list of loaded models was unreadable")
        return [str(name) for name in names]

    def unload_all(self) -> list[str]:
        names = self.loaded()
        if not names:
            return []
        for name in names:
            try:
                # A request with no prompt and a keep-alive of zero unloads the model.
                post_json(
                    f"{self._base_url}/api/generate",
                    {"model": name, "keep_alive": 0},
                    REQUEST_SECONDS,
                )
            except (NotListening, NoAnswer, BadReply) as error:
                detail = str(error) or "did not answer"
                raise ModelServerError(
                    f"the model server {detail} when asked to unload {name}"
                ) from error

        # The server frees memory shortly after it answers, so wait until it says so.
        deadline = self._monotonic() + self._settle_seconds
        while True:
            still = self.loaded()
            if not still:
                return names
            if self._monotonic() >= deadline:
                raise ModelServerError(f"still in memory after unloading: {', '.join(still)}")
            self._sleep(POLL_SECONDS)
