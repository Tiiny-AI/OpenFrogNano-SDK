"""Locate the OpenFrogNano harness without importing its benchmark runtime."""

from pathlib import Path


def harness_root() -> Path:
    """Directory containing the bundled swebench sources in a checkout or wheel."""
    return Path(__file__).resolve().parent.parent
