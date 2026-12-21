"""Everything that happens to listings after a fetch: ingest and dedup into
canonical opportunities, expiry, liveness checks and rescue, enrichment, and
composing notifications.

Every stage is idempotent: re-running it must not duplicate rows or emails.
``pipeline`` may import crawler adapters and ``core``, never ``api`` or
``scripts``.
See docs/codebase-guide.md sec 4.
"""
