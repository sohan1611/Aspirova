import pytest

from a11y.audit import exit_code, summarize


@pytest.mark.parametrize(
    ("page_result", "errors", "fail_on", "completed", "expected"),
    [
        ({}, [], None, 0, 1),
        ({"error": "axe timed out"}, [], None, 0, 1),
        ({"violations": {}, "error": "focus check failed"}, [], None, 1, 1),
        ({"violations": {}}, ["Detail discovery failed"], None, 1, 1),
        ({"violations": {"serious": [{"node_count": 1}]}}, [], "serious", 1, 1),
        ({"violations": {"serious": [{"node_count": 1}]}}, [], "critical", 1, 0),
        ({"violations": {}}, [], "serious", 1, 0),
    ],
)
def test_audit_exit_code(page_result, errors, fail_on, completed, expected) -> None:
    report = {
        "planned": 1,
        "pages": [{"path": "/", "viewport": "320×720", **page_result}],
        "errors": errors,
        "focus": [],
    }
    summary, rules = summarize(report)

    assert f"Axe completed {completed} of 1 page and viewport checks." in summary
    assert exit_code(report, rules, fail_on) == expected
