#!/usr/bin/env python3
"""Lint the knowledge base: structure (tables of contents, links, Markdown) and freshness (outdated content).

One command for people, coding agents and CI. Structural problems always fail; freshness findings
(old pages, libraries behind their latest release, Claude API version or model changes, broken
external links) are warnings unless --strict is given.

Usage:
    python3 scripts/lint.py                      # everything (freshness needs network access)
    python3 scripts/lint.py --offline            # structure only
    python3 scripts/lint.py --strict --report kb-audit.md --json kb-audit.json
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable


def run(name: str, cmd: list[str]) -> bool:
    result = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    ok = result.returncode == 0
    print(f"{'ok  ' if ok else 'FAIL'}  {name}")
    if not ok:
        output = (result.stdout + result.stderr).strip()
        print("      " + "\n      ".join(output.splitlines()[-20:]))
    return ok


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--offline", action="store_true", help="skip the freshness checks (no network)")
    ap.add_argument("--strict", action="store_true", help="fail on freshness findings too")
    ap.add_argument("--skip-links", action="store_true", help="freshness checks without probing external links")
    ap.add_argument("--max-age", type=int, default=120, help="days before a page counts as stale")
    ap.add_argument("--report", help="write the freshness report (Markdown) here")
    ap.add_argument("--json", help="write the freshness findings (JSON) here")
    args = ap.parse_args()

    print("Structure")
    structure_ok = all([
        run("tables of contents up to date", [PY, "scripts/generate_toc.py", "--check"]),
        run("relative links resolve", [PY, "scripts/check_links.py"]),
    ])
    if shutil.which("npx"):
        structure_ok &= run("markdownlint", ["npx", "--yes", "markdownlint-cli2@0.17.2", "**/*.md"])
    else:
        print("skip  markdownlint (npx not found; install Node.js to enable)")

    findings = 0
    if not args.offline:
        print("\nFreshness")
        with tempfile.TemporaryDirectory() as tmp:
            report = args.report or os.path.join(tmp, "kb-audit.md")
            data_path = args.json or os.path.join(tmp, "kb-audit.json")
            cmd = [PY, "scripts/kb_audit.py", "--max-age", str(args.max_age), "--out", report, "--json", data_path]
            if args.skip_links:
                cmd.append("--skip-links")
            if subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True).returncode != 0:
                print("FAIL  freshness audit could not run (network?)")
                return 1
            data = json.load(open(data_path, encoding="utf-8"))
            newest, documented = data["newest_api_version"], max(data["api_versions"] or [""])
            counts = {
                "newer Claude API version": int(bool(newest and documented and newest > documented)),
                "libraries behind their latest release": len(data["packages"]),
                "model IDs not in the current lineup": len(data["missing_models"]),
                "models deprecated or retired": len(data["deprecated_models_used"]),
                "broken or blocked external links": len(data["broken_links"]),
                f"pages older than {args.max_age} days": len(data["stale_pages"]),
            }
            for label, n in counts.items():
                print(f"{'ok  ' if n == 0 else 'warn'}  {label}: {n}")
            findings = sum(counts.values())
            if findings:
                where = args.report or "a report (pass --report kb-audit.md to keep it)"
                print(f"\nDetails in {where}; the update workflow is in AGENTS.md.")

    failed = not structure_ok or (args.strict and findings > 0)
    print(f"\n{'FAILED' if failed else 'PASSED'}: structure {'ok' if structure_ok else 'broken'}"
          + ("" if args.offline else f", {findings} freshness finding(s)"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
