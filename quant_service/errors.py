"""Describes an error for the database, a page, an email or the log, without anything private."""
import traceback
from pathlib import Path


def describe(error: BaseException) -> str:
    """Our own errors are written to be read. Text from a library can hold a key, so only its type and place are kept."""
    name = type(error).__name__
    if type(error).__module__.startswith("quant_service."):
        return f"{name}: {error}"
    frames = traceback.extract_tb(error.__traceback__)
    ours = [frame for frame in frames if "quant_service" in Path(frame.filename).parts] or frames
    return f"{name} in {Path(ours[-1].filename).name}, line {ours[-1].lineno}" if ours else name


def trace(error: BaseException) -> str:
    """Where it happened, for the log. Unlike a normal traceback, it leaves out the error's own text."""
    return f"{describe(error)}\n{''.join(traceback.format_tb(error.__traceback__))}"
