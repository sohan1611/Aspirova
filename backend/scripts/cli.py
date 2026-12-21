"""Small argparse helpers shared by the operator scripts in this package."""

import argparse


def positive_int(value: str) -> int:
    """argparse ``type=`` for options that must be a whole number of at least 1."""
    parsed = int(value)
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return parsed
