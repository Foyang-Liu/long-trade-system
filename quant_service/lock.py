"""Makes sure that a program runs only once at a time."""
import fcntl
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


class AlreadyRunning(Exception):
    """Two at once would do everything twice."""


@contextmanager
def hold(path: Path, message: str) -> Iterator[None]:
    """The operating system releases the lock when the program ends, also after a crash. Raises AlreadyRunning."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise AlreadyRunning(message) from None
        yield
