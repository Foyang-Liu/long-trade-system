"""One file per run with every step, so that you can see why an agent said something.

The files hold excerpts of licensed data. They stay in data/agent-runs, outside git. The daily service deletes them
after 90 days, and so does every start of the agents.
"""
import json
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel

from quant_service.advice.run_files import delete_old_run_files, folder_name

UNREADABLE = {"signature", "encrypted_content", "encrypted_index"}  # Only Anthropic can read these.


def new_folder(logs: Path, name: str, now: datetime) -> Path:
    """A folder for this start of the program."""
    delete_old_run_files(logs, now)
    folder = logs / folder_name(name, now)
    folder.mkdir(parents=True, exist_ok=True)
    return folder


class RunLog:
    def __init__(self, path: Path, clock: Callable[[], datetime]):
        self.path, self._clock = path, clock

    def write(self, what: str, content: object) -> None:
        line = {"at": self._clock().isoformat(timespec="seconds"), what: _readable(content)}
        with self.path.open("a") as file:
            file.write(json.dumps(line) + "\n")


def _readable(value: object) -> object:
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json", exclude_none=True)
    if isinstance(value, dict):
        is_file = value.get("type") == "base64"
        return {key: "(left out)" if key in UNREADABLE or (is_file and key == "data") else _readable(item)
                for key, item in value.items()}
    return [_readable(item) for item in value] if isinstance(value, list | tuple) else value
