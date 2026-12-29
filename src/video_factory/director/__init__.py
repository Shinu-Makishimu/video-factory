"""Turn a short authored direction into a storyboard and a v4 scenario."""

from .compiler import orders, scenario
from .document import cast_pictures, load, portraits
from .shots import review

__all__ = ["cast_pictures", "lint", "load", "orders", "portraits", "review", "scenario"]


def lint(path, document=None):
    """Check a file or its proposed contents with the same relative paths."""
    doc = load(path, document)
    shots, notes = review(doc)
    return doc, shots, orders(doc, shots), notes
