from pathlib import Path
from typing import Protocol


class UncertainJob(RuntimeError):
    """A submitted job has no known outcome. Reconcile it before sending another."""


class Provider(Protocol):
    def generate(self, request: dict, folder: Path) -> Path:
        """Return an immutable local video, recovering a known receipt when possible."""
        ...
