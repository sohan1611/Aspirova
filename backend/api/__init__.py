"""HTTP layer: the FastAPI app (``api.main``), one router module per URL area,
middleware, and response schemas.

Runs on the Render web service. It reads the catalogue and serves user actions;
it never crawls, never calls an AI provider SDK, and never sends mail itself.
Plan checks go through ``core.gating.can``. See docs/codebase-guide.md sec 3-4.
"""
