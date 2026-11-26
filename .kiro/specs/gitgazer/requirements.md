# GitGazer — Requirements

## Overview

GitGazer is a developer tool that analyses a Git repository's structure and history, generates an architectural summary and a Mermaid.js flowchart, and safely patches the repository's `README.md`. It ships as both a CLI command and a lightweight FastAPI web preview, and can run automatically on PR merge via a GitHub Actions workflow.

---

## Functional Requirements

### FR-1 · CLI — `gitgazer scan <repo_path>`

| ID | Requirement |
|----|-------------|
| FR-1.1 | Accept a local filesystem path to a Git repository as the sole positional argument. |
| FR-1.2 | Traverse the directory tree and identify: top-level source directories, Python/JS/TS/Go/Rust entry-point files, and `pyproject.toml` / `package.json` / `Cargo.toml` manifests. |
| FR-1.3 | Run `git diff` for the most recent merge commit on the current branch and extract changed files and their owning modules. |
| FR-1.4 | Produce a plain-text architectural summary (≤ 300 words) describing the detected components, their relationships, and what changed in the latest merge. |
| FR-1.5 | Produce a `flowchart LR` Mermaid diagram representing the detected architecture, capped at 20 nodes via `subgraph` grouping per the Mermaid safety rules. |
| FR-1.6 | Patch the repository's `README.md` by replacing only the content between `<!-- GITGAZER:START -->` and `<!-- GITGAZER:END -->` markers; append the markers if absent. |
| FR-1.7 | Print a human-readable diff of the README change to stdout before writing, and prompt the user to confirm unless `--yes` / `-y` is passed. |
| FR-1.8 | Exit with code `0` on success, `1` on validation error, `2` on I/O error. |

### FR-2 · CLI — `gitgazer serve`

| ID | Requirement |
|----|-------------|
| FR-2.1 | Start a FastAPI server on `localhost:8000` (port overridable via `--port`). |
| FR-2.2 | Serve a single-page HTML UI with a text field for a public GitHub repository URL and a "Analyse" button. |
| FR-2.3 | On submission, clone the target repo to a temporary directory, run the same analysis as `scan`, and return results without writing to disk. |
| FR-2.4 | Render the Mermaid diagram in-browser via the Mermaid.js CDN script. |
| FR-2.5 | Display the generated README section diff (unified diff format, syntax-highlighted) alongside the diagram. |
| FR-2.6 | Support a `--reload` flag for development hot-reload (passes `reload=True` to Uvicorn). |
| FR-2.7 | Reject non-GitHub URLs and private repositories (HTTP 4xx) with a user-friendly error message. |

### FR-3 · GitHub Actions Workflow

| ID | Requirement |
|----|-------------|
| FR-3.1 | Trigger only on `push` to `main` where the merge commit message does **not** contain `[skip ci]` and the actor is not a `[bot]` account. |
| FR-3.2 | Check out the repository with full history (`fetch-depth: 0`). |
| FR-3.3 | Install GitGazer from the repository itself (`pip install -e .`). |
| FR-3.4 | Run `gitgazer scan . --yes` to patch `README.md` non-interactively. |
| FR-3.5 | Commit and push the updated `README.md` with message `chore: update README diagram [skip ci]`. |
| FR-3.6 | Skip the commit/push step entirely if `README.md` is unchanged after the scan. |

---

## Non-Functional Requirements

| ID | Requirement |
|----|-------------|
| NFR-1 | The `scan` command must complete in under 30 seconds for repositories with up to 10 000 files. |
| NFR-2 | The FastAPI server must respond to the `/analyse` endpoint within 60 seconds for public repos of up to 50 MB (cloned size). |
| NFR-3 | No secrets (tokens, keys) may be hardcoded; all credentials are loaded from environment variables via `python-dotenv`. |
| NFR-4 | The package must be installable in a clean Python 3.11 virtual environment with a single `pip install -e .` command. |
| NFR-5 | Test suite must achieve ≥ 80% line coverage, measured by `pytest --cov`. |
| NFR-6 | All public functions and classes must carry docstrings and full type annotations. |

---

## Constraints & Boundaries

- Python 3.11+ only; no compatibility shims for earlier versions.
- CLI built exclusively with Typer; no direct use of `argparse` or `click`.
- HTTP calls use `httpx`; the `requests` library must not be added as a dependency.
- Mermaid.js loaded from CDN; never bundled locally.
- The tool only reads and patches `README.md`; it must not modify any other file in the target repository.
- The GitHub Actions workflow must never create an infinite loop (see loop-prevention rules in `gitgazer-rules.md`).

---

## Acceptance Criteria Summary

1. `gitgazer scan <path>` on any real Git repo produces a valid Mermaid diagram and a patched README without corrupting human prose outside the markers.
2. `gitgazer serve` renders an interactive page where pasting a public GitHub URL produces a visible Mermaid flowchart and README diff within 60 s.
3. The GitHub Actions workflow triggers on merge to main, updates README, and does not re-trigger itself.
4. All Hypothesis property-based tests pass, including the README-preservation invariant and Mermaid label-quoting invariant.
5. `pytest -q` exits `0` with ≥ 80% coverage.
