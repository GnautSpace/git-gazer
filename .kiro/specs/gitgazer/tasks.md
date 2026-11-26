# GitGazer — Task Breakdown

## Phase 0 · Scaffolding

- [ ] 0.1 — Create `pyproject.toml` with project metadata, dependencies, and `[project.scripts] gitgazer = "gitgazer.cli:app"`.
- [ ] 0.2 — Create empty package skeleton: `gitgazer/__init__.py`, `cli.py`, `analyser.py`, `diagram.py`, `readme_patcher.py`, `ci_guard.py`, `models.py`.
- [ ] 0.3 — Create `tests/` directory with empty `__init__.py`.
- [ ] 0.4 — Install package in editable mode: `pip install -e ".[dev]"`.
- [ ] 0.5 — Add `black` and `ruff` config sections to `pyproject.toml` (line-length 100).

## Phase 1 · Loop Prevention (no external dependencies)

- [ ] 1.1 — Implement `should_skip(commit_message, author_login) -> bool` in `ci_guard.py`.
- [ ] 1.2 — Add parametrised unit tests covering: message with/without `[skip ci]` (case-insensitive), author with/without `[bot]` suffix, both combined.
- [ ] 1.3 — Verify: `pytest tests/test_ci_guard.py -q` passes.

## Phase 2 · README Patcher

- [ ] 2.1 — Implement `patch_readme(readme_path, new_content) -> PatchResult` in `readme_patcher.py` with both markers present, single marker (raises), and no marker (append) branches.
- [ ] 2.2 — Unit tests: replacement between markers; append when absent; `ValueError` when only one marker present; no-op when new content equals old.
- [ ] 2.3 — Property test: Hypothesis-generated arbitrary prefix/suffix prose is preserved byte-for-byte after patching.
- [ ] 2.4 — Verify: `pytest tests/test_readme_patcher.py tests/property/test_readme_invariant.py -q` passes.

## Phase 3 · Diagram Builder

- [ ] 3.1 — Implement `validate_mermaid(diagram: str) -> None` with `MermaidSafetyError` exception class.
- [ ] 3.2 — Implement `build_diagram(modules, changed_files) -> str` with node id generation, edge inference from imports, 20-node cap using `subgraph` clustering, changed-node CSS class, and mandatory quote-wrapping of labels containing spaces/punctuation.
- [ ] 3.3 — Unit tests: quote-wrapping, subgraph grouping above 20 nodes, balanced brackets, `MermaidSafetyError` on malformed input.
- [ ] 3.4 — Property test: for arbitrary printable-character labels, output always passes `validate_mermaid`.
- [ ] 3.5 — Verify: `pytest tests/test_diagram.py tests/property/test_mermaid_labels.py -q` passes.

## Phase 4 · Analyser

- [ ] 4.1 — Implement directory walker skipping `.git`, `node_modules`, `__pycache__`, `venv`, `.venv`, `dist`, `build`.
- [ ] 4.2 — Implement manifest detection: `pyproject.toml` (via `tomllib`), `package.json`, `Cargo.toml`.
- [ ] 4.3 — Implement entry-point detection: `main.py`, `app.py`, `index.js/ts`, `main.go`, `main.rs`, and `if __name__ == "__main__"` guard detection.
- [ ] 4.4 — Implement `git_diff_for_merge(repo_path) -> list[str]` running `git log --merges -1` then `git diff <sha>^1 <sha> --name-only`, with graceful fallback when no merges exist.
- [ ] 4.5 — Implement `scan_repo(repo_path) -> RepoAnalysis` tying together walker, manifests, entry points, diff, diagram, and summary generation.
- [ ] 4.6 — Unit tests with mocked `subprocess.run` calls; integration test running `scan_repo` on the GitGazer repo itself.
- [ ] 4.7 — Verify: `pytest tests/test_analyser.py -q` passes.

## Phase 5 · CLI

- [ ] 5.1 — Implement Typer app with `scan` command: positional `repo_path`, `--yes/-y` flag, diff printed before write, confirmation prompt, exit codes 0/1/2.
- [ ] 5.2 — Implement `serve` command: `--port` (default 8000) and `--reload` flags, starts Uvicorn with factory import string.
- [ ] 5.3 — Test `gitgazer scan` against a temp repo fixture using Typer's `CliRunner`.
- [ ] 5.4 — Verify: `gitgazer --help` and `gitgazer scan --help` print usage; scan exits 0 on the fixture repo.

## Phase 6 · FastAPI Server

- [ ] 6.1 — Implement `create_app() -> FastAPI` factory in `server/app.py`.
- [ ] 6.2 — Implement `GET /` rendering `templates/index.html` via Jinja2.
- [ ] 6.3 — Implement `POST /analyse` with URL validation, temp-dir clone, scan, cleanup, and JSON response `{diagram, summary, diff}`.
- [ ] 6.4 — Add error handling: 422 (invalid URL), 400 (clone failure), 504 (timeout > 60 s).
- [ ] 6.5 — Build `index.html`: form field for repo URL, Mermaid render panel (CDN script), diff panel with green/red line styling.
- [ ] 6.6 — Async tests via `httpx.AsyncClient` + `ASGITransport`, mocking the clone step.
- [ ] 6.7 — Verify: `pytest tests/test_server.py -q` passes; manual smoke test with a known public repo URL.

## Phase 7 · GitHub Actions Workflow

- [ ] 7.1 — Create `.github/workflows/gitgazer.yml` triggered on `push` to `main` only, with `if: github.actor` not ending in `[bot]` condition.
- [ ] 7.2 — Add job step: checkout with `fetch-depth: 0`.
- [ ] 7.3 — Add job step: `pip install -e .` then `gitgazer scan . --yes`.
- [ ] 7.4 — Add conditional commit/push step: only if `git diff --quiet README.md` fails, using `git config` for author identity and commit message `chore: update README diagram [skip ci]`.
- [ ] 7.5 — Verify: workflow YAML parses (`python -c "import yaml; yaml.safe_load(open('.github/workflows/gitgazer.yml'))"`).

## Phase 8 · Polish & Release

- [ ] 8.1 — Add `README.md` with usage examples, both CLI and web UI.
- [ ] 8.2 — Add `GITGAZER:START` / `GITGAZER:END` markers to project's own README.
- [ ] 8.3 — Run `black` + `ruff check` — zero warnings.
- [ ] 8.4 — Run `pytest --cov=gitgazer --cov-fail-under=80 -q` — must pass.
- [ ] 8.5 — Tag `v0.1.0` and push.
