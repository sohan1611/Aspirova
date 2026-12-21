"""Source adapters (one per source type, implementing
``core.adapters.SourceAdapter``) and ``crawlers.runner``, the crawl entry point.

Crawlers run only as GitHub Actions jobs, never inside the API process.
Adapters fetch and parse and should depend only on ``core``; ``pipeline.ingest``
does every database write, and the runner orchestrates the two.
See docs/codebase-guide.md sec 3, sec 4.1 and sec 8 ("Add a crawl source").
"""
