"""Command-line entry points, run as ``uv run python -m scripts.<name>``.

Scheduled jobs are called from .github/workflows; the rest are one-off
backfills, seed loaders, evaluations and founder operations. A script parses
arguments, opens a session, calls ``pipeline``/``core`` and reports; logic that
another entry point could need belongs in those packages instead.
See docs/codebase-guide.md sec 6.
"""
