"""Repository scanner for GitGazer.

Walks a local Git repository, detects languages, frameworks, entry points,
top-level modules, and the set of files changed in the most recent merge
commit.  Assembles everything into a :class:`~gitgazer.models.RepoAnalysis`.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import tomllib
from pathlib import Path

from gitgazer.mermaid import build_diagram
from gitgazer.models import RepoAnalysis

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

# Map of file extension → language name.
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


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def scan_repo(repo_path: Path) -> RepoAnalysis:
    """Scan a local Git repository and return a complete analysis.

    Steps performed:
    1. Validate that *repo_path* exists and is a Git repository.
    2. Walk the directory tree (skipping vendor / cache directories).
    3. Detect manifests, entry points, language stats, and top-level modules.
    4. Retrieve changed files from the most recent merge commit.
    5. Build a validated Mermaid diagram.
    6. Generate a plain-text summary (≤ 300 words).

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
    edges = _infer_edges(repo_path, all_files, modules)
    changed_files = _git_diff_for_merge(repo_path)
    diagram = build_diagram(modules, changed_files, edges)
    summary = _build_summary(
        repo_path=repo_path,
        modules=modules,
        entry_points=entry_points,
        manifests=manifests,
        language_stats=language_stats,
        changed_files=changed_files,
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
        A 4-tuple of:
        * all source files found
        * entry-point files
        * manifest file names (not full paths)
        * language → file count mapping
    """
    all_files: list[Path] = []
    entry_points: list[Path] = []
    manifests: list[str] = []
    language_stats: dict[str, int] = {}

    for dirpath, dirnames, filenames in os.walk(repo_path, topdown=True):
        # Prune skipped directories in-place so os.walk doesn't descend.
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]

        for filename in filenames:
            filepath = Path(dirpath) / filename
            rel = filepath.relative_to(repo_path)

            all_files.append(rel)

            # Track language stats.
            ext = filepath.suffix.lower()
            if lang := _EXT_LANG.get(ext):
                language_stats[lang] = language_stats.get(lang, 0) + 1

            # Detect manifest files.
            if filename in MANIFEST_NAMES:
                manifests.append(filename)

            # Detect named entry points.
            if filename in ENTRY_POINT_NAMES:
                entry_points.append(rel)
                continue

            # Detect __main__ guard in Python files.
            if ext == ".py" and rel not in entry_points:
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

    For Python repositories this returns top-level packages (directories
    containing ``__init__.py``) plus standalone ``.py`` files at the root.
    For non-Python repos the top-level directories with source files are used.

    Args:
        repo_path: Repository root (used for resolving absolute paths).
        all_files: Relative paths of all files found during the walk.

    Returns:
        Deduplicated list of module names.
    """
    modules: list[str] = []
    seen: set[str] = set()

    # Python packages: top-level dirs containing __init__.py.
    for f in all_files:
        parts = f.parts
        if len(parts) >= 2 and f.name == "__init__.py":
            pkg = parts[0]
            if pkg not in seen:
                seen.add(pkg)
                modules.append(pkg)

    # Top-level .py files (excluding __init__.py itself).
    for f in all_files:
        if f.suffix == ".py" and len(f.parts) == 1 and f.name != "__init__.py":
            name = f.stem
            if name not in seen:
                seen.add(name)
                modules.append(name)

    # For non-Python files: top-level source directories.
    top_level_dirs: dict[str, int] = {}
    for f in all_files:
        if len(f.parts) >= 2:
            top_dir = f.parts[0]
            if top_dir not in seen:
                top_level_dirs[top_dir] = top_level_dirs.get(top_dir, 0) + 1

    # Add top-level dirs sorted by file count (most files first).
    for dir_name in sorted(top_level_dirs, key=lambda k: top_level_dirs[k], reverse=True):
        if dir_name not in seen:
            seen.add(dir_name)
            modules.append(dir_name)

    return modules


# ---------------------------------------------------------------------------
# Import / edge inference
# ---------------------------------------------------------------------------


def _infer_edges(
    repo_path: Path, all_files: list[Path], modules: list[str]
) -> list[tuple[str, str]]:
    """Infer dependency edges between modules via static import analysis.

    Scans Python source files for ``import`` and ``from … import`` statements
    and returns pairs ``(importer_module, imported_module)`` where both sides
    are in the known *modules* list.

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

        # Determine which module this file belongs to.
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
# Git helpers
# ---------------------------------------------------------------------------


def _git_diff_for_merge(repo_path: Path) -> list[str]:
    """Return files changed in the most recent merge commit.

    Runs:
    1. ``git log --merges -1 --format=%H`` to get the latest merge SHA.
    2. ``git diff <sha>^1 <sha> --name-only`` to list changed files.

    Falls back to an empty list when no merge commit exists or git is not
    available.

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
# Summary generation
# ---------------------------------------------------------------------------


def _build_summary(
    *,
    repo_path: Path,
    modules: list[str],
    entry_points: list[Path],
    manifests: list[str],
    language_stats: dict[str, int],
    changed_files: list[str],
) -> str:
    """Generate a plain-text architectural summary (≤ 300 words).

    This is a deterministic rule-based summariser.  It describes the detected
    stack, components, and recent changes without making external API calls.

    Args:
        repo_path: Repository root (used for name and manifest parsing).
        modules: Detected top-level modules.
        entry_points: Detected entry-point files.
        manifests: Manifest file names found.
        language_stats: Language → file count mapping.
        changed_files: Files changed in the latest merge.

    Returns:
        A plain-text summary string.
    """
    lines: list[str] = []

    repo_name = repo_path.name
    lines.append(f"# {repo_name}")
    lines.append("")

    # --- Language / stack ---
    if language_stats:
        primary_lang = max(language_stats, key=lambda k: language_stats[k])
        lang_summary = ", ".join(
            f"{lang} ({count})"
            for lang, count in sorted(language_stats.items(), key=lambda x: -x[1])
        )
        lines.append(f"**Primary language**: {primary_lang}")
        lines.append(f"**File breakdown**: {lang_summary}")
    else:
        lines.append("**Languages**: none detected.")

    lines.append("")

    # --- Manifests / framework hints ---
    framework_hints = _detect_frameworks(repo_path, manifests)
    if framework_hints:
        lines.append(f"**Frameworks / tools**: {', '.join(framework_hints)}")
        lines.append("")

    # --- Modules ---
    if modules:
        lines.append(f"**Top-level modules** ({len(modules)}): {', '.join(modules[:10])}")
        if len(modules) > 10:
            lines.append(f"  … and {len(modules) - 10} more.")
        lines.append("")

    # --- Entry points ---
    if entry_points:
        ep_names = [str(p) for p in entry_points[:5]]
        lines.append(f"**Entry points**: {', '.join(ep_names)}")
        lines.append("")

    # --- Recent changes ---
    if changed_files:
        lines.append(f"**Latest merge changed {len(changed_files)} file(s)**:")
        for f in changed_files[:8]:
            lines.append(f"  - {f}")
        if len(changed_files) > 8:
            lines.append(f"  … and {len(changed_files) - 8} more.")
    else:
        lines.append("**Latest merge**: no merge commit found or no files changed.")

    return "\n".join(lines)


def _detect_frameworks(repo_path: Path, manifests: list[str]) -> list[str]:
    """Heuristically detect frameworks from manifest contents.

    Reads ``pyproject.toml`` / ``package.json`` and looks for well-known
    dependency names.

    Args:
        repo_path: Repository root.
        manifests: List of manifest file names present in the repo.

    Returns:
        Sorted list of detected framework/tool names.
    """
    hints: set[str] = set()

    if "pyproject.toml" in manifests:
        try:
            with open(repo_path / "pyproject.toml", "rb") as fh:
                data = tomllib.load(fh)
            deps: list[str] = []
            deps += data.get("project", {}).get("dependencies", [])
            for extra in data.get("project", {}).get("optional-dependencies", {}).values():
                deps += extra
            dep_str = " ".join(deps).lower()
            _check_py_frameworks(dep_str, hints)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Could not parse pyproject.toml: %s", exc)

    if "package.json" in manifests:
        try:
            import json

            with open(repo_path / "package.json", encoding="utf-8") as fh:
                pkg = json.load(fh)
            all_deps = {
                **pkg.get("dependencies", {}),
                **pkg.get("devDependencies", {}),
            }
            dep_str = " ".join(all_deps.keys()).lower()
            _check_js_frameworks(dep_str, hints)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Could not parse package.json: %s", exc)

    if "Cargo.toml" in manifests:
        hints.add("Rust / Cargo")

    if "go.mod" in manifests:
        hints.add("Go modules")

    return sorted(hints)


def _check_py_frameworks(dep_str: str, hints: set[str]) -> None:
    """Add Python framework names to *hints* based on dependency strings.

    Args:
        dep_str: Lowercased concatenation of dependency specifiers.
        hints: Mutable set to update in-place.
    """
    checks = {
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
    }
    for key, name in checks.items():
        if key in dep_str:
            hints.add(name)


def _check_js_frameworks(dep_str: str, hints: set[str]) -> None:
    """Add JavaScript framework names to *hints* based on dependency strings.

    Args:
        dep_str: Lowercased concatenation of package names.
        hints: Mutable set to update in-place.
    """
    checks = {
        "react": "React",
        "vue": "Vue",
        "angular": "Angular",
        "svelte": "Svelte",
        "next": "Next.js",
        "nuxt": "Nuxt",
        "express": "Express",
        "fastify": "Fastify",
        "vite": "Vite",
        "webpack": "Webpack",
        "typescript": "TypeScript",
    }
    for key, name in checks.items():
        if key in dep_str:
            hints.add(name)
