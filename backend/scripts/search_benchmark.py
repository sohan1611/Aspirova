"""Report /search relevance with read-only GET requests.

Run from backend with `uv run python -m scripts.search_benchmark data/search_benchmark.json`.
Pass --base-url to measure a local or staging API. Input is a JSON or YAML list
of objects with q and optional expected_category, expected_suggestion (null
means absent), and expect_empty (boolean).
"""

import argparse
import json
from pathlib import Path
from statistics import mean

import httpx
import yaml

PUBLIC_API = "https://aspirova-api.onrender.com"
K = 10


def load_queries(path: Path) -> list[dict]:
    source = path.read_text(encoding="utf-8")
    queries = (
        yaml.safe_load(source) if path.suffix.lower() in {".yaml", ".yml"} else json.loads(source)
    )
    if not isinstance(queries, list) or not queries:
        raise ValueError("Expected a non-empty list of queries")
    for i, query in enumerate(queries, 1):
        if (
            not isinstance(query, dict)
            or not isinstance(query.get("q"), str)
            or not query["q"].strip()
        ):
            raise ValueError(f"Query {i} needs a non-empty q string")
        for key in ("expected_category", "expected_suggestion"):
            if query.get(key) is not None and not isinstance(query[key], str):
                raise ValueError(f"Query {i} needs a string or null for {key}")
        if "expect_empty" in query and not isinstance(query["expect_empty"], bool):
            raise ValueError(f"Query {i} needs a boolean for expect_empty")
    return queries


def run(client: httpx.Client, queries: list[dict]) -> int:
    scores = []
    suggestion_checks = []
    failed = False
    for query in queries:
        term = query["q"]
        try:
            response = client.get("search", params={"q": term, "limit": K})
            response.raise_for_status()
            body = response.json()
            results = body["items"][:K]
            total = body["total"]
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            print(f"{term!r} | ERROR {exc}")
            failed = True
            continue

        expected_category = query.get("expected_category")
        precision = "n/a"
        if expected_category:
            hits = sum(item.get("category") == expected_category for item in results)
            scores.append(hits / K)
            precision = f"{hits / K:.2f} ({hits}/{K} {expected_category})"

        suggestion = body.get("suggestion")
        suggestion_status = f"{suggestion!r} (unlabelled)"
        if "expected_suggestion" in query:
            expected = query["expected_suggestion"]
            matched = suggestion == expected
            suggestion_checks.append(matched)
            failed |= not matched
            suggestion_status = (
                f"{suggestion!r} ({'match' if matched else f'expected {expected!r}'})"
            )

        empty_status = ""
        if "expect_empty" in query and (total == 0) != query["expect_empty"]:
            empty_status = f" | expected {'zero results' if query['expect_empty'] else 'results'}"
            failed = True

        print(
            f"{term!r} | total={total} | precision@{K}={precision} | suggestion={suggestion_status}{empty_status}"
        )

    if scores:
        print(f"Mean precision@{K}={mean(scores):.2f} across {len(scores)} labelled queries")
    if suggestion_checks:
        print(f"Suggestion matches={sum(suggestion_checks)}/{len(suggestion_checks)}")
    return int(failed)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "queries", type=Path, help="YAML or JSON file with queries and expectations"
    )
    parser.add_argument(
        "--base-url", default=PUBLIC_API, help="API base URL (default: %(default)s)"
    )
    args = parser.parse_args()
    try:
        queries = load_queries(args.queries)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        parser.error(str(exc))
    with httpx.Client(base_url=args.base_url, timeout=20) as client:
        return run(client, queries)


if __name__ == "__main__":
    raise SystemExit(main())
