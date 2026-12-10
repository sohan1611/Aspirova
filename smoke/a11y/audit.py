"""Report accessibility findings across the public site."""

import argparse
import json
import os
from collections import Counter, defaultdict
from pathlib import Path
from time import monotonic, sleep
from urllib.parse import quote
from urllib.request import urlopen

from playwright.sync_api import Browser, Error, Page, Route, sync_playwright

from conftest import ARTIFACTS, site_headers

PAGES = (
    "/",
    "/jobs",
    "/internships",
    "/competitions",
    "/scholarships",
    "/calendar",
    "/companies",
    "/companies/page/2",
    "/programmes",
    "/pricing",
    "/about",
    "/report",
)
VIEWPORTS = (
    (320, 720, "320×720"),
    (390, 844, "390×844"),
    (768, 1024, "768×1024"),
    (1440, 900, "1440×900"),
    (640, 400, "640×400 (200% zoom equivalent of 1280×800)"),
)
TAGS = ("wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa")
IMPACTS = ("critical", "serious", "moderate", "minor", "unknown")

DESCRIBE_ELEMENT = """element => {
    const tag = element.tagName.toLowerCase();
    if (element.id) return tag + "#" + CSS.escape(element.id);
    return tag + [...element.classList].slice(0, 2)
        .map(name => "." + CSS.escape(name)).join("");
}"""

PAGE_METRICS = f"""() => {{
    const describe = {DESCRIBE_ELEMENT};
    const visible = element =>
        element.checkVisibility({{checkOpacity: true, checkVisibilityCSS: true}});
    const width = document.documentElement.scrollWidth;
    const overflowing = width > innerWidth + 1;
    const offenders = [];
    if (overflowing) {{
        for (const element of document.body.querySelectorAll("*")) {{
            if (!visible(element)) continue;
            let {{left, right}} = element.getBoundingClientRect();
            for (let parent = element.parentElement; parent !== document.body;
                 parent = parent.parentElement) {{
                if (getComputedStyle(parent).overflowX === "visible") continue;
                const bounds = parent.getBoundingClientRect();
                left = Math.max(left, bounds.left);
                right = Math.min(right, bounds.right);
            }}
            if (right > left && (left < -1 || right > innerWidth + 1)) {{
                offenders.push(describe(element));
                if (offenders.length === 3) break;
            }}
        }}
    }}
    const interactive = document.querySelectorAll([
        "a[href]", "button", "input:not([type=hidden])", "select", "textarea",
        "summary", "audio[controls]", "video[controls]",
        "[contenteditable]:not([contenteditable=false])", "[tabindex]", "[role=button]",
        "[role=link]", "[role=checkbox]", "[role=radio]", "[role=switch]", "[role=tab]",
        "[role=menuitem]", "[role=combobox]", "[role=slider]", "[role=spinbutton]",
    ].join(","));
    const smallTargets = [...interactive].filter(element => {{
        if (!visible(element) || element.matches(":disabled") ||
            element.closest("[inert]")) {{
            return false;
        }}
        const {{width, height}} = element.getBoundingClientRect();
        return width > 0 && height > 0 && (width < 24 || height < 24);
    }}).length;
    const longAnimation = document.getAnimations().some(animation =>
        animation instanceof CSSAnimation && animation.playState === "running" &&
        animation.effect?.getComputedTiming().activeDuration > 10
    );
    return {{
        overflow: {{
            detected: overflowing, scroll_width: width, inner_width: innerWidth,
            offenders,
        }},
        small_targets: smallTargets,
        running_css_animation_over_10ms: longAnimation,
    }};
}}"""

FOCUS_METRICS = f"""() => {{
    const describe = {DESCRIBE_ELEMENT};
    const element = document.activeElement;
    if (!element) return {{element: null, visible_indicator: false}};
    const style = getComputedStyle(element);
    return {{
        element: describe(element),
        visible_indicator: style.outlineStyle !== "none" || style.boxShadow !== "none",
    }};
}}"""

AXE_RUN = """async tags => {
    let timeout;
    try {
        const result = await Promise.race([
            axe.run({runOnly: {type: "tag", values: tags}}),
            new Promise((_, reject) => {
                timeout = setTimeout(() => reject(new Error("axe timed out")), 10000);
            }),
        ]);
        const byImpact = {};
        for (const rule of result.violations) {
            const impact = rule.impact ?? "unknown";
            (byImpact[impact] ??= []).push({
                id: rule.id,
                node_count: rule.nodes.length,
                targets: rule.nodes.slice(0, 2).map(node => node.target),
            });
        }
        return byImpact;
    } finally {
        clearTimeout(timeout);
    }
}"""


def detail_paths(api_url: str, errors: list[str]) -> list[str]:
    try:
        with urlopen(f"{api_url}/feed?limit=1", timeout=30) as response:
            row = json.load(response)["items"][0]
        candidates = (
            ("/opportunity", row.get("slug")),
            ("/companies", (row.get("company") or {}).get("slug")),
        )
    except (
        OSError,
        ValueError,
        KeyError,
        IndexError,
        TypeError,
        AttributeError,
    ) as err:
        errors.append(f"Feed detail page discovery failed ({type(err).__name__}).")
        return []
    paths = []
    for prefix, slug in candidates:
        if isinstance(slug, str) and slug:
            paths.append(f"{prefix}/{quote(slug, safe='')}")
        else:
            errors.append(f"The first feed item has no slug for {prefix}.")
    return paths


def read_only(route: Route) -> None:
    request = route.request
    headers = request.headers
    if (
        request.method != "GET"
        or headers.get("next-router-prefetch") == "1"
        or "prefetch" in headers.get("purpose", "").lower()
        or "prefetch" in headers.get("sec-purpose", "").lower()
    ):
        route.abort()
    elif extra := site_headers(request.url):
        # Playwright can propagate continue_ headers through redirects.
        # Resolve this hop alone and let Chromium handle a redirect without the token.
        try:
            response = route.fetch(
                headers={**headers, **extra}, max_redirects=0, timeout=12_000
            )
        except Error:
            route.abort()
            return
        try:
            route.fulfill(response=response)
        finally:
            response.dispose()
    else:
        route.continue_()


def navigate(page: Page, url: str) -> None:
    response = page.goto(url, wait_until="load", timeout=12_000)
    if response is None or response.status != 200:
        status = response.status if response is not None else "no response"
        raise Error(f"Page returned {status}")


def run_audit(
    browser: Browser, site: str, paths: list[str], axe: str, report: dict
) -> None:
    interval = float(os.environ.get("SMOKE_PAGE_INTERVAL_SECONDS", "4"))
    previous_start = 0.0
    for width, height, label in VIEWPORTS:
        context = browser.new_context(
            viewport={"width": width, "height": height},
            reduced_motion="reduce",
            locale="en-IN",
            timezone_id="Asia/Kolkata",
            service_workers="block",
            bypass_csp=True,
        )
        context.route("**/*", read_only)
        context.route_web_socket("**/*", lambda socket: socket.close())
        try:
            for path in paths:
                result = {
                    "path": path,
                    "viewport": label,
                    "width": width,
                    "height": height,
                }
                report["pages"].append(result)
                page = context.new_page()
                try:
                    sleep(max(0, previous_start + interval - monotonic()))
                    previous_start = monotonic()
                    navigate(page, f"{site}{path}")
                    result.update(page.evaluate(PAGE_METRICS))
                    try:
                        page.add_script_tag(content=axe)
                        result["violations"] = page.evaluate(AXE_RUN, TAGS)
                    except Error as error:
                        result["error"] = str(error).splitlines()[0]
                    if path == "/" and width == 1440:
                        for step in range(1, 16):
                            page.keyboard.press("Tab")
                            focus = page.evaluate(FOCUS_METRICS)
                            report["focus"].append({"tab": step, **focus})
                except Error as error:
                    result["error"] = str(error).splitlines()[0]
                finally:
                    page.close()
        finally:
            context.close()


def summarize(report: dict) -> tuple[str, Counter]:
    rules = Counter()
    nodes = Counter()
    page_rules = defaultdict(Counter)
    overflows = []
    errors = list(report["errors"])
    for page in report["pages"]:
        path, viewport = page["path"], page["viewport"]
        for impact, violations in page.get("violations", {}).items():
            rules[impact] += len(violations)
            nodes[impact] += sum(rule["node_count"] for rule in violations)
            page_rules[path][impact] += len(violations)
        overflow = page.get("overflow", {})
        if overflow.get("detected"):
            elements = ", ".join(overflow["offenders"]) or "No element identified"
            overflows.append(f"- {path} at {viewport} · {elements}")
        if page.get("error"):
            errors.append(f"{path} at {viewport} · {page['error']}")

    lines = [
        "# Public accessibility audit",
        "",
        f"Axe completed {completed_checks(report)} "
        f"of {report['planned']} page and viewport checks.",
        "",
        "| Impact | Rule occurrences | Affected nodes |",
        "| --- | ---: | ---: |",
        *(f"| {impact} | {rules[impact]} | {nodes[impact]} |" for impact in IMPACTS),
        "",
        "## Pages with the most violations",
        "",
    ]
    worst = sorted(
        page_rules, key=lambda path: tuple(-page_rules[path][i] for i in IMPACTS)
    )
    for path in worst[:10]:
        counts = ", ".join(
            f"{page_rules[path][i]} {i}" for i in IMPACTS if page_rules[path][i]
        )
        lines.append(f"- {path} · {counts}")
    if not worst:
        lines.append("No axe violations recorded.")
    lines += ["", "## Horizontal overflow", ""]
    lines.extend(overflows or ["No overflow recorded."])
    lines += ["", "## Keyboard focus on / at 1440×900", ""]
    for step in report["focus"]:
        indicator = "visible" if step["visible_indicator"] else "missing"
        lines.append(f"- Tab {step['tab']} · {step['element']} · indicator {indicator}")
    if not report["focus"]:
        lines.append("No focus results recorded.")
    if errors:
        lines += ["", "## Checks with errors", ""]
        lines.extend(f"- {error}" for error in errors)
    return "\n".join(lines) + "\n", rules


def completed_checks(report: dict) -> int:
    return sum("violations" in page for page in report["pages"])


def exit_code(report: dict, rules: Counter, fail_on: str | None) -> int:
    if (
        completed_checks(report) < report["planned"]
        or report["errors"]
        or any(page.get("error") for page in report["pages"])
    ):
        return 1
    if fail_on == "critical":
        return int(rules["critical"] > 0)
    if fail_on == "serious":
        return int(rules["critical"] + rules["serious"] > 0)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fail-on", choices=("critical", "serious"))
    args = parser.parse_args()
    site = os.environ.get("SMOKE_SITE_URL", "https://www.aspirova.org").rstrip("/")
    api = os.environ.get("SMOKE_API_URL", "https://aspirova-api.onrender.com").rstrip(
        "/"
    )
    report = {
        "site": site,
        "wcag_tags": TAGS,
        "planned": (len(PAGES) + 2) * len(VIEWPORTS),
        "pages": [],
        "focus": [],
        "errors": [],
    }
    try:
        axe = Path(os.environ["AXE_PATH"]).read_text(encoding="utf-8")
        paths = [*PAGES, *detail_paths(api, report["errors"])]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                run_audit(browser, site, paths, axe, report)
            finally:
                browser.close()
    except (OSError, KeyError, ValueError, Error) as error:
        report["errors"].append(f"Audit failed ({type(error).__name__}).")

    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    (ARTIFACTS / "a11y-report.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    summary, rules = summarize(report)
    if summary_path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary_path).open("a", encoding="utf-8") as output:
            output.write(summary)
    else:
        print(summary, end="")
    return exit_code(report, rules, args.fail_on)


if __name__ == "__main__":
    raise SystemExit(main())
