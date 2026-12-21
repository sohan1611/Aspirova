"""Shared domain code used by every process: ORM models, settings, the DB
engine, plan gating, the AI and email seams, and deterministic business rules.

``core`` is the bottom layer and must not import any other package.
See docs/codebase-guide.md sec 3.
"""
