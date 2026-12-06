"""Asking the model, with a second chance for an answer that cannot be used.

The bot asks at temperature 0, where the same prompt brings back the same
answer, so the second try carries a note that says what was wrong with the
first. An answer that still cannot be used is dropped by the caller, never
guessed at.
"""

from __future__ import annotations

from hygienebot.ports import ModelOutputError, ModelPort, SchemaT

RETRY_NOTE = (
    "\n\nYour first answer to this could not be used: {problem}. Answer again with one "
    "JSON object that matches the schema, and nothing else. Keep any reasoning short."
)


async def ask(model: ModelPort, prompt: str, schema: type[SchemaT]) -> SchemaT:
    """The model's answer, validated against `schema`, at a second try if need be.

    Raises ModelOutputError when neither answer can be used, with a whole
    sentence that says why. Any other PortError, such as a server that cannot
    be reached or a prompt too long to send, is raised at once, because asking
    again would not help.
    """
    try:
        return await model.complete(prompt, schema)
    except ModelOutputError as error:
        problem = str(error)
    try:
        return await model.complete(prompt + RETRY_NOTE.format(problem=problem), schema)
    except ModelOutputError as error:
        if str(error) == problem:
            raise ModelOutputError(f"The model was asked twice, and both times {error}.") from error
        raise ModelOutputError(
            f"The model was asked twice, and neither answer could be used: first {problem}, "
            f"then {error}."
        ) from error
