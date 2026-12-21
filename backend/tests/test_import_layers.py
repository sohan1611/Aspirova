"""The backend packages import in one direction only.

    scripts/  ->  api/  ->  pipeline/  ->  crawlers/ (adapters)  ->  core/

A package may import the packages to its right, never to its left, with one
gap: api/ may not import crawlers/ at all, because the read path never crawls
(Doc 08 section 3). Two entry points sit outside the chain: crawlers/runner.py
orchestrates a crawl and may import pipeline/, and scripts/ may import
anything. Nothing imports scripts/ or crawlers/runner.py except scripts/ and
tests.

Keeping the direction fixed means core/ can be read and tested on its own, and
a change in api/ can never break a crawl. When this test fails, move the shared
code down to the lowest package that needs it (usually core/) instead of
importing upwards.
"""

import ast
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
PACKAGES = ("core", "crawlers", "pipeline", "api", "scripts")

# What each package may import from the other backend packages.
ALLOWED = {
    "core": set(),
    "crawlers": {"core"},
    "pipeline": {"core", "crawlers"},
    "api": {"core", "pipeline"},  # no crawlers: the API serves reads only
    "scripts": {"core", "crawlers", "pipeline", "api"},
}
# Files that may import more than their package does.
EXTRA_ALLOWED = {"crawlers/runner.py": {"pipeline"}}
# Modules only scripts/ (and tests) may import.
ENTRY_POINT_MODULES = {"crawlers.runner"}


def _imports(path: Path) -> list[tuple[int, str, set[str]]]:
    """Every absolute import in ``path``, including ones inside functions, as
    (line, module, the module plus any submodule it may name)."""
    found = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            # "from crawlers import runner" can name a module, not just a value.
            named = {node.module} | {f"{node.module}.{alias.name}" for alias in node.names}
            found.append((node.lineno, node.module, named))
        elif isinstance(node, ast.Import):
            found.extend((node.lineno, alias.name, {alias.name}) for alias in node.names)
    return found


def _source_files(package: str) -> list[Path]:
    return sorted((BACKEND / package).rglob("*.py"))


@pytest.mark.parametrize("package", PACKAGES)
def test_package_imports_point_down(package):
    violations = []
    for path in _source_files(package):
        relative = path.relative_to(BACKEND).as_posix()
        allowed = ALLOWED[package] | EXTRA_ALLOWED.get(relative, set()) | {package}
        for lineno, module, named in _imports(path):
            top = module.split(".")[0]
            if top in PACKAGES and top not in allowed:
                violations.append(f"{relative}:{lineno} imports {module}")
            elif package != "scripts" and named & ENTRY_POINT_MODULES:
                violations.append(f"{relative}:{lineno} imports the entry point {module}")
    assert not violations, "Imports against the package direction:\n" + "\n".join(violations)


def test_every_backend_package_has_a_rule():
    on_disk = {
        path.parent.name
        for path in BACKEND.glob("*/__init__.py")
        if path.parent.name not in {"tests", "migrations"}
    }
    assert on_disk <= set(PACKAGES), f"Add a layering rule for: {sorted(on_disk - set(PACKAGES))}"
