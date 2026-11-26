# GitGazer — Design

## Architecture Overview

GitGazer is a single Python package (`gitgazer`) with three logical layers:

```
gitgazer/
├── cli.py            # Typer app — entry points for `scan` and `serve`
├── analyser.py       # Core: repo traversal, git diff, summary generation
├── diagram.py        # Mermaid diagram builder + validator
├── readme_patcher.py # README read/patch/write with marker enforcement
├── ci_guard.py       # should_skip() — loop-prevention logic
├── server/
│   ├── app.py        # FastAPI application factory
│   ├── routes.py     # /analyse endpoint, static page route
│   └── templates/
│       └── index.html  # Jinja2 template with Mermaid CDN
└── models.py         # Shared Pydantic models / dataclasses
```

```
tests/
├── test_analyser.py
├── test_diagram.py
├── test_readme_patcher.py
├── test_ci_guard.py
├── test_server.py
└── property/
    ├── test_readme_invariant.py   # Hypothesis: preservation invariant
    └── test_mermaid_labels.py     # Hypothesis: label-quoting invariant
```

---

## Module Designs

### `models.py`

```python
@dataclass
class RepoAnalysis:
    root: Path
    entry_points: list[Path]
    modules: list[str]
    changed_files: list[str]   # from git diff on latest merge
    summary: str               # ≤ 300-word prose
    diagram: str               # validated Mermaid source

@dataclass
class PatchResult:
    original: str
    patched: str
    changed: bool
```

### `analyser.py`

**`scan_repo(repo_path: Path) -> RepoAnalysis`**

1. Walk the directory tree with `os.walk`, skipping `.git`, `node_modules`, `__pycache__`, and common vendor directories.
2. Detect manifests: `pyproject.toml` (parse with `tomllib`), `package.json`, `Cargo.toml`.
3. Find entry points: files named `main.py`, `app.py`, `index.js/ts`, `main.go`, `main.rs`, or any file with a `if __name__ == "__main__"` guard.
4. Run `git log --merges -1 --format=%H` to get the latest merge commit SHA.
5. Run `git diff <sha>^1 <sha> --name-only` to get changed files; fall back gracefully if no merge commit exists.
6. Call the LLM/summarisation layer (initially a deterministic rule-based summariser; swappable) to produce `summary`.
7. Call `build_diagram(modules, changed_files)` → validated Mermaid string.
8. Return a `RepoAnalysis` instance.

**Subprocess calls** use `subprocess.run(..., check=True, capture_output=True, text=True)`. Git is treated as an external dependency; a missing or non-Git directory raises `ValueError` with a clear message.

### `diagram.py`

**`build_diagram(modules: list[str], changed_files: list[str]) -> str`**

1. Map each module to a Mermaid node id (slugified, ASCII-safe).
2. Infer edges from import relationships detected during traversal (static regex scan of `import` / `from … import` statements).
3. If `len(nodes) > 20`, cluster by top-level directory into `subgraph` blocks until top-level count ≤ 20.
4. Quote every label that contains a space, punctuation, or special character.
5. Mark changed nodes with a CSS class (`:::changed`) to highlight them in the rendered diagram.
6. Call `validate_mermaid(diagram)` before returning; raises `MermaidSafetyError` on failure.

**`validate_mermaid(diagram: str) -> None`**

- Checks that every node label containing non-alphanumeric characters is wrapped in `"…"`.
- Checks that all `subgraph` blocks are closed with `end`.
- Checks that brackets `[`, `(`, `{` are balanced.
- Raises `MermaidSafetyError(message: str)` on the first violation found.

### `readme_patcher.py`

**`patch_readme(readme_path: Path, new_content: str) -> PatchResult`**

```
START_MARKER = "<!-- GITGAZER:START -->"
END_MARKER   = "<!-- GITGAZER:END -->"
```

Algorithm:
1. Read `readme_path` into `original`.
2. If both markers present: replace everything between them (exclusive of the marker lines themselves) with `new_content`.
3. If markers absent: append `\n\n{START_MARKER}\n{new_content}\n{END_MARKER}\n` to the file.
4. If only one marker present: raise `ValueError("Mismatched GitGazer markers")` — do not write.
5. Return `PatchResult(original=original, patched=patched, changed=(original != patched))`.

**Writing** is done by the caller (`cli.py`), not by this function, to keep it pure and easily testable.

### `ci_guard.py`

**`should_skip(commit_message: str, author_login: str) -> bool`**

```python
def should_skip(commit_message: str, author_login: str) -> bool:
    if "[skip ci]" in commit_message.lower():
        return True
    if author_login.endswith("[bot]"):
        return True
    return False
```

Covered by parametrised unit tests for all four combinations of skip-ci tag presence and bot author.

### `server/app.py` and `server/routes.py`

- FastAPI app created via factory function `create_app() -> FastAPI`.
- `GET /` — serves `index.html` Jinja2 template.
- `POST /analyse` — accepts `{"url": "https://github.com/owner/repo"}`:
  1. Validate URL with `re` — must match `https://github.com/<owner>/<repo>` pattern.
  2. Clone to `tempfile.mkdtemp()` via `git clone --depth 1 <url> <tmpdir>`.
  3. Call `scan_repo(Path(tmpdir))`.
  4. Clean up tmpdir with `shutil.rmtree`.
  5. Return `{"diagram": str, "summary": str, "diff": str}`.
- Error responses: `422` for invalid URL, `400` for clone failure, `504` if clone exceeds 60 s timeout.

### `server/templates/index.html`

- Single-page layout: left panel = textarea + button + diff view; right panel = Mermaid render area.
- Mermaid loaded from CDN: `<script src="https://cdn.jsdelivr.net/npm/mermaid/dist/mermaid.min.js"></script>`.
- Diagram injected into a `<pre class="mermaid">` block; `mermaid.initialize({ startOnLoad: true })` called after content insert.
- Diff rendered in a `<pre>` with monospace font; added lines styled green, removed lines red via inline CSS.
- No external CSS framework; plain CSS only.

### `cli.py`

```python
app = typer.Typer(name="gitgazer", help="Analyse a Git repository and update its README.")

@app.command()
def scan(repo_path: Path, yes: bool = typer.Option(False, "--yes", "-y")): ...

@app.command()
def serve(port: int = typer.Option(8000), reload: bool = typer.Option(False)): ...
```

The `serve` command starts Uvicorn programmatically:
```python
import uvicorn
uvicorn.run("gitgazer.server.app:create_app", factory=True, host="127.0.0.1", port=port, reload=reload)
```

---

## Data Flow

### `scan` command

```
CLI input (repo_path)
  → analyser.scan_repo()
      → directory walk + manifest parse
      → git diff extraction
      → diagram.build_diagram()
          → validate_mermaid()
      → plain-text summary generation
  → readme_patcher.patch_readme()
  → print diff to stdout
  → [confirm prompt unless --yes]
  → write patched README to disk
  → exit 0
```

### `serve` / `/analyse` endpoint

```
HTTP POST /analyse {url}
  → validate URL
  → git clone → tmpdir
  → analyser.scan_repo(tmpdir)
      → (same pipeline as scan)
  → shutil.rmtree(tmpdir)
  → return JSON {diagram, summary, diff}
  → browser renders Mermaid + diff
```

---

## Dependency List

| Package | Purpose | Pin strategy |
|---------|---------|--------------|
| `typer[all]` | CLI framework | `>=0.12,<1` |
| `fastapi` | Web framework | `>=0.111,<1` |
| `uvicorn[standard]` | ASGI server | `>=0.29,<1` |
| `jinja2` | HTML templates | `>=3.1,<4` |
| `httpx` | HTTP client | `>=0.27,<1` |
| `pydantic` | Request/response models | `>=2,<3` |
| `python-dotenv` | Env var loading | `>=1,<2` |
| `pytest` | Test runner | `>=8,<9` |
| `hypothesis` | Property-based tests | `>=6,<7` |
| `pytest-cov` | Coverage | `>=5,<6` |
| `black` | Formatter | `>=24,<25` |
| `ruff` | Linter | `>=0.4,<1` |

All are specified in `pyproject.toml` under `[project.dependencies]` and `[project.optional-dependencies]` (`dev` extra for test/lint tools).

---

## Error Handling Strategy

| Scenario | Behaviour |
|----------|-----------|
| Path is not a Git repo | `ValueError` → CLI prints message, exits `2` |
| No merge commit found | Warning logged; `changed_files = []`; scan continues |
| Mermaid validation failure | `MermaidSafetyError` → CLI exits `1`; server returns `500` with detail |
| Mismatched README markers | `ValueError` → CLI exits `1`; user told to fix markers manually |
| Clone fails (bad URL, private repo) | `subprocess.CalledProcessError` → server returns `400` |
| Clone timeout (> 60 s) | `asyncio.TimeoutError` → server returns `504` |

---

## Testing Strategy

- **Unit tests**: every public function in `analyser`, `diagram`, `readme_patcher`, `ci_guard` tested in isolation with mocked subprocess calls.
- **Integration test**: `scan_repo` run against the GitGazer repo itself (self-analysis) in CI.
- **Property-based tests** (Hypothesis):
  - `test_readme_invariant.py`: generate arbitrary prose prefix + suffix; assert `patch_readme` leaves them byte-for-byte identical.
  - `test_mermaid_labels.py`: generate node labels with arbitrary printable characters; assert `build_diagram` always quotes them when needed and `validate_mermaid` never raises on the output.
- **Server tests**: use `httpx.AsyncClient` with `transport=ASGITransport(app=create_app())` — no live server needed.
- Coverage gate: `pytest --cov=gitgazer --cov-fail-under=80`.
