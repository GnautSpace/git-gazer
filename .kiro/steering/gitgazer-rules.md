# GitGazer Project Rules

## Tech Stack

- **Runtime**: Python 3.11+ — use `match` statements, `tomllib`, and other 3.11+ stdlib features where appropriate.
- **CLI**: Built with [Typer](https://typer.tiangolo.com/) — no argparse or click directly.
- **Web preview**: [FastAPI](https://fastapi.tiangolo.com/) with [Jinja2](https://jinja.palletsprojects.com/) templates; single lightweight process, no separate frontend build step.
- **Diagram rendering**: [Mermaid.js](https://mermaid.js.org/) via CDN in HTML templates — never bundle Mermaid locally.
- **Testing**: [pytest](https://pytest.org/) for unit/integration tests; [Hypothesis](https://hypothesis.readthedocs.io/) for property-based tests on any function that transforms text or graph data.
- **HTTP client**: [httpx](https://www.python-httpx.org/) for all outbound requests — no `requests` library.
- **No other frameworks** may be introduced without updating this file and the design doc.

---

## README Preservation

The `gitgazer scan` command patches `README.md` files. The following rules are **mandatory** and must be enforced at the code level (not just by convention):

1. Only replace content that falls strictly between the markers:
   ```
   <!-- GITGAZER:START -->
   <!-- GITGAZER:END -->
   ```
2. If the markers are absent, **append** them (with generated content between) at the end of the file — never overwrite existing content.
3. Everything outside the markers is **read-only**. The patch function must never touch lines before `<!-- GITGAZER:START -->` or after `<!-- GITGAZER:END -->`.
4. A property-based test with Hypothesis must verify this invariant: for any arbitrary human prose prepended or appended to the marked section, the patch function leaves it unchanged.

---

## Mermaid Safety Rules

Violations of these rules must cause the diagram builder to raise a `MermaidSafetyError` rather than silently emit broken syntax.

1. **Quote node labels**: Any label containing spaces, punctuation, parentheses, or special characters must be wrapped in double quotes:
   ```
   A["my label (with parens)"] --> B["another node"]
   ```
2. **Node cap**: Graphs are capped at **20 nodes**. When the repository analysis produces more than 20 logical components, group them using `subgraph` blocks so the rendered graph never exceeds 20 top-level nodes.
3. **Syntax validation**: Before writing any Mermaid block to a file or HTTP response, run it through the project's internal `validate_mermaid(diagram: str) -> None` function. This function must check for unquoted labels and unclosed brackets and raise `MermaidSafetyError` on failure.
4. **Graph type**: Always use `flowchart LR` (left-to-right) for architectural diagrams unless the user explicitly requests a different direction.

---

## Loop Prevention

GitGazer must not trigger itself in CI loops. Enforce these rules in the GitHub Actions workflow and in any code that inspects commit metadata:

1. **Skip-CI tag**: Skip all processing for commits whose message contains `[skip ci]` (case-insensitive).
2. **Bot author**: Skip all processing for commits authored by `github-actions[bot]` or any author whose login ends with `[bot]`.
3. **Self-generated commits**: Any commit made by the GitGazer workflow itself must include `[skip ci]` in its message. This is enforced in the workflow YAML via `git commit -m "chore: update README diagram [skip ci]"`.
4. These checks must be implemented as a standalone `should_skip(commit_message: str, author_login: str) -> bool` function covered by unit tests.

---

## General Coding Standards

- All public functions and classes must have docstrings.
- Type annotations are required on all function signatures.
- Maximum line length: 100 characters.
- Format with `black`, lint with `ruff`.
- Never hardcode secrets; use environment variables loaded via `python-dotenv`.
- Log with the stdlib `logging` module; no `print()` in library code (only in CLI entry points).
