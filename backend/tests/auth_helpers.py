"""Bearer header for tests that stub the Supabase response."""


def fake_bearer() -> str:
    return "Bearer test.payload.signature"
