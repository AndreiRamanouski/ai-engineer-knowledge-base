# Contributing to AI Engineer Knowledge Base

Thank you for considering a contribution! This project grows through community input, and every improvement — no matter how small — makes a difference.

---

## 📋 Before You Start

1. Check existing issues and PRs to avoid duplicate work
2. For large additions (new sections or topics), open an issue first to discuss
3. For small fixes (typos, code corrections, clarifications), just open a PR directly

---

## ✅ Content Standards

To keep the knowledge base consistent and high quality, please follow these guidelines:

### Format

- All files are written in **Markdown**
- Follow the structure of existing files in the same section
- Use headers consistently: `##` for main sections, `###` for subsections
- Code examples must be in fenced code blocks with the language specified

  ````markdown
  ```python
  # your code here
  ```
  ````

### Code Examples

- Use **Python 3.11+**; use **Go 1.22+** where a page builds in Go (raw API clients, MCP servers)
- Pin the library a page depends on in its **Applies to** line (e.g. `anthropic` SDK version)
- All code examples must be correct and runnable; read API keys from environment variables, never hard-code them
- Use current model IDs, and prefer one constant at the top of an example over IDs scattered through it
- Include comments that explain non-obvious parts
- Prefer practical, real-world examples over toy examples

### Writing Style

- Write from a **practitioner's perspective** — explain the "why", not just the "what"
- Use analogies where helpful (e.g. the KV cache as memoization of attention work)
- Avoid marketing language — be direct and honest about tradeoffs
- Include warnings and gotchas where relevant (mark with ⚠️)

---

## 🗂️ File Structure

Each topic file should follow this general structure:

```markdown
## Overview
Brief intro to the topic

## Core Concepts
Key concepts explained with examples

## Code Examples
Practical, working examples

## Common Pitfalls
Things to watch out for (use ⚠️)

## Best Practices
Recommended approaches

```

You don't need all sections for every PR — even a single well-written section is a valid contribution.

### Page header

Every page starts with a title and a metadata line:

```markdown
# Topic Title

> **Applies to:** Python 3.11+ · anthropic 2.x · **Last updated:** YYYY-MM-DD
```

- **Applies to** — the language and library versions the page depends on. Concept-only pages can say `Concepts (provider-agnostic)`.
- **Last updated** — update it whenever you change the content of a page.
- For beta or preview API features, say so and link the provider's docs.

### Numbers and benchmarks

- Don't present invented latencies, accuracy scores or "N× cheaper" figures as results. Either link the source, include a runnable eval or benchmark, or say clearly that the numbers are illustrative.
- Model prices, context window sizes and rate limits change often: link the provider's docs rather than copying the current values.
- Pages that contain illustrative numbers carry the ⚠️ *About the numbers in this guide* note under the title.

### File names, size and links

- Name files `N. Topic name.md` — one space after the number, no `4.0`-style numbers.
- Keep pages focused. If a page grows past ~2,000 lines, split it into numbered files (interview follow-up Q&A can live in an `Interview follow-ups/` subfolder).
- Link related pages in other sections under a `## See also` heading at the end of the page. Use relative links with spaces encoded as `%20`.

### Checks

CI runs these on every pull request; run them locally before pushing:

```bash
python3 scripts/lint.py --offline    # all structure checks in one command (below)
python3 scripts/generate_toc.py      # regenerate the linked tables of contents in the READMEs
python3 scripts/check_links.py       # verify that relative links resolve
npx markdownlint-cli2 "path/to/changed file.md"   # lint the files you changed
```

After an SDK or API version upgrade, and every few months, run the API smoke test. It checks the behaviours the pages document against the real Claude API (needs `ANTHROPIC_API_KEY`; costs a few cents) and names the page to revisit for each failure:

```bash
python3 scripts/smoke_test_api.py            # add --batch to include the slower batch check
```

To find outdated content (old pages, libraries behind their latest release, API version and model changes, broken external links), run `python3 scripts/lint.py`; it also runs the structure checks above. [AGENTS.md](AGENTS.md) describes the full update workflow, for people and for any coding agent.

---

## 🚀 How to Submit a PR

1. **Fork** the repository
2. **Create a branch** with a descriptive name:

   ```bash
   git checkout -b add-hybrid-search-page
   git checkout -b fix-tool-use-loop-example
   ```

3. **Make your changes**
4. **Commit** with a clear message:

   ```bash
   git commit -m "Add hybrid search page to RAG section"
   git commit -m "Fix stop_reason handling in tool use example"
   ```

5. **Push** and open a Pull Request against `main`
6. Fill out the PR template

---

## 🚫 What We Don't Accept

- Content copied directly from official documentation without transformation
- AI-generated content that hasn't been reviewed and validated by a human
- Topics unrelated to building software with AI models
- Self-promotional content or links

---

## 💬 Questions?

Open an issue with the `question` label and we'll get back to you.
