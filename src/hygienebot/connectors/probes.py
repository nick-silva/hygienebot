"""Health checks shared by real connectors and their stand-ins."""

from __future__ import annotations

from pydantic import BaseModel

from hygienebot.connectors.base import Health
from hygienebot.ports import ModelOutputError, ModelPort, PortError

PROBE_PROMPT = (
    "This is a connection test. Reply with the sum of 2 and 2 in the field `answer`, "
    "and the single word ready in the field `status`."
)


class ModelProbe(BaseModel):
    """The smallest schema that proves a model can return structured output."""

    answer: int
    status: str


async def probe_model(model: ModelPort, label: str) -> Health:
    """Make one schema-constrained call. The bot cannot work without this ability."""
    fix = (
        "Choose a model that supports schema-constrained (structured) output, "
        "check the address and key, then press Test."
    )
    try:
        reply = await model.complete(PROBE_PROMPT, ModelProbe)
    except ModelOutputError as error:
        return Health.failing(f"{label} answered, but not in the requested structure: {error}", fix)
    except PortError as error:
        return Health.failing(f"{label} could not be asked. {error}", error.fix or fix)
    if reply.answer != 4:
        return Health.failing(
            f"{label} returned structured output with a wrong answer to a trivial sum.", fix
        )
    return Health.ok(f"{label} returned valid structured output.")
