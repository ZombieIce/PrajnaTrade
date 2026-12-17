"""Operator entry; lower-level workspace setup is independent of research grant consumers."""

from .etf_locator import locate_etf
from .setup import main as setup


def main(argv: list[str] | None = None) -> int:
    return setup(argv, locate_etf=locate_etf)
