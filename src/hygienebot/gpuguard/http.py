"""JSON over HTTP for status addresses on this machine.

Standard library only, and never through a proxy: these calls go to services
running next to the bot, and a proxy setting meant for the internet must not
reroute them.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_MAX_REPLY_BYTES = 1_000_000


class NotListening(Exception):
    """The connection was refused: nothing is running at the address."""


class NoAnswer(Exception):
    """The address did not answer in time. Whatever is there may still be running."""


class BadReply(Exception):
    """Something answered, but not with usable JSON. The message is safe to show."""


def get_json(url: str, timeout: float) -> Any:
    # The address comes from the guard file, which accepts only http and https.
    request = urllib.request.Request(url, headers={"Accept": "application/json"})  # noqa: S310
    return _send(request, timeout)


def post_json(url: str, payload: dict[str, Any], timeout: float) -> Any:
    request = urllib.request.Request(  # noqa: S310 - http or https only, as above
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    return _send(request, timeout)


def _send(request: urllib.request.Request, timeout: float) -> Any:
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            raw: bytes = response.read(_MAX_REPLY_BYTES + 1)
    except urllib.error.HTTPError as error:
        error.close()
        raise BadReply(f"answered with status {error.code}") from error
    except urllib.error.URLError as error:
        if isinstance(error.reason, ConnectionRefusedError):
            raise NotListening from error
        raise NoAnswer(type(error.reason).__name__) from error
    except ConnectionRefusedError as error:
        raise NotListening from error
    except OSError as error:
        raise NoAnswer(type(error).__name__) from error
    if len(raw) > _MAX_REPLY_BYTES:
        raise BadReply("sent a reply too large to read")
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as error:
        raise BadReply("did not answer with JSON") from error
