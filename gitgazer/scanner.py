"""Repository scanner for GitGazer.

Walks a local Git repository, reads Python AST/docstrings, top-level
classes/functions, existing README/docs, and config files to build a
content-aware :class:`~gitgazer.models.RepoAnalysis`.

The scanner deliberately reads the actual source text of each file —
function/class docstrings, meaningful string literals, route paths, SDK
calls, and inline descriptions — so summaries reflect what the code really
does rather than its file-name taxonomy.
"""

from __future__ import annotations

import ast
import logging
import os
import re
import subprocess
import tomllib
from pathlib import Path

from gitgazer.mermaid import build_diagram
from gitgazer.models import FileInfo, ModuleInfo, RepoAnalysis

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

SKIP_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        "__pycache__",
        ".venv",
        "venv",
        "env",
        ".env",
        "dist",
        "build",
        ".tox",
        ".mypy_cache",
        ".ruff_cache",
        ".pytest_cache",
        "site-packages",
        "eggs",
        ".eggs",
    }
)

MANIFEST_NAMES: frozenset[str] = frozenset(
    {"pyproject.toml", "setup.py", "setup.cfg", "package.json", "Cargo.toml", "go.mod"}
)

ENTRY_POINT_NAMES: frozenset[str] = frozenset(
    {
        "main.py",
        "app.py",
        "__main__.py",
        "manage.py",
        "wsgi.py",
        "asgi.py",
        "index.js",
        "index.ts",
        "main.js",
        "main.ts",
        "main.go",
        "main.rs",
        "cmd/main.go",
    }
)

_EXT_LANG: dict[str, str] = {
    ".py": "Python",
    ".js": "JavaScript",
    ".ts": "TypeScript",
    ".go": "Go",
    ".rs": "Rust",
    ".java": "Java",
    ".kt": "Kotlin",
    ".rb": "Ruby",
    ".php": "PHP",
    ".cs": "C#",
    ".cpp": "C++",
    ".c": "C",
    ".swift": "Swift",
    ".sh": "Shell",
    ".yaml": "YAML",
    ".yml": "YAML",
    ".json": "JSON",
    ".toml": "TOML",
    ".md": "Markdown",
    ".html": "HTML",
    ".css": "CSS",
}

_MAIN_GUARD_RE = re.compile(r'if\s+__name__\s*==\s*["\']__main__["\']')
_IMPORT_RE = re.compile(r"^(?:from\s+([\w.]+)\s+import|import\s+([\w.,\s]+))", re.MULTILINE)

# External packages that signal a particular integration type.
_DATA_SIGNAL_PACKAGES: frozenset[str] = frozenset(
    {
        "sqlalchemy",
        "psycopg2",
        "pymongo",
        "redis",
        "celery",
        "boto3",
        "botocore",
        "google",
        "pandas",
        "numpy",
        "kafka",
        "pika",
        "firebase",
        "supabase",
    }
)

_AI_SIGNAL_PACKAGES: frozenset[str] = frozenset(
    {
        "openai",
        "anthropic",
        "transformers",
        "torch",
        "tensorflow",
        "sklearn",
        "langchain",
        "llama_index",
        "llama_cpp",
        "sentence_transformers",
        "tiktoken",
        "cohere",
        "mistralai",
        "groq",
        "litellm",
        "diffusers",
    }
)

_INTEGRATION_SIGNAL_PACKAGES: frozenset[str] = frozenset(
    {
        "httpx",
        "requests",
        "aiohttp",
        "stripe",
        "twilio",
        "sendgrid",
        "boto3",
        "botocore",
        "google",
        "firebase",
        "supabase",
        "slack_sdk",
        "discord",
        "telegram",
        "paypalrestsdk",
        "braintree",
        "plaid",
        "shopify",
        "hubspot",
        "salesforce",
        "zendesk",
    }
)

_ENTRY_SIGNAL_PACKAGES: frozenset[str] = frozenset(
    {"fastapi", "flask", "django", "starlette", "typer", "click", "uvicorn", "gunicorn"}
)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def scan_repo(repo_path: Path) -> RepoAnalysis:
    """Scan a local Git repository and return a complete analysis.

    Steps:
    1. Validate the path is a Git repository.
    2. Walk the directory tree (skipping vendor/cache dirs).
    3. Extract AST-level module details (docstrings, classes, functions, imports).
    4. Classify modules into semantic groups.
    5. Build real directed dependency edges from import analysis.
    6. Retrieve changed files from the most recent merge commit.
    7. Build a validated Mermaid diagram with subgraph grouping.
    8. Build a content-aware summary.

    Args:
        repo_path: Absolute or relative path to the repository root.

    Returns:
        A populated :class:`~gitgazer.models.RepoAnalysis`.

    Raises:
        ValueError: If *repo_path* does not exist or is not a Git repository.
    """
    repo_path = repo_path.resolve()

    if not repo_path.exists():
        raise ValueError(f"Path does not exist: {repo_path}")
    if not repo_path.is_dir():
        raise ValueError(f"Path is not a directory: {repo_path}")
    if not (repo_path / ".git").exists():
        raise ValueError(f"Not a Git repository (no .git directory): {repo_path}")

    logger.info("Scanning repository at %s", repo_path)

    all_files, entry_points, manifests, language_stats = _walk_repo(repo_path)
    modules = _detect_modules(repo_path, all_files)
    modules_info = _extract_module_info(repo_path, all_files, modules, entry_points)
    module_groups = {mi.name: mi.group for mi in modules_info}
    edges = _infer_edges_from_modules(modules_info)
    if not edges:
        edges = _heuristic_edges(modules_info)
    changed_files = _git_diff_for_merge(repo_path)
    purpose = _derive_purpose(repo_path, manifests, modules_info, language_stats, all_files)
    external_integrations = _collect_external_integrations(modules_info)
    run_instructions = _derive_run_instructions(repo_path, manifests, entry_points)
    key_files = _extract_key_files(repo_path, all_files, modules_info)
    project_name = _infer_project_name(repo_path, manifests)

    diagram = build_diagram(
        modules,
        changed_files,
        edges,
        module_groups=module_groups,
    )
    summary = _build_summary(
        repo_path=repo_path,
        modules=modules,
        modules_info=modules_info,
        entry_points=entry_points,
        manifests=manifests,
        language_stats=language_stats,
        changed_files=changed_files,
        purpose=purpose,
        external_integrations=external_integrations,
    )

    return RepoAnalysis(
        root=repo_path,
        entry_points=entry_points,
        modules=modules,
        changed_files=changed_files,
        summary=summary,
        diagram=diagram,
        language_stats=language_stats,
        manifests=manifests,
        modules_info=modules_info,
        purpose_summary=purpose,
        run_instructions=run_instructions,
        external_integrations=external_integrations,
        module_groups=module_groups,
        key_files=key_files,
        project_name=project_name,
    )


def git_diff_for_merge(repo_path: Path) -> list[str]:
    """Public wrapper around :func:`_git_diff_for_merge` for external callers.

    Args:
        repo_path: Path to the repository root.

    Returns:
        List of file paths changed in the most recent merge commit, or an
        empty list if no merge commit is found.
    """
    return _git_diff_for_merge(repo_path)


# ---------------------------------------------------------------------------
# Directory walking
# ---------------------------------------------------------------------------


def _walk_repo(
    repo_path: Path,
) -> tuple[list[Path], list[Path], list[str], dict[str, int]]:
    """Walk the repository and collect file metadata.

    Args:
        repo_path: Repository root.

    Returns:
        A 4-tuple: all source files, entry-point files, manifest names, language counts.
    """
    all_files: list[Path] = []
    entry_points: list[Path] = []
    manifests: list[str] = []
    language_stats: dict[str, int] = {}

    for dirpath, dirnames, filenames in os.walk(repo_path, topdown=True):
        dirnames[:] = [
            d
            for d in dirnames
            if d not in SKIP_DIRS and not d.startswith(".") and not d.endswith(".egg-info")
        ]

        for filename in filenames:
            filepath = Path(dirpath) / filename
            rel = filepath.relative_to(repo_path)
            all_files.append(rel)

            ext = filepath.suffix.lower()
            if lang := _EXT_LANG.get(ext):
                language_stats[lang] = language_stats.get(lang, 0) + 1

            if filename in MANIFEST_NAMES:
                manifests.append(filename)

            if filename in ENTRY_POINT_NAMES:
                entry_points.append(rel)
                continue

            if ext == ".py" and rel not in entry_points:
                # Skip test files — they contain __main__ as literal strings.
                if any(p.startswith("test") for p in rel.parts):
                    continue
                try:
                    content = filepath.read_text(encoding="utf-8", errors="ignore")
                    if _MAIN_GUARD_RE.search(content):
                        entry_points.append(rel)
                except OSError:
                    pass

    return all_files, entry_points, manifests, language_stats


# ---------------------------------------------------------------------------
# Module detection
# ---------------------------------------------------------------------------


def _detect_modules(repo_path: Path, all_files: list[Path]) -> list[str]:
    """Identify top-level logical modules from the file tree.

    Args:
        repo_path: Repository root.
        all_files: Relative paths of all files found during the walk.

    Returns:
        Deduplicated list of module names.
    """
    modules: list[str] = []
    seen: set[str] = set()

    for f in all_files:
        parts = f.parts
        if len(parts) >= 2 and f.name == "__init__.py":
            pkg = parts[0]
            if pkg not in seen:
                seen.add(pkg)
                modules.append(pkg)

    for f in all_files:
        if f.suffix == ".py" and len(f.parts) == 1 and f.name != "__init__.py":
            name = f.stem
            if name not in seen:
                seen.add(name)
                modules.append(name)

    top_level_dirs: dict[str, int] = {}
    for f in all_files:
        if len(f.parts) >= 2:
            top_dir = f.parts[0]
            if top_dir not in seen:
                top_level_dirs[top_dir] = top_level_dirs.get(top_dir, 0) + 1

    for dir_name in sorted(top_level_dirs, key=lambda k: top_level_dirs[k], reverse=True):
        if dir_name not in seen:
            seen.add(dir_name)
            modules.append(dir_name)

    return modules


# ---------------------------------------------------------------------------
# AST-based module info extraction
# ---------------------------------------------------------------------------


def _extract_module_info(
    repo_path: Path,
    all_files: list[Path],
    modules: list[str],
    entry_points: list[Path],
) -> list[ModuleInfo]:
    """Extract content-level detail for each module via Python AST.

    For each top-level module, finds its ``__init__.py`` (or the module file
    itself), parses the AST, and collects docstring, top-level classes,
    functions, imports, and classifies the module into a semantic group.

    Args:
        repo_path: Repository root.
        all_files: All relative file paths from the walk.
        modules: Top-level module names.
        entry_points: Entry-point file paths.

    Returns:
        A :class:`~gitgazer.models.ModuleInfo` for each module.
    """
    entry_set = {str(ep) for ep in entry_points}
    result: list[ModuleInfo] = []

    for module in modules:
        # Find representative file: prefer __init__.py, then any .py file.
        candidates = [
            f
            for f in all_files
            if f.suffix == ".py" and (f.parts[0] == module or str(f) == f"{module}.py")
        ]
        # Prioritise __init__.py, then entry-point files, then first .py.
        candidates.sort(
            key=lambda f: (
                f.name != "__init__.py",
                str(f) not in entry_set,
                str(f),
            )
        )

        if not candidates:
            # Non-Python module (dir with no .py) — minimal info.
            result.append(
                ModuleInfo(
                    name=module,
                    path=module,
                    group=_classify_group_by_name(module, set(), set()),
                )
            )
            continue

        # Merge AST info from all Python files in this module (up to 10).
        all_classes: list[str] = []
        all_functions: list[str] = []
        all_imports: list[str] = []
        all_internal: list[str] = []
        docstring = ""
        is_entry = False

        for rel in candidates[:10]:
            try:
                src = (repo_path / rel).read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue

            if str(rel) in entry_set:
                is_entry = True

            ast_info = _parse_python_file(src, set(modules))
            if not docstring and ast_info["docstring"]:
                docstring = ast_info["docstring"]
            all_classes.extend(ast_info["classes"])
            all_functions.extend(ast_info["functions"])
            all_imports.extend(ast_info["imports"])
            all_internal.extend(ast_info["internal_imports"])

        # Deduplicate, preserve order.
        seen_c: set[str] = set()
        classes = [c for c in all_classes if not (c in seen_c or seen_c.add(c))]  # type: ignore[func-returns-value]
        seen_f: set[str] = set()
        functions = [f for f in all_functions if not (f in seen_f or seen_f.add(f))]  # type: ignore[func-returns-value]
        seen_i: set[str] = set()
        imports = [i for i in all_imports if not (i in seen_i or seen_i.add(i))]
        seen_n: set[str] = set()
        internal = [i for i in all_internal if not (i in seen_n or seen_n.add(i))]

        group = _classify_group_by_name(
            module,
            set(imports),
            {str(ep.name) for ep in entry_points} | {str(candidates[0].name)},
        )
        if is_entry:
            group = "entry"

        result.append(
            ModuleInfo(
                name=module,
                path=str(candidates[0]),
                docstring=docstring,
                classes=classes[:8],
                functions=functions[:12],
                imports=imports[:15],
                internal_imports=internal,
                is_entry_point=is_entry,
                group=group,
            )
        )

    return result


def _parse_python_file(source: str, known_modules: set[str]) -> dict:
    """Parse a Python source string and return extracted structural info.

    Args:
        source: Python source text.
        known_modules: Set of known top-level module names (for internal import detection).

    Returns:
        Dict with keys: docstring, classes, functions, imports, internal_imports.
    """
    result: dict = {
        "docstring": "",
        "classes": [],
        "functions": [],
        "imports": [],
        "internal_imports": [],
    }

    try:
        tree = ast.parse(source)
    except SyntaxError:
        # Fall back to regex-based extraction on parse failure.
        return _regex_fallback_parse(source, known_modules)

    # Module docstring.
    if (
        tree.body
        and isinstance(tree.body[0], ast.Expr)
        and isinstance(tree.body[0].value, ast.Constant)
        and isinstance(tree.body[0].value.value, str)
    ):
        raw_doc = tree.body[0].value.value.strip()
        # Take only the first meaningful sentence / line.
        first_line = raw_doc.splitlines()[0].strip().rstrip(".")
        if len(first_line) > 10:
            result["docstring"] = first_line[:120]

    external: list[str] = []
    internal: list[str] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            result["classes"].append(node.name)
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    if root in known_modules:
                        internal.append(root)
                    else:
                        external.append(root)
            elif isinstance(node, ast.ImportFrom) and node.module:
                root = node.module.split(".")[0]
                if root in known_modules:
                    internal.append(root)
                else:
                    external.append(root)

    # Top-level function names only.
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            result["functions"].append(node.name)

    result["imports"] = list(dict.fromkeys(external))
    result["internal_imports"] = list(dict.fromkeys(internal))
    return result


def _regex_fallback_parse(source: str, known_modules: set[str]) -> dict:
    """Lightweight regex-based parser used when AST parsing fails.

    Args:
        source: Python source text.
        known_modules: Set of known top-level module names.

    Returns:
        Dict with same keys as :func:`_parse_python_file`.
    """
    result: dict = {
        "docstring": "",
        "classes": [],
        "functions": [],
        "imports": [],
        "internal_imports": [],
    }
    # Docstring: first triple-quoted string.
    doc_match = re.search(r'"""(.*?)"""', source, re.DOTALL)
    if doc_match:
        first_line = doc_match.group(1).strip().splitlines()[0].strip().rstrip(".")
        if len(first_line) > 10:
            result["docstring"] = first_line[:120]

    result["classes"] = re.findall(r"^class\s+(\w+)", source, re.MULTILINE)
    result["functions"] = re.findall(r"^(?:async\s+)?def\s+(\w+)", source, re.MULTILINE)

    external, internal = [], []
    for m in _IMPORT_RE.finditer(source):
        root = (m.group(1) or m.group(2) or "").split(".")[0].strip()
        if root in known_modules:
            internal.append(root)
        else:
            external.append(root)

    result["imports"] = list(dict.fromkeys(external))
    result["internal_imports"] = list(dict.fromkeys(internal))
    return result


def _name_has_kw(name_lower: str, keyword: str) -> bool:
    """Return True if *keyword* appears as a word or word-segment in *name_lower*.

    Treats hyphens, underscores, and dots as word separators so that
    ``"cli"`` does *not* match inside ``"client"`` or ``"llm_client"``.

    Args:
        name_lower: Module name already converted to lowercase.
        keyword: The keyword to search for.

    Returns:
        True when keyword is a whole token within name_lower.
    """
    import re as _re

    return bool(_re.search(r"(?<![a-z])" + _re.escape(keyword) + r"(?![a-z])", name_lower))


def _classify_group_by_name(
    module_name: str,
    imports: set[str],
    filenames: set[str],
) -> str:
    """Classify a module into one of five semantic architecture layers.

    Layers (checked in priority order):
    * ``entry``       — CLI/server/app entry points.
    * ``ai``          — LLM/inference/embedding/RAG/prompt modules.
    * ``integration`` — external API clients, webhooks, payment/comms SDKs.
    * ``data``        — data access, schemas, DB/cache/queue modules.
    * ``core``        — domain logic, orchestration, workflow engines.
    * ``other``       — anything else (tests, tooling, etc.).

    Args:
        module_name: Top-level module name.
        imports: External packages imported by the module.
        filenames: Representative file names inside the module.

    Returns:
        Layer string: ``'entry'``, ``'core'``, ``'ai'``, ``'integration'``,
        ``'data'``, or ``'other'``.
    """
    name_lower = module_name.lower()
    _kw = _name_has_kw  # shorthand

    # Test/tooling → other (checked first so a 'tests' dir with __main__ is
    # never promoted to entry).
    if (
        _kw(name_lower, "test")
        or _kw(name_lower, "tests")
        or _kw(name_lower, "spec")
        or _kw(name_lower, "fixture")
        or _kw(name_lower, "conftest")
    ):
        return "other"

    # ── Entry ──────────────────────────────────────────────────────────────
    _ENTRY_KW = ("cli", "app", "server", "web", "api", "main", "wsgi", "asgi", "cmd", "routes")
    if any(_kw(name_lower, kw) for kw in _ENTRY_KW):
        return "entry"
    if any(fn in filenames for fn in ("app.py", "main.py", "__main__.py", "wsgi.py", "asgi.py")):
        return "entry"
    if imports & _ENTRY_SIGNAL_PACKAGES:
        return "entry"

    # ── AI / LLM ──────────────────────────────────────────────────────────
    _AI_KW = (
        "llm",
        "ai",
        "ml",
        "inference",
        "embedding",
        "embeddings",
        "prompt",
        "prompts",
        "rag",
        "chain",
        "chains",
        "generation",
        "completion",
        "completions",
    )
    # NOTE: "agent" and "model" are intentionally tested with whole-word matching
    # to avoid false positives ("management", "pagemodel").
    if any(_kw(name_lower, kw) for kw in _AI_KW):
        return "ai"
    if _kw(name_lower, "agent") or _kw(name_lower, "agents"):
        return "ai"
    if imports & _AI_SIGNAL_PACKAGES:
        return "ai"

    # ── Integrations & Clients ────────────────────────────────────────────
    _INTEGRATION_KW = (
        "client",
        "clients",
        "connector",
        "webhook",
        "webhooks",
        "payment",
        "payments",
        "stripe",
        "paypal",
        "twilio",
        "sendgrid",
        "slack",
        "discord",
        "external",
        "integration",
        "integrations",
        "sdk",
        "gateway",
    )
    if any(_kw(name_lower, kw) for kw in _INTEGRATION_KW):
        return "integration"
    if imports & _INTEGRATION_SIGNAL_PACKAGES:
        return "integration"

    # ── Data & Storage ────────────────────────────────────────────────────
    _DATA_KW = (
        "db",
        "database",
        "schema",
        "schemas",
        "repo",
        "repository",
        "storage",
        "cache",
        "queue",
        "worker",
        "task",
        "migration",
        "migrations",
        "data",
        "store",
        "redis",
        "mongo",
        "sql",
        "orm",
        "models",
        "entities",
        "dao",
        "crud",
    )
    if any(_kw(name_lower, kw) for kw in _DATA_KW):
        return "data"
    if imports & _DATA_SIGNAL_PACKAGES:
        return "data"

    # ── Core / Agent Logic ────────────────────────────────────────────────
    return "core"


# ---------------------------------------------------------------------------
# Real dependency edges from module info
# ---------------------------------------------------------------------------


def _infer_edges_from_modules(modules_info: list[ModuleInfo]) -> list[tuple[str, str]]:
    """Build directed dependency edges from pre-extracted module import data.

    Returns ``(importer, importee)`` pairs where both are known modules.

    Args:
        modules_info: Pre-extracted module information list.

    Returns:
        Deduplicated list of ``(src, dst)`` edge tuples.
    """
    module_names = {mi.name for mi in modules_info}
    edges: set[tuple[str, str]] = set()

    for mi in modules_info:
        for dep in mi.internal_imports:
            if dep in module_names and dep != mi.name:
                edges.add((mi.name, dep))

    return list(edges)


def _heuristic_edges(modules_info: list[ModuleInfo]) -> list[tuple[str, str]]:
    """Fallback: generate meaningful flow edges from group membership alone.

    When no real import edges exist (e.g. a very small or non-Python repo),
    this creates plausible entry→core→data edges based on semantic grouping
    so the diagram shows meaningful flow rather than isolated nodes.

    Args:
        modules_info: Pre-extracted module information.

    Returns:
        Synthetic ``(src, dst)`` edge tuples.
    """
    by_group: dict[str, list[str]] = {"entry": [], "core": [], "data": [], "other": []}
    for mi in modules_info:
        by_group.setdefault(mi.group, []).append(mi.name)

    edges: list[tuple[str, str]] = []
    # entry → first core
    for e in by_group["entry"]:
        for c in by_group["core"][:2]:
            edges.append((e, c))
    # core → first data
    for c in by_group["core"][:2]:
        for d in by_group["data"][:2]:
            edges.append((c, d))
    # if no entry, wire first core → second core
    if not by_group["entry"] and len(by_group["core"]) >= 2:
        edges.append((by_group["core"][0], by_group["core"][1]))

    return edges


# ---------------------------------------------------------------------------
# Git helpers
# ---------------------------------------------------------------------------


def _git_diff_for_merge(repo_path: Path) -> list[str]:
    """Return files changed in the most recent merge commit.

    Args:
        repo_path: Repository root.

    Returns:
        List of changed file paths relative to the repository root.
    """
    try:
        result = subprocess.run(
            ["git", "log", "--merges", "-1", "--format=%H"],
            cwd=repo_path,
            capture_output=True,
            text=True,
            check=True,
        )
        sha = result.stdout.strip()
        if not sha:
            logger.debug("No merge commits found in %s.", repo_path)
            return []

        diff_result = subprocess.run(
            ["git", "diff", f"{sha}^1", sha, "--name-only"],
            cwd=repo_path,
            capture_output=True,
            text=True,
            check=True,
        )
        files = [line for line in diff_result.stdout.splitlines() if line.strip()]
        logger.debug("Found %d changed file(s) in merge %s.", len(files), sha[:7])
        return files

    except subprocess.CalledProcessError as exc:
        logger.warning("git diff failed: %s", (exc.stderr or "").strip())
        return []
    except FileNotFoundError:
        logger.warning("git executable not found; skipping diff.")
        return []


# ---------------------------------------------------------------------------
# Content-aware analysis helpers
# ---------------------------------------------------------------------------


def _infer_project_name(
    repo_path: Path,
    manifests: list[str],
) -> str:
    """Infer a human-readable project name from manifests or the repo slug.

    Priority:
    1. ``pyproject.toml`` ``[project] name``.
    2. ``package.json`` ``name``.
    3. Repository directory name, converted to title case (hyphens/underscores
       expanded), **unless** it is a generic slug such as ``repo``, ``src``,
       ``project``, or a bare Git hash pattern — in which case an empty string
       is returned and callers should omit the project-name line.

    Args:
        repo_path: Repository root.
        manifests: Manifest file names present.

    Returns:
        Human-readable project name, or empty string when nothing useful found.
    """
    _GENERIC_SLUGS: frozenset[str] = frozenset(
        {"repo", "repository", "project", "src", "source", "app", "code", "workspace", "dir"}
    )

    # 1. pyproject.toml
    if "pyproject.toml" in manifests:
        try:
            with open(repo_path / "pyproject.toml", "rb") as fh:
                data = tomllib.load(fh)
            name = data.get("project", {}).get("name", "").strip()
            if name:
                return name
        except Exception:  # noqa: BLE001
            pass

    # 2. package.json
    if "package.json" in manifests:
        try:
            import json

            pkg = json.loads((repo_path / "package.json").read_text(encoding="utf-8"))
            name = pkg.get("name", "").strip()
            if name:
                return name
        except Exception:  # noqa: BLE001
            pass

    # 3. Repo directory slug
    slug = repo_path.name.strip()
    if not slug or slug.lower() in _GENERIC_SLUGS:
        return ""
    # Convert kebab/snake to title: "my-cool-app" → "My Cool App"
    readable = re.sub(r"[-_]+", " ", slug).title()
    return readable


def _derive_purpose(
    repo_path: Path,
    manifests: list[str],
    modules_info: list[ModuleInfo],
    language_stats: dict[str, int],
    all_files: list[Path] | None = None,
) -> str:
    """Derive a 'What This Repo Does' paragraph from code and config content.

    Priority order:
    1. ``pyproject.toml`` ``[project] description``.
    2. ``package.json`` ``description``.
    3. First meaningful README paragraph outside any GitGazer markers.
    4. Deep-read synthesis from source file docstrings, string literals,
       route paths, and domain keywords.

    Args:
        repo_path: Repository root.
        manifests: Manifest file names present.
        modules_info: Pre-extracted module info.
        language_stats: Language → file count mapping.
        all_files: All relative file paths from the walk (forwarded to the
            deep-read synthesiser).

    Returns:
        A short plain-text purpose description.
    """
    # 1. pyproject.toml description.
    if "pyproject.toml" in manifests:
        try:
            with open(repo_path / "pyproject.toml", "rb") as fh:
                data = tomllib.load(fh)
            desc = data.get("project", {}).get("description", "")
            if isinstance(desc, str) and len(desc.strip()) > 15:
                return desc.strip()
        except Exception:  # noqa: BLE001
            pass

    # 2. package.json description.
    if "package.json" in manifests:
        try:
            import json

            pkg = json.loads((repo_path / "package.json").read_text(encoding="utf-8"))
            desc = pkg.get("description", "")
            if isinstance(desc, str) and len(desc.strip()) > 15:
                return desc.strip()
        except Exception:  # noqa: BLE001
            pass

    # 3. README first meaningful paragraph.
    readme_purpose = _extract_readme_purpose(repo_path)
    if readme_purpose:
        return readme_purpose

    # 4. Synthesise from deep source-file reading.
    return _synthesise_purpose(repo_path, modules_info, language_stats, all_files)


def _extract_readme_purpose(repo_path: Path) -> str:
    """Return the first content paragraph from an existing README.

    Skips the title line and GitGazer marker blocks; returns the first
    non-empty prose paragraph found (up to 300 characters).

    Args:
        repo_path: Repository root.

    Returns:
        First prose paragraph, or empty string if none found.
    """
    for name in ("README.md", "README.rst", "README.txt", "README"):
        readme = repo_path / name
        if not readme.exists():
            continue
        try:
            text = readme.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue

        inside_markers = False
        paragraph_lines: list[str] = []

        for line in text.splitlines():
            stripped = line.strip()
            if "<!-- GITGAZER:START -->" in stripped:
                inside_markers = True
                continue
            if "<!-- GITGAZER:END -->" in stripped:
                inside_markers = False
                continue
            if inside_markers:
                continue
            # Skip title / badge / empty lines.
            if stripped.startswith("#") or stripped.startswith("![") or not stripped:
                if paragraph_lines:
                    break
                continue
            paragraph_lines.append(stripped)
            if len(" ".join(paragraph_lines)) > 250:
                break

        if paragraph_lines:
            paragraph = " ".join(paragraph_lines)[:300]
            if len(paragraph) > 30:
                return paragraph
    return ""


def _deep_read_file(path: Path, max_lines: int = 300) -> dict:
    """Read a Python source file and extract rich semantic signals.

    Goes beyond the module-level docstring to collect: all function and class
    docstrings (first line), meaningful string literals used as titles or
    descriptions (e.g. ``title="…"``, ``description="…"``, route paths like
    ``"/api/orders"``), and recurring domain-keyword tokens.

    Args:
        path: Absolute path to the Python source file.
        max_lines: Maximum number of lines read to stay within budget.

    Returns:
        Dict with keys:
        ``"module_doc"``   — module-level docstring (str, may be empty).
        ``"symbol_docs"``  — list of (name, docstring-first-line) tuples.
        ``"title_strings"`` — list of meaningful title/description strings found.
        ``"route_paths"``  — list of HTTP route path strings (e.g. ``"/users/{id}"``).
        ``"domain_keywords"`` — set of recurring domain tokens extracted from
                                 string literals and identifiers.
    """
    result: dict = {
        "module_doc": "",
        "symbol_docs": [],
        "title_strings": [],
        "route_paths": [],
        "domain_keywords": set(),
    }

    try:
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()[:max_lines]
        source = "\n".join(lines)
    except OSError:
        return result

    # ── Route paths ───────────────────────────────────────────────────────
    for m in re.finditer(r"""@\w+\.\w+\(\s*["']([^"']{3,60})["']""", source):
        candidate = m.group(1)
        if candidate.startswith("/"):
            result["route_paths"].append(candidate)

    # ── title= / description= / name= string kwargs ───────────────────────
    for m in re.finditer(
        r"""(?:title|description|name|summary)\s*=\s*["']([^"'\n]{10,120})["']""",
        source,
        re.IGNORECASE,
    ):
        val = m.group(1).strip()
        if val:
            result["title_strings"].append(val)

    # ── AST walk ─────────────────────────────────────────────────────────
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return result

    # Module docstring.
    if (
        tree.body
        and isinstance(tree.body[0], ast.Expr)
        and isinstance(tree.body[0].value, ast.Constant)
        and isinstance(tree.body[0].value.value, str)
    ):
        raw = tree.body[0].value.value.strip()
        result["module_doc"] = raw.splitlines()[0].strip()[:200]

    # Function and class docstrings.
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and (
            node.body
            and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
            and isinstance(node.body[0].value.value, str)
        ):
            raw_doc = node.body[0].value.value.strip()
            first = raw_doc.splitlines()[0].strip()
            if len(first) > 15:
                result["symbol_docs"].append((node.name, first[:160]))

    # ── Domain keyword extraction from string constants ───────────────────
    _DOMAIN_KW_RE = re.compile(
        r"\b("
        r"escrow|order|payment|invoice|checkout|refund|capture|authorize|settle"
        r"|webhook|notify|confirm|verify|validate|authenticate|authorize"
        r"|upload|download|stream|chunk|embed|index|retrieve|search|query"
        r"|agent|chain|prompt|completion|generate|summarize|classify|extract"
        r"|user|account|session|token|profile|subscription|tier|plan"
        r"|email|message|notification|alert|report|export"
        r"|api|endpoint|route|handler|service|client|adapter|gateway"
        r")\b",
        re.IGNORECASE,
    )
    kw_counts: dict[str, int] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            for m in _DOMAIN_KW_RE.finditer(node.value):
                kw = m.group(1).lower()
                kw_counts[kw] = kw_counts.get(kw, 0) + 1
    # Keep keywords that appear at least twice, or unique ones if none qualify.
    frequent = {k for k, n in kw_counts.items() if n >= 2}
    result["domain_keywords"] = frequent if frequent else set(kw_counts.keys())

    return result


def _synthesise_purpose(
    repo_path: Path,
    modules_info: list[ModuleInfo],
    language_stats: dict[str, int],
    all_files: list[Path] | None = None,
) -> str:
    """Build a natural-prose purpose paragraph by deeply reading source files.

    Acts like an architect reading the codebase: collects module docstrings,
    function/class docstrings, route paths, FastAPI ``title``/``description``
    metadata, and recurring domain keywords from string literals to assemble
    a 2–3 sentence description of what the project actually does.

    Falls back to framework-hint heuristics only when source files yield
    nothing concrete.

    Args:
        repo_path: Repository root.
        modules_info: Pre-extracted module info.
        language_stats: Language → file count mapping.
        all_files: All relative file paths from the walk (optional; used to
            locate source files for deep reading).

    Returns:
        Synthesised 2–3 sentence purpose paragraph in natural prose.
    """
    all_imports = {imp for mi in modules_info for imp in mi.imports}
    primary_lang = max(language_stats, key=lambda k: language_stats[k]) if language_stats else ""

    # ── Deep-read key Python files ────────────────────────────────────────
    # Collect entry/core/ai files; also read any file whose name suggests it
    # holds the top-level application description.
    deep_reads: list[dict] = []
    _PRIORITY_STEMS = frozenset(
        {"app", "main", "server", "api", "agent", "core", "service", "__main__"}
    )
    # Rank candidates: priority-name files first, then entry-layer, then core/ai.
    if all_files:
        candidates = [
            f
            for f in all_files
            if f.suffix == ".py"
            and not any(p.startswith("test") for p in f.parts)
            and f.name != "__init__.py"
        ]
        candidates.sort(
            key=lambda f: (
                f.stem not in _PRIORITY_STEMS,
                {"entry": 0, "ai": 1, "core": 2}.get(
                    next(
                        (mi.group for mi in modules_info if mi.name == f.parts[0]),
                        "other",
                    ),
                    3,
                ),
                str(f),
            )
        )
        for rel in candidates[:12]:
            dr = _deep_read_file(repo_path / rel)
            if any([dr["module_doc"], dr["symbol_docs"], dr["title_strings"], dr["route_paths"]]):
                deep_reads.append(dr)

    # Gather all domain keywords and title strings from deep reads.
    all_domain_kw: set[str] = set()
    all_title_strings: list[str] = []
    all_route_paths: list[str] = []
    all_symbol_docs: list[tuple[str, str]] = []
    all_module_docs: list[str] = []

    for dr in deep_reads:
        all_domain_kw.update(dr["domain_keywords"])
        all_title_strings.extend(dr["title_strings"])
        all_route_paths.extend(dr["route_paths"])
        all_symbol_docs.extend(dr["symbol_docs"])
        if dr["module_doc"]:
            all_module_docs.append(dr["module_doc"])

    # Also pull docstrings from ModuleInfo (already-extracted, deduplicated).
    mi_docs: list[str] = []
    for mi in modules_info:
        if mi.docstring and mi.group in ("entry", "core", "ai"):
            clean = mi.docstring.rstrip(".").strip()
            if len(clean) > 20:
                mi_docs.append(clean)

    # ── Build the lead sentence ───────────────────────────────────────────
    _FRAMEWORK_LABELS: dict[str, str] = {
        "fastapi": "FastAPI",
        "flask": "Flask",
        "django": "Django",
        "typer": "Typer CLI",
        "click": "Click CLI",
        "starlette": "Starlette",
    }
    _AI_LABELS: dict[str, str] = {
        "openai": "OpenAI",
        "anthropic": "Anthropic",
        "transformers": "HuggingFace Transformers",
        "torch": "PyTorch",
        "langchain": "LangChain",
        "llama_index": "LlamaIndex",
        "groq": "Groq",
        "litellm": "LiteLLM",
        "cohere": "Cohere",
    }
    _DATA_LABELS: dict[str, str] = {
        "sqlalchemy": "SQLAlchemy",
        "psycopg2": "PostgreSQL",
        "pymongo": "MongoDB",
        "redis": "Redis",
    }

    frameworks = [label for pkg, label in _FRAMEWORK_LABELS.items() if pkg in all_imports]
    ai_libs = [label for pkg, label in _AI_LABELS.items() if pkg in all_imports]
    data_libs = [label for pkg, label in _DATA_LABELS.items() if pkg in all_imports]

    parts: list[str] = []

    # ── Lead: prefer a FastAPI/Flask title string as the most authoritative desc ──
    app_title = next(
        (s for s in all_title_strings if len(s) > 10 and not s.startswith("/")),
        "",
    )

    # Pick the best available prose seed.
    best_doc = (
        app_title
        or (all_module_docs[0] if all_module_docs else "")
        or (mi_docs[0] if mi_docs else "")
    )

    if best_doc and frameworks:
        sep = "." if best_doc.rstrip().endswith(".") else ""
        # Only append " Built with ..." when the best_doc isn't already a full sentence
        # that ends with the framework name (avoid "FastAPI service, built with FastAPI").
        fw_str = ", ".join(frameworks[:2])
        already_mentions_fw = any(fw.lower() in best_doc.lower() for fw in frameworks[:2])
        if already_mentions_fw:
            parts.append(f"{best_doc.rstrip('.')}{sep}")
        else:
            parts.append(f"{best_doc.rstrip('.')}, built with {fw_str}.")
    elif best_doc:
        sep = "." if not best_doc.rstrip().endswith(".") else ""
        parts.append(f"{best_doc.rstrip()}{sep}")
    elif frameworks:
        verb = (
            "web service"
            if any(f in frameworks for f in ("FastAPI", "Flask", "Django"))
            else "application"
        )
        parts.append(
            f"A {primary_lang} {verb} built with {', '.join(frameworks[:2])}."
            if primary_lang
            else f"A {verb} built with {', '.join(frameworks[:2])}."
        )
    elif primary_lang:
        parts.append(f"A {primary_lang} application.")

    # ── Second sentence: domain workflow from route paths + symbol docs ───
    # Collect the most informative symbol doc lines (avoid generic ones).
    _SKIP_GENERIC = re.compile(
        r"^(return|init|create|get|set|update|delete|handle|process|run|main|test)\b",
        re.IGNORECASE,
    )
    rich_symbol_docs = [
        doc for _name, doc in all_symbol_docs if len(doc) > 30 and not _SKIP_GENERIC.match(doc)
    ]

    # Build a domain phrase from keywords if we have enough of them.
    _DOMAIN_READABLE: dict[str, str] = {
        "escrow": "escrow management",
        "payment": "payment processing",
        "invoice": "invoice generation",
        "checkout": "checkout flows",
        "refund": "refund handling",
        "order": "order management",
        "embed": "embedding generation",
        "chunk": "document chunking",
        "prompt": "prompt engineering",
        "agent": "agent orchestration",
        "search": "semantic search",
        "index": "index management",
        "verify": "verification",
        "authenticate": "authentication",
        "user": "user management",
        "subscription": "subscription management",
        "webhook": "webhook processing",
        "notify": "notifications",
        "stream": "streaming responses",
    }
    domain_phrases = [
        _DOMAIN_READABLE[kw] for kw in sorted(all_domain_kw) if kw in _DOMAIN_READABLE
    ][:4]

    if rich_symbol_docs and not parts:
        # Only use a symbol doc as the lead when we have no better source.
        sep = "." if not rich_symbol_docs[0].rstrip().endswith(".") else ""
        parts.append(f"{rich_symbol_docs[0].rstrip()}{sep}")
    elif rich_symbol_docs:
        # Append as a workflow detail sentence — restate as a noun phrase.
        trimmed = rich_symbol_docs[0].rstrip(".")
        # Convert imperative ("Analyse a dispute") → "Analysis of a dispute"
        # Simply capitalise and treat as a capability note rather than a sentence fragment.
        capability = f"{trimmed[0].upper()}{trimmed[1:]}"
        if capability.lower() not in " ".join(parts).lower():
            parts.append(f"Key capability: {capability}.")
    elif domain_phrases:
        parts.append(f"Core capabilities include {', '.join(domain_phrases)}.")

    # ── Third sentence: AI/LLM and data capabilities ──────────────────────
    if ai_libs:
        parts.append(f"It integrates {', '.join(ai_libs[:2])} for AI/LLM capabilities.")
    if data_libs:
        parts.append(f"Data is persisted via {', '.join(data_libs[:2])}.")

    # Fallback: at least emit the domain keywords as a capability hint.
    if not parts and domain_phrases:
        parts.append(f"Core capabilities include {', '.join(domain_phrases)}.")

    return " ".join(parts) if parts else "A code repository."


def _collect_external_integrations(modules_info: list[ModuleInfo]) -> list[str]:
    """Return notable external service / API / framework integrations.

    Args:
        modules_info: Pre-extracted module info.

    Returns:
        Sorted list of external integration names.
    """
    _INTEGRATION_MAP: dict[str, str] = {
        "openai": "OpenAI API",
        "anthropic": "Anthropic API",
        "transformers": "HuggingFace Transformers",
        "torch": "PyTorch",
        "tensorflow": "TensorFlow",
        "sklearn": "scikit-learn",
        "boto3": "AWS (boto3)",
        "botocore": "AWS (botocore)",
        "google": "Google Cloud",
        "firebase": "Firebase",
        "supabase": "Supabase",
        "stripe": "Stripe",
        "twilio": "Twilio",
        "sendgrid": "SendGrid",
        "redis": "Redis",
        "celery": "Celery",
        "kafka": "Kafka",
        "pika": "RabbitMQ (pika)",
        "sqlalchemy": "SQLAlchemy (SQL DB)",
        "psycopg2": "PostgreSQL (psycopg2)",
        "pymongo": "MongoDB (PyMongo)",
        "httpx": "HTTP client (httpx)",
        "requests": "HTTP client (requests)",
        "aiohttp": "HTTP client (aiohttp)",
        "fastapi": "FastAPI",
        "flask": "Flask",
        "django": "Django",
        "uvicorn": "Uvicorn ASGI",
        "typer": "Typer CLI",
    }
    found: set[str] = set()
    for mi in modules_info:
        for pkg in mi.imports:
            if pkg in _INTEGRATION_MAP:
                found.add(_INTEGRATION_MAP[pkg])
    return sorted(found)


def _derive_run_instructions(
    repo_path: Path,
    manifests: list[str],
    entry_points: list[Path],
) -> list[str]:
    """Extract or generate instructions for running the project.

    Args:
        repo_path: Repository root.
        manifests: Manifest file names present.
        entry_points: Detected entry-point files.

    Returns:
        List of plain-text instruction strings.
    """
    instructions: list[str] = []

    if "pyproject.toml" in manifests:
        try:
            with open(repo_path / "pyproject.toml", "rb") as fh:
                data = tomllib.load(fh)
            scripts = data.get("project", {}).get("scripts", {})
            for name, target in list(scripts.items())[:3]:
                instructions.append(f"`{name}` — {target}")
        except Exception:  # noqa: BLE001
            pass

    for ep in entry_points[:4]:
        ep_str = str(ep)
        if ep_str.endswith(".py"):
            instructions.append(f"`python {ep_str}`")

    return instructions[:6]


# ---------------------------------------------------------------------------
# Key-file extraction (file-by-file analyzer)
# ---------------------------------------------------------------------------

#: Maximum number of key files reported in the README "Key Files" table.
_KEY_FILES_CAP: int = 15

#: Files (by name) that are never considered key files.
_KEY_FILE_EXCLUDE: frozenset[str] = frozenset(
    {"__init__.py", "setup.py", "conftest.py", "setup.cfg"}
)


def _extract_key_files(
    repo_path: Path,
    all_files: list[Path],
    modules_info: list[ModuleInfo],
) -> list[FileInfo]:
    """Analyse key source files individually and derive per-file responsibilities.

    Selection priority:
    1. Entry-point files.
    2. Python files with a docstring or public symbols.
    3. Representative files of modules with no standalone Python files.

    Private (``_``-prefixed) symbols are filtered out; snake_case symbol names
    are converted to readable phrases by :func:`FileInfo.purpose`.

    Args:
        repo_path: Repository root.
        all_files: Relative paths of all files found during the walk.
        modules_info: Pre-extracted module information (for layer lookup).

    Returns:
        A list of :class:`~gitgazer.models.FileInfo` records (≤ 15 entries).
    """
    # Build a file-level layer classifier based on the file's own name/content.
    _FILE_LAYER_PATTERNS: list[tuple[str, str]] = [
        # entry patterns
        ("cli", "entry"),
        ("app", "entry"),
        ("server", "entry"),
        ("web", "entry"),
        ("main", "entry"),
        ("wsgi", "entry"),
        ("asgi", "entry"),
        ("render", "entry"),
        ("route", "entry"),
        ("routes", "entry"),
        # ai patterns
        ("llm", "ai"),
        ("prompt", "ai"),
        ("prompts", "ai"),
        ("embedding", "ai"),
        ("embeddings", "ai"),
        ("rag", "ai"),
        ("agent", "ai"),
        ("inference", "ai"),
        ("model", "ai"),
        ("completion", "ai"),
        # integration patterns
        ("client", "integration"),
        ("webhook", "integration"),
        ("payment", "integration"),
        ("stripe", "integration"),
        ("paypal", "integration"),
        ("twilio", "integration"),
        ("sendgrid", "integration"),
        ("slack", "integration"),
        ("connector", "integration"),
        ("gateway", "integration"),
        # data patterns
        ("db", "data"),
        ("database", "data"),
        ("schema", "data"),
        ("repository", "data"),
        ("storage", "data"),
        ("cache", "data"),
        ("migration", "data"),
        # core patterns (default)
        ("scanner", "core"),
        ("mermaid", "core"),
        ("diagram", "core"),
        ("patcher", "core"),
        ("guard", "core"),
        ("util", "core"),
        ("service", "core"),
        ("engine", "core"),
        ("orchestrat", "core"),
        ("pipeline", "core"),
    ]

    module_layer = {mi.name: mi.group for mi in modules_info}

    def layer_for_file(rel: Path) -> str:
        """Classify a file into a semantic layer."""
        stem = rel.stem.lower()
        # Test files always go to "other".
        if any(p.startswith("test") for p in rel.parts):
            return "other"
        # Look for file-name signals first.
        for pattern, layer in _FILE_LAYER_PATTERNS:
            if pattern in stem:
                return layer
        # Fall back to module-level group.
        top = rel.parts[0] if len(rel.parts) > 1 else rel.stem
        return module_layer.get(top, "core")

    # Only consider Python source files; skip obvious stubs and tests.
    candidates: list[Path] = []
    for rel in all_files:
        if rel.suffix != ".py":
            continue
        if rel.name in _KEY_FILE_EXCLUDE:
            continue
        if any(p.startswith("test") for p in rel.parts):
            continue
        candidates.append(rel)

    # Sort: entry-layer files first, then core, then data, then other; within
    # each group sort alphabetically.
    _LAYER_ORDER = {"entry": 0, "core": 1, "ai": 2, "integration": 3, "data": 4, "other": 5}
    candidates.sort(key=lambda r: (_LAYER_ORDER.get(layer_for_file(r), 4), str(r)))

    results: list[FileInfo] = []
    seen: set[str] = set()

    for rel in candidates:
        if len(results) >= _KEY_FILES_CAP:
            break
        abs_path = repo_path / rel
        try:
            src = abs_path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue

        ast_info = _parse_python_file(src, set())
        public_classes = [c for c in ast_info["classes"] if not c.startswith("_")]
        public_functions = [f for f in ast_info["functions"] if not f.startswith("_")]

        # Skip empty stub files with nothing to say.
        if (
            not ast_info["docstring"]
            and not public_classes
            and not public_functions
            and rel.name not in ENTRY_POINT_NAMES
        ):
            continue

        key = str(rel)
        if key in seen:
            continue
        seen.add(key)

        snippets = _extract_code_snippets(src)
        role = _synthesise_file_role(
            rel=rel,
            docstring=ast_info["docstring"],
            public_classes=public_classes,
            public_functions=public_functions,
            imports=ast_info["imports"],
            src=src,
        )

        results.append(
            FileInfo(
                path=key,
                module=rel.parts[0] if len(rel.parts) > 1 else rel.stem,
                layer=layer_for_file(rel),
                docstring=ast_info["docstring"],
                classes=public_classes[:4],
                functions=public_functions[:4],
                role=role,
                code_snippets=snippets,
            )
        )

    return results


# ---------------------------------------------------------------------------
# Per-file role synthesis
# ---------------------------------------------------------------------------

#: Notable external packages that warrant a mention in a file's role description.
_NOTABLE_IMPORTS: dict[str, str] = {
    "fastapi": "FastAPI",
    "flask": "Flask",
    "django": "Django",
    "starlette": "Starlette",
    "typer": "Typer",
    "click": "Click",
    "openai": "OpenAI",
    "anthropic": "Anthropic",
    "groq": "Groq",
    "httpx": "httpx",
    "requests": "requests",
    "sqlalchemy": "SQLAlchemy",
    "psycopg2": "PostgreSQL",
    "pymongo": "MongoDB",
    "redis": "Redis",
    "stripe": "Stripe",
    "twilio": "Twilio",
    "pydantic": "Pydantic",
    "celery": "Celery",
    "boto3": "AWS SDK",
    "transformers": "HuggingFace",
    "torch": "PyTorch",
    "langchain": "LangChain",
    "llama_index": "LlamaIndex",
}


def _synthesise_file_role(
    rel: Path,
    docstring: str,
    public_classes: list[str],
    public_functions: list[str],
    imports: list[str],
    src: str,
) -> str:
    """Synthesise a concise, architect-level role description for a single file.

    Reads the file's actual content — module docstring, function/class
    docstrings, route paths, FastAPI/Flask ``title``/``description`` kwargs,
    and domain-keyword string literals — to produce a human-readable
    architectural note.  Entry-point files (``app.py``, ``main.py``, etc.)
    receive a description derived from the application metadata they expose,
    never the generic ``"Supporting source file."`` fallback.

    When the module docstring is already a full sentence (≥ 40 chars) it is
    used as-is; otherwise the function attempts to append integration context.

    Args:
        rel: Repository-relative file path.
        docstring: First docstring line from the file (may be empty).
        public_classes: Public class names defined in the file.
        public_functions: Public function names defined in the file.
        imports: External package names imported by the file.
        src: Full source text (used for route/API pattern detection and
             deep-read extraction).

    Returns:
        Architect-level role string.  Returns empty string only when the file
        is truly empty of meaningful signals; callers should handle that by
        relying on :attr:`FileInfo.purpose`.
    """
    import_set = set(imports)
    notable = [label for pkg, label in _NOTABLE_IMPORTS.items() if pkg in import_set]

    # Detect route-handler patterns.
    has_routes = bool(re.search(r"@(?:app|router|blueprint)\.\w+\s*\(", src))
    # Detect LLM API calls.
    has_llm_calls = bool(re.search(r"openai\.|anthropic\.|groq\.|\.chat\.completions\.create", src))
    # Detect HTTP client calls to external services.
    has_http_calls = bool(re.search(r"(?:httpx|requests|aiohttp)\.\w+\(", src, re.IGNORECASE))

    # ── Deep-read: extract title/description kwargs and function docstrings ──
    # title= / description= kwargs (FastAPI, Flask, etc.)
    title_strings: list[str] = []
    for m in re.finditer(
        r"""(?:title|description|summary)\s*=\s*["']([^"'\n]{10,120})["']""",
        src,
        re.IGNORECASE,
    ):
        val = m.group(1).strip()
        if val and not val.startswith("/"):
            title_strings.append(val)

    # Route paths — collect up to 4 to give a flavour of the API surface.
    route_paths: list[str] = []
    for m in re.finditer(r"""@\w+\.\w+\(\s*["']([^"']{3,60})["']""", src):
        candidate = m.group(1)
        if candidate.startswith("/"):
            route_paths.append(candidate)
            if len(route_paths) >= 4:
                break

    # Function docstrings — first line of each def/async def at module level.
    func_docs: list[str] = []
    try:
        tree = ast.parse(src)
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
                node.body
                and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)
                and isinstance(node.body[0].value.value, str)
            ):
                raw = node.body[0].value.value.strip().splitlines()[0].strip()
                if len(raw) > 20:
                    func_docs.append(raw)
    except SyntaxError:
        pass

    # ── Lead sentence ─────────────────────────────────────────────────────
    is_entry = rel.stem in {"app", "main", "server", "api", "__main__", "wsgi", "asgi"}

    if title_strings and is_entry:
        lead = title_strings[0]
        if not lead.rstrip().endswith("."):
            lead = f"{lead}."
    elif docstring and len(docstring) >= 20:
        lead = docstring
    elif public_classes and public_functions:
        class_names = ", ".join(public_classes[:2])
        func_names = ", ".join(public_functions[:2])
        lead = f"Defines {class_names} and exposes {func_names}"
    elif public_classes:
        class_names = ", ".join(public_classes[:3])
        lead = f"Defines {class_names}"
    elif public_functions:
        func_names = ", ".join(public_functions[:3])
        lead = f"Provides {func_names}"
    elif func_docs:
        lead = func_docs[0]
    elif title_strings:
        lead = title_strings[0]
        if not lead.rstrip().endswith("."):
            lead = f"{lead}."
    elif is_entry:
        if route_paths:
            lead = f"Entry point exposing {len(route_paths)} route(s)"
        else:
            lead = "Application entry point"
    else:
        return ""

    # ── Append context clauses ─────────────────────────────────────────────
    clauses: list[str] = []

    if has_routes:
        if route_paths:
            sample = ", ".join(f"`{p}`" for p in route_paths[:2])
            clauses.append(f"exposes HTTP routes including {sample}")
        else:
            clauses.append("exposes HTTP route handlers")
    if has_llm_calls:
        clauses.append("makes LLM API calls")
    if has_http_calls and not has_llm_calls:
        clauses.append("makes outbound HTTP requests")

    if notable:
        skip = set()
        if has_routes:
            skip.update({"FastAPI", "Flask", "Django", "Starlette"})
        if has_llm_calls:
            skip.update({"OpenAI", "Anthropic", "Groq"})
        if has_http_calls:
            skip.add("httpx")
        filtered = [n for n in notable if n not in skip]
        if filtered:
            clauses.append(f"uses {', '.join(filtered[:3])}")

    if clauses:
        joined = "; ".join(clauses)
        if not any(c.lower() in lead.lower() for c in clauses):
            if lead.rstrip().endswith("."):
                # Lead is a full sentence — start a new sentence.
                return f"{lead.rstrip()} It {joined}."
            else:
                return f"{lead.rstrip()}; {joined}."

    return lead


# ---------------------------------------------------------------------------
# Code snippet extraction (for LLM context)
# ---------------------------------------------------------------------------

#: Patterns that signal architecturally interesting code — route decorators,
#: LLM/HTTP calls, prompt strings, SQL, class definitions with base classes.
_SNIPPET_SIGNAL_RE: re.Pattern[str] = re.compile(
    r"""
    (?:
        @(?:app|router|blueprint)\.\w+\s*\(          # FastAPI/Flask route decorator
      | @\w+\.route\s*\(                              # any .route(...) decorator
      | (?:httpx|requests|aiohttp)\.\w+\(            # HTTP client calls
      | openai\.|anthropic\.|groq\.|cohere\.          # LLM SDK calls
      | \.chat\.completions\.create\(                 # OpenAI-style completion
      | ChatOpenAI|ChatAnthropic|ChatGroq             # LangChain chat models
      | prompt\s*=|system_prompt\s*=                  # prompt assignments
      | sqlalchemy\.|Session\(|engine\.|Base\.        # ORM
      | redis\.Redis|redis\.from_url                  # Redis
      | stripe\.|paypal\.|twilio\.                    # Payment/comms SDKs
    )
    """,
    re.VERBOSE | re.IGNORECASE,
)


def _extract_code_snippets(source: str, max_snippets: int = 4) -> list[str]:
    """Extract short, architecturally significant code snippets from *source*.

    Finds lines that match :data:`_SNIPPET_SIGNAL_RE` (route handlers, LLM
    calls, HTTP requests, prompt assignments, SDK calls) and returns a window
    of ± 2 lines around each match, deduplicated and capped at *max_snippets*.

    Args:
        source: Python source code text.
        max_snippets: Maximum number of snippets to return.

    Returns:
        List of short multi-line strings, each ≤ 8 lines.
    """
    lines = source.splitlines()
    seen_starts: set[int] = set()
    snippets: list[str] = []

    for lineno, line in enumerate(lines):
        if not _SNIPPET_SIGNAL_RE.search(line):
            continue
        # Window: 1 line before the match … 4 lines after (up to 6 lines total).
        start = max(0, lineno - 1)
        end = min(len(lines), lineno + 5)
        # Avoid emitting overlapping windows.
        if any(abs(start - s) < 4 for s in seen_starts):
            continue
        seen_starts.add(start)
        window = lines[start:end]
        # Strip common leading whitespace so snippets are readable standalone.
        stripped = _dedent_lines(window)
        snippets.append(stripped)
        if len(snippets) >= max_snippets:
            break

    return snippets


def _dedent_lines(lines: list[str]) -> str:
    """Remove common leading whitespace from a list of lines.

    Args:
        lines: Source lines to dedent.

    Returns:
        Joined string with uniform indentation removed.
    """
    non_empty = [ln for ln in lines if ln.strip()]
    if not non_empty:
        return "\n".join(lines)
    min_indent = min(len(ln) - len(ln.lstrip()) for ln in non_empty)
    return "\n".join(ln[min_indent:] if len(ln) >= min_indent else ln for ln in lines)


# ---------------------------------------------------------------------------
# Summary generation
# ---------------------------------------------------------------------------


def _build_summary(
    *,
    repo_path: Path,
    modules: list[str],
    modules_info: list[ModuleInfo],
    entry_points: list[Path],
    manifests: list[str],
    language_stats: dict[str, int],
    changed_files: list[str],
    purpose: str,
    external_integrations: list[str],
) -> str:
    """Generate a structured plain-text architectural summary.

    The summary leads with a 2–3 sentence prose overview derived from real
    source content (docstrings, route paths, domain keywords) rather than
    generic "A Python application." boilerplate, then follows with language
    stats, integrations, per-module responsibilities, entry points, and
    recent merge activity.

    Args:
        repo_path: Repository root.
        modules: Module name list.
        modules_info: Content-extracted module details.
        entry_points: Entry-point files.
        manifests: Manifest file names present.
        language_stats: Language → file count mapping.
        changed_files: Files changed in the latest merge.
        purpose: Pre-derived purpose string.
        external_integrations: Detected external integrations.

    Returns:
        Structured plain-text summary.
    """
    lines: list[str] = []

    # ── Narrative overview ────────────────────────────────────────────────
    # `purpose` already carries the best 2–3 sentence description from
    # _derive_purpose (which calls _synthesise_purpose for deep source reads).
    # We also try to append a secondary doc from a different entry/core module
    # to give a richer second angle when the primary doc is very short.
    if purpose:
        lines.append(purpose)

        # Look for a second distinct module docstring as a workflow sentence.
        seen_lead = purpose.lower()
        for mi in modules_info:
            if mi.group not in ("entry", "core", "ai"):
                continue
            doc = mi.docstring.strip().rstrip(".")
            if len(doc) < 20:
                continue
            if doc.lower() in seen_lead:
                continue
            # Only add it if it brings genuinely new information.
            if not any(word in seen_lead for word in doc.lower().split()[:3]):
                trailing = f"{doc[0].upper()}{doc[1:]}."
                lines.append(trailing)
                break

        lines.append("")

    # ── Language / stack ──────────────────────────────────────────────────
    if language_stats:
        primary = max(language_stats, key=lambda k: language_stats[k])
        breakdown = ", ".join(
            f"{lang} ({n})" for lang, n in sorted(language_stats.items(), key=lambda x: -x[1])
        )
        lines += [f"Primary language: {primary}", f"File breakdown: {breakdown}", ""]

    # ── Frameworks / integrations ─────────────��───────────────────────────
    all_imports = {imp for mi in modules_info for imp in mi.imports}
    framework_hints = _detect_frameworks_from_imports(all_imports, manifests, repo_path)
    if framework_hints:
        lines += [f"Frameworks & tools: {', '.join(sorted(framework_hints))}", ""]
    if external_integrations:
        lines += [f"External integrations: {', '.join(external_integrations[:6])}", ""]

    # ── Per-module responsibilities ───────────────────────────────────────
    if modules_info:
        lines.append("Key modules & responsibilities:")
        for mi in modules_info:
            if mi.name.lower() in ("tests", "test", "__pycache__"):
                continue
            # Build a richer per-module line: group label + purpose.
            from gitgazer.models import LAYER_LABELS

            layer_label = LAYER_LABELS.get(mi.group, mi.group)
            purpose_text = mi.purpose
            lines.append(f"  [{layer_label}] {mi.name}: {purpose_text}")
        lines.append("")

    # ── Entry points ──────────────────────────────────────────────────────
    if entry_points:
        ep_strs = [str(p) for p in entry_points[:5]]
        lines += [f"Entry points: {', '.join(ep_strs)}", ""]

    # ── Recent merge changes ──────────────────────────────────────────────
    if changed_files:
        lines.append(f"Latest merge changed {len(changed_files)} file(s):")
        for f in changed_files[:6]:
            lines.append(f"  - {f}")
        if len(changed_files) > 6:
            lines.append(f"  ... and {len(changed_files) - 6} more.")
    else:
        lines.append("Latest merge: no merge commit found or no files changed.")

    return "\n".join(lines)


def _detect_frameworks_from_imports(
    all_imports: set[str],
    manifests: list[str],
    repo_path: Path,
) -> set[str]:
    """Return detected framework names from collected import names and manifests.

    Args:
        all_imports: All external package names imported across the repo.
        manifests: Manifest file names present.
        repo_path: Repository root.

    Returns:
        Set of human-readable framework/tool names.
    """
    hints: set[str] = set()
    dep_str = " ".join(all_imports).lower()

    _FRAMEWORK_MAP = {
        "fastapi": "FastAPI",
        "django": "Django",
        "flask": "Flask",
        "starlette": "Starlette",
        "typer": "Typer",
        "click": "Click",
        "sqlalchemy": "SQLAlchemy",
        "pydantic": "Pydantic",
        "celery": "Celery",
        "pytest": "pytest",
        "hypothesis": "Hypothesis",
        "uvicorn": "Uvicorn",
        "httpx": "httpx",
        "torch": "PyTorch",
        "transformers": "HuggingFace",
        "sklearn": "scikit-learn",
        "pandas": "pandas",
        "numpy": "numpy",
        "boto3": "AWS SDK",
        "openai": "OpenAI",
    }
    for key, name in _FRAMEWORK_MAP.items():
        if key in dep_str:
            hints.add(name)

    if "Cargo.toml" in manifests:
        hints.add("Rust / Cargo")
    if "go.mod" in manifests:
        hints.add("Go modules")

    return hints


# ---------------------------------------------------------------------------
# Legacy edge inference (kept for non-Python repos / fallback)
# ---------------------------------------------------------------------------


def _infer_edges(
    repo_path: Path, all_files: list[Path], modules: list[str]
) -> list[tuple[str, str]]:
    """Infer dependency edges via regex import scanning (legacy fallback).

    Args:
        repo_path: Repository root.
        all_files: Relative file paths from the walk.
        modules: Known top-level module names.

    Returns:
        Deduplicated list of ``(src, dst)`` edge tuples.
    """
    module_set = set(modules)
    edges: set[tuple[str, str]] = set()

    for rel in all_files:
        if rel.suffix != ".py":
            continue
        source_module = rel.parts[0] if len(rel.parts) > 1 else rel.stem
        if source_module not in module_set:
            continue
        try:
            content = (repo_path / rel).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for match in _IMPORT_RE.finditer(content):
            imported_root = (match.group(1) or match.group(2) or "").split(".")[0].strip()
            if imported_root and imported_root in module_set and imported_root != source_module:
                edges.add((source_module, imported_root))

    return list(edges)


# ---------------------------------------------------------------------------
# Deep code context extractor (for LLM enrichment)
# ---------------------------------------------------------------------------

#: Maximum characters of raw source code to include per file in the deep context.
_CTX_MAX_FILE_CHARS: int = 2_000

#: Maximum files whose full source is included.
_CTX_MAX_SOURCE_FILES: int = 8

#: Env-var reference regex — matches os.getenv("…"), os.environ["…"], process.env.XXX, etc.
_ENV_VAR_RE: re.Pattern[str] = re.compile(
    r"""
    (?:
        os\.getenv\(\s*["'](?P<a>[A-Z][A-Z0-9_]{2,})["']       # os.getenv("VAR")
      | os\.environ\.get\(\s*["'](?P<b>[A-Z][A-Z0-9_]{2,})["'] # os.environ.get("VAR")
      | os\.environ\[\s*["'](?P<c>[A-Z][A-Z0-9_]{2,})["']\s*\] # os.environ["VAR"]
      | process\.env\.(?P<d>[A-Z][A-Z0-9_]{2,})                 # JS: process.env.VAR
    )
    """,
    re.VERBOSE,
)

#: Priority stems for files to include in the deep context first.
_CONTEXT_PRIORITY_STEMS: frozenset[str] = frozenset(
    {
        "app",
        "main",
        "server",
        "api",
        "agent",
        "core",
        "service",
        "__main__",
        "cli",
        "web",
        "routes",
        "models",
        "scanner",
    }
)

#: CI workflow file patterns.
_CI_PATTERNS: tuple[str, ...] = (
    ".github/workflows/*.yml",
    ".github/workflows/*.yaml",
    ".circleci/config.yml",
    ".travis.yml",
    "Jenkinsfile",
)


def extract_deep_code_context(repo_path: Path, all_files: list[Path]) -> str:
    """Extract a rich code context string for the LLM prompt while the repo is on disk.

    Collects:

    a. An annotated file tree (every file with a brief role comment).
    b. Full source of up to ``_CTX_MAX_SOURCE_FILES`` key entry/core/AI source
       files, truncated to ``_CTX_MAX_FILE_CHARS`` each.
    c. Contents of ``requirements.txt``, ``pyproject.toml``, and
       ``package.json`` (if present).
    d. CI workflow files (GitHub Actions, CircleCI, Travis, Jenkinsfile).
    e. All environment variables referenced via ``os.getenv`` /
       ``os.environ`` / ``process.env`` across the entire codebase.

    The result is a single string intended to be appended to the LLM prompt
    so the model reads actual source rather than only the structured summary.

    Args:
        repo_path: Absolute path to the repository root (must still exist on disk).
        all_files: Relative file paths from the directory walk.

    Returns:
        Multi-section string (plain text, uses ``===`` section separators).
    """
    sections: list[str] = []

    # ── (a) Annotated file tree ───────────────────────────────────────────
    tree_lines: list[str] = []
    _LAYER_COMMENT: dict[str, str] = {
        "entry": "# entry point",
        "ai": "# AI/LLM layer",
        "integration": "# external integration",
        "data": "# data/storage",
        "core": "# core logic",
        "other": "# supporting",
    }
    _SKIP_EXTS: frozenset[str] = frozenset(
        {".pyc", ".pyo", ".pyd", ".so", ".dll", ".exe", ".bin", ".lock"}
    )

    def _guess_layer(rel: Path) -> str:
        stem = rel.stem.lower()
        if any(p.startswith("test") for p in rel.parts):
            return "other"
        for pattern, layer in [
            (("cli", "app", "main", "server", "web", "routes", "wsgi", "asgi"), "entry"),
            (("llm", "ai", "agent", "prompt", "embedding", "rag", "completion"), "ai"),
            (("client", "webhook", "stripe", "paypal", "gateway", "connector"), "integration"),
            (("db", "database", "schema", "storage", "cache", "migration", "crud"), "data"),
        ]:
            if any(kw in stem for kw in pattern):
                return layer
        return "core"

    for rel in sorted(all_files):
        if rel.suffix in _SKIP_EXTS:
            continue
        depth = len(rel.parts) - 1
        indent = "  " * depth
        layer = _guess_layer(rel)
        comment = _LAYER_COMMENT.get(layer, "")
        tree_lines.append(f"{indent}{rel.name}  {comment}")

    if tree_lines:
        sections.append("=== FILE TREE ===\n" + "\n".join(tree_lines))

    # ── (b) Key source file contents ─────────────────────────────────────
    source_files: list[Path] = []
    for rel in all_files:
        if rel.suffix not in {".py", ".js", ".ts", ".go", ".rs"}:
            continue
        if rel.name in {"__init__.py", "conftest.py", "setup.py"}:
            continue
        if any(p.startswith("test") for p in rel.parts):
            continue
        source_files.append(rel)

    # Sort: priority-stem files first, then by layer heuristic.
    source_files.sort(
        key=lambda r: (
            r.stem not in _CONTEXT_PRIORITY_STEMS,
            {"entry": 0, "ai": 1, "core": 2, "integration": 3, "data": 4, "other": 5}.get(
                _guess_layer(r), 5
            ),
            str(r),
        )
    )

    for rel in source_files[:_CTX_MAX_SOURCE_FILES]:
        try:
            text = (repo_path / rel).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        truncated = text[:_CTX_MAX_FILE_CHARS]
        if len(text) > _CTX_MAX_FILE_CHARS:
            truncated += f"\n... [truncated, {len(text) - _CTX_MAX_FILE_CHARS} chars omitted]"
        sections.append(f"=== SOURCE: {rel} ===\n{truncated}")

    # ── (c) Dependency manifests ──────────────────────────────────────────
    _MANIFEST_NAMES: tuple[str, ...] = (
        "requirements.txt",
        "pyproject.toml",
        "package.json",
        "Cargo.toml",
        "go.mod",
    )
    for name in _MANIFEST_NAMES:
        mpath = repo_path / name
        if mpath.exists():
            try:
                text = mpath.read_text(encoding="utf-8", errors="ignore")
                sections.append(f"=== MANIFEST: {name} ===\n{text[:3_000]}")
            except OSError:
                pass

    # ── (d) CI workflow files ─────────────────────────────────────────────
    import glob

    for pattern in _CI_PATTERNS:
        for match_path in sorted(glob.glob(str(repo_path / pattern))):
            rel_ci = Path(match_path).relative_to(repo_path)
            try:
                text = Path(match_path).read_text(encoding="utf-8", errors="ignore")
                sections.append(f"=== CI WORKFLOW: {rel_ci} ===\n{text[:2_000]}")
            except OSError:
                pass

    # ── (e) Environment variable references ──────────────────────────────
    env_vars: set[str] = set()
    for rel in all_files:
        if rel.suffix not in {".py", ".js", ".ts"}:
            continue
        try:
            text = (repo_path / rel).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for m in _ENV_VAR_RE.finditer(text):
            var = m.group("a") or m.group("b") or m.group("c") or m.group("d") or ""
            if var:
                env_vars.add(var)

    if env_vars:
        env_list = "\n".join(f"  {v}" for v in sorted(env_vars))
        sections.append(f"=== ENVIRONMENT VARIABLES DETECTED ===\n{env_list}")

    return "\n\n".join(sections)
