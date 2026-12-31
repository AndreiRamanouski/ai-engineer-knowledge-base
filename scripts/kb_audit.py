#!/usr/bin/env python3
"""Find what in the knowledge base may be out of date, and write a report an agent (or a person) can work through.

Checks, per page:
  - "Last updated" older than --max-age days
  - libraries and tools in the "Applies to" line that are behind the latest release (PyPI, Go proxy, GitHub)
  - the Claude API version the pages describe vs the versions listed in the official docs
  - Claude model IDs used in code that no longer appear in the models overview
  - external links that are broken (including docs pages that silently fall back to the docs home)

It only reads; it changes nothing. Needs network access; standard library only.

Usage:
    python3 scripts/kb_audit.py                       # Markdown report to stdout
    python3 scripts/kb_audit.py --out kb-audit.md --json kb-audit.json
    python3 scripts/kb_audit.py --skip-links --max-age 60
"""
import argparse
import datetime as dt
import json
import os
import re
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UA = {"User-Agent": "Mozilla/5.0 (kb-audit)"}
DOCS_MISSING_TITLE = "Documentation | Claude Platform"     # what platform.claude.com shows for unknown pages

# Display name in "Applies to" -> (registry, package). Names not listed here are reported as unchecked.
PACKAGES = {
    "anthropic": ("pypi", "anthropic"), "pydantic": ("pypi", "pydantic"), "pydantic-ai": ("pypi", "pydantic-ai"),
    "openai": ("pypi", "openai"), "google-genai": ("pypi", "google-genai"), "litellm": ("pypi", "litellm"),
    "langgraph": ("pypi", "langgraph"), "langfuse": ("pypi", "langfuse"), "voyageai": ("pypi", "voyageai"),
    "sentence-transformers": ("pypi", "sentence-transformers"), "pymongo": ("pypi", "pymongo"),
    "numpy": ("pypi", "numpy"), "PyTorch": ("pypi", "torch"), "uv": ("pypi", "uv"), "psycopg": ("pypi", "psycopg"),
    "ollama": ("pypi", "ollama"), "FastAPI": ("pypi", "fastapi"), "tiktoken": ("pypi", "tiktoken"),
    "sqlglot": ("pypi", "sqlglot"), "ruff": ("pypi", "ruff"), "rank-bm25": ("pypi", "rank-bm25"),
    "qdrant-client": ("pypi", "qdrant-client"), "pytest": ("pypi", "pytest"), "pandas": ("pypi", "pandas"),
    "mypy": ("pypi", "mypy"), "mcp": ("pypi", "mcp"), "httpx2": ("pypi", "httpx2"), "httpx": ("pypi", "httpx"),
    "PyMuPDF": ("pypi", "pymupdf"), "Pillow": ("pypi", "pillow"), "JupyterLab": ("pypi", "jupyterlab"),
    "MLX-LM": ("pypi", "mlx-lm"), "vLLM": ("pypi", "vllm"), "pgvector": ("github", "pgvector/pgvector"),
    "anthropic-sdk-go": ("go", "github.com/anthropics/anthropic-sdk-go"),
    "github.com/modelcontextprotocol/go-sdk": ("go", "github.com/modelcontextprotocol/go-sdk"),
    "Go SDK": ("go", "github.com/modelcontextprotocol/go-sdk"),
    "mongo-driver": ("go", "go.mongodb.org/mongo-driver"),
    "Ollama": ("github", "ollama/ollama"), "Qdrant": ("github", "qdrant/qdrant"),
}
VERSION = re.compile(r"v?(\d+)(?:\.(\d+|x))?")


def fetch(url: str, timeout: float = 20, limit: int | None = 400_000) -> tuple[int, str]:
    """GET a URL; returns (status, body). Link checks only need the start of a page; APIs need all of it."""
    req = urllib.request.Request(url, headers=UA)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, (r.read(limit) if limit else r.read()).decode("utf-8", "ignore")
    except urllib.error.HTTPError as e:
        return e.code, ""
    except Exception as e:                                   # DNS, TLS, timeout
        return 0, f"{type(e).__name__}: {e}"


def pages() -> list[str]:
    out = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d != "node_modules")
        rel = os.path.relpath(dirpath, ROOT)
        if rel == "." or not re.match(r"\d+\. ", rel):
            continue
        out += [os.path.join(dirpath, f) for f in sorted(filenames) if re.match(r"\d+\. .*\.md$", f)]
    return out


def header(text: str) -> tuple[list[str], dt.date | None]:
    m = re.search(r"^> \*\*Applies to:\*\* (.*?)(?: · \*\*Last updated:\*\* (\d{4}-\d{2}-\d{2}))?$", text, re.M)
    if not m:
        return [], None
    items = [i.strip() for i in m.group(1).split("·") if i.strip()]
    return items, dt.date.fromisoformat(m.group(2)) if m.group(2) else None


def split_item(item: str) -> tuple[str, str | None]:
    """'anthropic 2.x' -> ('anthropic', '2.x'); 'mcp 2.x (Python SDK)' -> ('mcp', '2.x')."""
    item = re.sub(r"\s*\(.*?\)", "", item).strip()
    m = re.match(r"(.+?)\s+v?(\d[\w.+-]*)$", item)
    if m:
        return m.group(1).strip(), m.group(2)
    m = re.match(r"(.+?)\s+v(\d+)$", item)
    return (m.group(1), m.group(2)) if m else (item, None)


def latest(registry: str, package: str) -> str | None:
    try:
        return _latest(registry, package)
    except (ValueError, KeyError, IndexError):            # unexpected response: report as unknown
        return None


def _latest(registry: str, package: str) -> str | None:
    if registry == "pypi":
        status, body = fetch(f"https://pypi.org/pypi/{package}/json", limit=None)
        return json.loads(body)["info"]["version"] if status == 200 else None
    if registry == "go":
        best = None
        for major in range(1, 10):                           # major versions >= 2 live at module path /vN
            path = package if major == 1 else f"{package}/v{major}"
            status, body = fetch(f"https://proxy.golang.org/{path}/@latest", limit=None)
            if status != 200:
                if major > 1:
                    break
                continue
            best = json.loads(body)["Version"].lstrip("v")
        return best
    if registry == "github":
        status, body = fetch(f"https://api.github.com/repos/{package}/releases/latest", limit=None)
        if status == 200:
            return json.loads(body).get("tag_name", "").lstrip("v") or None
        status, body = fetch(f"https://api.github.com/repos/{package}/tags", limit=None)
        return json.loads(body)[0]["name"].lstrip("v") if status == 200 and body.startswith("[") else None
    return None


def behind(documented: str, current: str) -> bool:
    d, c = VERSION.match(documented), VERSION.match(current)
    if not d or not c:
        return False
    d_major, c_major = int(d.group(1)), int(c.group(1))
    if c_major != d_major:
        return c_major > d_major
    if d_major == 0 and d.group(2) not in (None, "x") and c.group(2) not in (None, "x"):
        return int(c.group(2)) > int(d.group(2))             # 0.x: a minor bump can break things
    return False


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--max-age", type=int, default=120, help="days before a page counts as stale")
    ap.add_argument("--skip-links", action="store_true")
    ap.add_argument("--out", help="write the Markdown report here instead of stdout")
    ap.add_argument("--json", help="also write findings as JSON")
    args = ap.parse_args()
    today = dt.date.today()

    page_info, uses, links, model_ids, api_versions = {}, {}, {}, {}, {}
    for path in pages():
        rel = os.path.relpath(path, ROOT)
        text = open(path, encoding="utf-8").read()
        items, updated = header(text)
        page_info[rel] = {"updated": updated.isoformat() if updated else None,
                          "age_days": (today - updated).days if updated else None}
        for item in items:
            name, version = split_item(item)
            if name == "Claude API version" and version:
                api_versions.setdefault(version, []).append(rel)
            elif version:
                uses.setdefault(name, []).append((rel, version))
        prose = re.sub(r"`[^`\n]*`", "", re.sub(r"^```.*?^```", "", text, flags=re.S | re.M))
        for url in re.findall(r"\]\((https?://[^)\s]+)\)", prose):
            links.setdefault(url, []).append(rel)
        code = "\n".join(re.findall(r"```\w*\n(.*?)```", text, re.S))
        for mid in set(re.findall(r'"(claude-[a-z]+-[0-9][a-z0-9-]*)"', code)):
            model_ids.setdefault(mid, []).append(rel)

    # Packages: one registry lookup per package, in parallel
    names = sorted(n for n in uses if n in PACKAGES)
    with ThreadPoolExecutor(8) as pool:
        latest_versions = dict(zip(names, pool.map(lambda n: latest(*PACKAGES[n]), names), strict=True))
    package_findings = []
    for name in names:
        cur = latest_versions[name]
        for rel, ver in uses[name]:
            if cur and behind(ver, cur):
                kind = "minimum version: verify the code with the new major" if ver.endswith("+") else "behind"
                package_findings.append({"page": rel, "package": name, "documented": ver, "latest": cur,
                                         "kind": kind})
    unchecked = sorted(n for n in uses if n not in PACKAGES)

    # Claude API version and model IDs, from the official docs
    _, versioning = fetch("https://platform.claude.com/docs/en/api/versioning.md", limit=None)
    listed = sorted(set(re.findall(r"^\s*\*\s+`(\d{4}-\d{2}-\d{2})`", versioning, re.M)))
    newest_api = listed[-1] if listed else None
    _, models_doc = fetch("https://platform.claude.com/docs/en/about-claude/models/overview.md", limit=None)
    current_models = sorted(set(re.findall(r"`(claude-[a-z]+-[0-9][a-z0-9-]*)`", models_doc)))
    _, deprecations = fetch("https://platform.claude.com/docs/en/about-claude/model-deprecations.md", limit=None)
    # The status table lists every model, active or not: | API model name | Current state | Deprecated | Retirement |
    model_status = {}
    for row in re.finditer(r"^\|\s*`?(claude-[a-z0-9-]+)`?\s*\|\s*([A-Za-z ]+?)\s*\|[^|]*\|\s*([^|]*?)\s*\|\s*$",
                           deprecations, re.M):
        model_status[row[1]] = (row[2], row[3])
    deprecated = {}
    for m in model_ids:
        hit = model_status.get(m) or next((v for k, v in model_status.items() if re.fullmatch(rf"{re.escape(m)}-\d{{8}}", k)), None)
        if hit and hit[0].lower() != "active":
            deprecated[m] = f"{hit[0]}, retirement {hit[1]}"
    missing_models = {m: p for m, p in model_ids.items() if current_models and m not in current_models}

    # Links
    broken = []
    if not args.skip_links:
        def probe(url: str) -> tuple[str, int, str]:
            status, body = fetch(url)
            title = (re.search(r"<title>([^<]*)", body) or [None, ""])[1].strip()
            return url, status, title
        with ThreadPoolExecutor(12) as pool:
            for url, status, title in pool.map(probe, sorted(links)):
                if status == 0 or status == 404 or status >= 500:
                    broken.append({"url": url, "status": status or "unreachable", "pages": links[url]})
                elif "platform.claude.com/docs" in url and title == DOCS_MISSING_TITLE:
                    broken.append({"url": url, "status": "docs page missing", "pages": links[url]})
                elif status in (401, 403, 429):
                    broken.append({"url": url, "status": f"{status} (blocked; check by hand)", "pages": links[url]})

    stale = sorted((p for p, i in page_info.items() if i["age_days"] is not None and i["age_days"] > args.max_age),
                   key=lambda p: -page_info[p]["age_days"])
    no_date = sorted(p for p, i in page_info.items() if i["updated"] is None)

    # Report
    lines = [f"# Knowledge base audit — {today.isoformat()}", "",
             f"{len(page_info)} pages, {len(links)} external links, {len(names)} libraries checked.", ""]

    lines += ["## Claude API version", ""]
    if newest_api:
        documented = ", ".join(f"`{v}` ({len(p)} pages)" for v, p in sorted(api_versions.items()))
        flag = " ⚠️ **newer version available — read its migration guide**" \
            if api_versions and newest_api > max(api_versions) else ""
        lines += [f"- Pages describe: {documented or 'none'}", f"- Newest in the docs: `{newest_api}`{flag}", ""]
    else:
        lines += ["- Could not read the versioning page.", ""]

    lines += ["## Libraries behind the latest release", ""]
    if package_findings:
        lines += ["| Page | Library | Page says | Latest | Meaning |", "|---|---|---|---|---|"]
        lines += [f"| {f['page']} | {f['package']} | {f['documented']} | {f['latest']} | {f['kind']} |"
                  for f in package_findings]
    else:
        lines += ["None."]
    if unchecked:
        lines += ["", "Not checked automatically: " + ", ".join(unchecked)]
    lines += [""]

    lines += ["## Model IDs not in the current models overview", ""]
    if current_models:
        lines += ["Current lineup in the docs: " + ", ".join(f"`{m}`" for m in current_models), ""]
        for m, used_in in sorted(missing_models.items()):
            files = sorted(set(used_in))
            where = ", ".join(files[:3]) + (f" and {len(files) - 3} more" if len(files) > 3 else "")
            status = (f"⚠️ {deprecated[m]}" if m in deprecated
                      else "active" if m in model_status or any(k.startswith(m + "-") for k in model_status)
                      else "not on the deprecations page")
            lines.append(f"- `{m}` — {len(files)} pages ({status}) — e.g. {where}")
        if not missing_models:
            lines.append("None.")
        lines += ["", "Older models keep working until retired; check the deprecations page before changing "
                  "examples: https://platform.claude.com/docs/en/about-claude/model-deprecations"]
    else:
        lines += ["Could not read the models overview."]
    lines += [""]

    lines += ["## Broken or blocked links", ""]
    if args.skip_links:
        lines += ["Skipped."]
    else:
        lines += [f"- {b['url']} — {b['status']} — in {', '.join(sorted(set(b['pages'])))}"
                  for b in broken] or ["None."]
    lines += [""]

    lines += [f"## Pages not updated in {args.max_age}+ days", ""]
    lines += [f"- {p} ({page_info[p]['updated']}, {page_info[p]['age_days']} days)" for p in stale] or ["None."]
    if no_date:
        lines += ["", "Pages without a Last updated date: " + ", ".join(no_date)]
    lines += ["", "---", "", "Next: follow the update workflow in AGENTS.md for each finding, and run "
              "`python3 scripts/smoke_test_api.py` if you have an API key."]

    report = "\n".join(lines) + "\n"
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(report)
        print(f"Report written to {args.out}")
    else:
        sys.stdout.write(report)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump({"date": today.isoformat(), "api_versions": api_versions, "newest_api_version": newest_api,
                       "current_models": current_models, "deprecated_models_used": sorted(deprecated),
                       "packages": package_findings, "unchecked": unchecked, "missing_models": missing_models,
                       "broken_links": broken, "stale_pages": stale, "pages": page_info}, f, indent=2)
    return 0


if __name__ == "__main__":
    sys.exit(main())
