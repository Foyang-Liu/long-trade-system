"""The kinds of text that an agent may hand in."""
from typing import Annotated

from pydantic import BeforeValidator, Field


def one_line(text: object) -> object:
    """The text goes into a plain email, where a line of its own could look like it came from the service."""
    return " ".join("".join(c if c.isprintable() else " " for c in text).split()) if isinstance(text, str) else text


OneLine = BeforeValidator(one_line)
Link = Annotated[str, Field(pattern=r"^https://[!-~]+$", max_length=500)]
