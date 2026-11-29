"""Command-line interface for GitGazer.

Exposes:
    gitgazer scan <path>  — scan a repository and optionally write README.md
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

import typer

from gitgazer.llm_agent import enrich_with_llm
from gitgazer.models import RepoAnalysis
from gitgazer.readme_patcher import patch_readme
from gitgazer.scanner import scan_repo

logger = logging.getLogger(__name__)

_root_app = typer.Typer(
    name="gitgazer",
    help="Analyse a Git repository and keep its README diagram up-to-date.",
    add_completion=False,
    no_args_is_help=True,
)

# Public entrypoint — called as `app` from pyproject.toml scripts.
app = _root_app

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_FOLDER_TREE_MAX_FILES = 40
_FOLDER_TREE_MAX_DEPTH = 3

_SKIP_DIRS = frozenset(
    {
        ".git",
        "__pycache__",
        "node_modules",
        ".venv",
        "venv",
        "env",
        "dist",
        "build",
    }
)


def _is_skip_dir(name: str) -> bool:
    """Return True if *name* is a directory that should be excluded from the tree."""
    return name in _SKIP_DIRS or name.endswith(".egg-info")


def _build_folder_tree(repo_path: Path) -> str:
    """Generate a Markdown-formatted folder tree (depth ≤ 3, capped at 40 entries).

    Args:
        repo_path: Repository root.

    Returns:
        A code-block string representing the folder structure.
    """
    lines: list[str] = [repo_path.name + "/"]
    count = 0

    def _walk(path: Path, depth: int, prefix: str) -> None:
        nonlocal count
        if depth > _FOLDER_TREE_MAX_DEPTH or count >= _FOLDER_TREE_MAX_FILES:
            return
        entries = sorted(
            path.iterdir(),
            key=lambda p: (not p.is_dir(), p.name.lower()),
        )
        visible = [
            e
            for e in entries
            if not e.name.startswith(".") and (not e.is_dir() or not _is_skip_dir(e.name))
        ]
        for idx, entry in enumerate(visible):
            if count >= _FOLDER_TREE_MAX_FILES:
                lines.append(f"{prefix}└── …")
                return
            connector = "└── " if idx == len(visible) - 1 else "├── "
            lines.append(f"{prefix}{connector}{entry.name}{'/' if entry.is_dir() else ''}")
            count += 1
            if entry.is_dir():
                extension = "    " if idx == len(visible) - 1 else "│   "
                _walk(entry, depth + 1, prefix + extension)

    import contextlib

    with contextlib.suppress(PermissionError):
        _walk(repo_path, 1, "")

    return "```\n" + "\n".join(lines) + "\n```"


def _build_readme_section(analysis: RepoAnalysis, enhanced_summary: str = "") -> str:
    """Compose the full content block to inject between the GitGazer markers.

    Sections emitted:
    * ``## Overview``       — 2-3 sentence project summary (LLM-enhanced when available).
    * ``## Architecture``   — colourful Mermaid flowchart.
    * ``## Key Files & Responsibilities`` — table of key source files.
    * ``## Tech Stack & Integrations``    — frameworks and external services.
    * ``## Quickstart``     — install / run commands from manifests / entry points.
    * ``## Latest Merge Update`` — changed files from the most recent merge.

    Args:
        analysis: Completed repository analysis.
        enhanced_summary: Optional LLM-generated prose to use as the Overview
            paragraph.  When non-empty it replaces the deterministic summary.

    Returns:
        Multi-line string to place between the markers (no marker lines included).
    """
    parts: list[str] = []

    # ── Overview ──────────────────────────────────────────────────────────
    parts.append("## Overview")
    parts.append("")

    # Project name line — only emit if we have a non-generic name.
    project_name = analysis.project_name or ""
    _GENERIC_SLUGS = frozenset(
        {"repo", "repository", "project", "src", "source", "app", "code", "workspace"}
    )
    display_name = (
        project_name
        if project_name and project_name.lower() not in _GENERIC_SLUGS
        else (
            analysis.root.name
            if analysis.root.name.lower() not in _GENERIC_SLUGS
            else "This project"
        )
    )

    if enhanced_summary:
        # LLM-generated prose: use as-is (already plain English, no heading).
        parts.append(enhanced_summary)
    elif analysis.purpose_summary:
        # Strip any leading project-name duplication the scanner may have baked in.
        purpose = analysis.purpose_summary
        if project_name and purpose.lower().startswith(project_name.lower()):
            purpose = purpose[len(project_name) :].lstrip(" :—-")
        parts.append(purpose)
    else:
        parts.append(f"{display_name} is a code repository.")

    # Append a brief integration hint if present, as a second sentence.
    if analysis.external_integrations:
        integ = ", ".join(analysis.external_integrations[:4])
        parts.append(f"It integrates with {integ}.")

    # Append language flavour as third sentence.
    if analysis.language_stats:
        primary = max(analysis.language_stats, key=lambda k: analysis.language_stats[k])
        total_files = sum(analysis.language_stats.values())
        parts.append(f"The codebase is primarily {primary} ({total_files} source files tracked).")
    parts.append("")

    # ── Architecture ──────────────────────────────────────────────────────
    parts.append("## Architecture")
    parts.append("")
    # Strip any pre-existing fence markers the diagram might carry — the
    # diagram field should always be raw Mermaid, but be defensive.
    raw_diagram = analysis.diagram
    if raw_diagram.startswith("```"):
        raw_diagram = re.sub(r"^```[a-z]*\n?", "", raw_diagram).rstrip("`").rstrip()
    parts.append("```mermaid")
    parts.append(raw_diagram)
    parts.append("```")
    parts.append("")

    # ── Key Files & Responsibilities ──────────────────────────────────────
    parts.append("## Key Files & Responsibilities")
    parts.append("")
    parts.append("| File | Layer | What It Does |")
    parts.append("|------|-------|--------------|")
    _LAYER_LABELS: dict[str, str] = {
        "entry": "Entry / UI",
        "core": "Core / Agent Logic",
        "ai": "AI / LLM Layer",
        "integration": "Integrations & Clients",
        "data": "Data & Storage",
        "other": "Other",
    }
    files_shown = 0
    for fi in analysis.key_files:
        # Skip test files and bare __init__ stubs.
        if any(p.startswith("test") for p in fi.path.split("/")):
            continue
        if fi.path == "__init__.py":
            continue
        layer = _LAYER_LABELS.get(fi.layer, fi.layer.capitalize())
        purpose = fi.purpose.replace("|", "\\|")
        parts.append(f"| `{fi.path}` | {layer} | {purpose} |")
        files_shown += 1
    # If key_files is empty fall back to modules_info.
    if not files_shown:
        for mi in analysis.modules_info:
            if mi.name.lower() in ("tests", "test"):
                continue
            layer = _LAYER_LABELS.get(mi.group, mi.group.capitalize())
            purpose = mi.purpose.replace("|", "\\|")
            parts.append(f"| `{mi.path}` | {layer} | {purpose} |")
    parts.append("")

    # ── Tech Stack & Integrations ─────────────────────────────────────────
    parts.append("## Tech Stack & Integrations")
    parts.append("")
    all_imports = {imp for mi in analysis.modules_info for imp in mi.imports}
    _FRAMEWORK_MAP = {
        "fastapi": "FastAPI",
        "flask": "Flask",
        "django": "Django",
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
        "transformers": "HuggingFace Transformers",
        "sklearn": "scikit-learn",
        "pandas": "pandas",
        "numpy": "NumPy",
        "boto3": "AWS SDK (boto3)",
        "openai": "OpenAI API",
        "anthropic": "Anthropic API",
        "redis": "Redis",
        "pymongo": "MongoDB (PyMongo)",
        "psycopg2": "PostgreSQL (psycopg2)",
        "stripe": "Stripe",
        "twilio": "Twilio",
        "sendgrid": "SendGrid",
        "jinja2": "Jinja2",
        "aiohttp": "aiohttp",
    }
    # Collect all items, deduplicating case-insensitively (matching on the
    # leading token so "Typer" and "Typer CLI" don't both appear).
    seen_tech: set[str] = set()
    tech_items: list[str] = []

    for pkg, label in sorted(_FRAMEWORK_MAP.items()):
        if pkg in all_imports and label.lower() not in seen_tech:
            tech_items.append(label)
            seen_tech.add(label.lower())
            seen_tech.add(label.split()[0].lower())

    for svc in analysis.external_integrations:
        first_token = svc.split()[0].lower()
        if svc.lower() not in seen_tech and first_token not in seen_tech:
            tech_items.append(svc)
            seen_tech.add(svc.lower())
            seen_tech.add(first_token)

    if tech_items:
        for item in sorted(tech_items):
            parts.append(f"- {item}")
    elif analysis.language_stats:
        primary = max(analysis.language_stats, key=lambda k: analysis.language_stats[k])
        parts.append(f"- {primary} (primary language)")
    parts.append("")

    # ── Quickstart ────────────────────────────────────────────────────────
    parts.append("## Quickstart")
    parts.append("")
    if analysis.manifests:
        if "pyproject.toml" in analysis.manifests or "setup.py" in analysis.manifests:
            parts.append("```bash")
            parts.append("pip install -e .")
            if analysis.run_instructions:
                for instr in analysis.run_instructions[:3]:
                    # Strip backtick wrapping if present
                    cmd = instr.strip().lstrip("`").split("`")[0]
                    parts.append(cmd)
            elif analysis.entry_points:
                parts.append(f"python {analysis.entry_points[0]}")
            parts.append("```")
        elif "package.json" in analysis.manifests:
            parts.append("```bash")
            parts.append("npm install")
            parts.append("npm start")
            parts.append("```")
    elif analysis.entry_points:
        parts.append("```bash")
        parts.append(f"python {analysis.entry_points[0]}")
        parts.append("```")
    else:
        parts.append("_See the project documentation for setup instructions._")
    parts.append("")

    # ── Latest Merge Update ───────────────────────────────────────────────
    parts.append("## Latest Merge Update")
    parts.append("")
    if analysis.changed_files:
        parts.append(f"The most recent merge touched {len(analysis.changed_files)} file(s):")
        parts.append("")
        for f in analysis.changed_files[:8]:
            parts.append(f"- `{f}`")
        if len(analysis.changed_files) > 8:
            parts.append(f"- _…and {len(analysis.changed_files) - 8} more_")
    else:
        parts.append("_No merge commit found, or no files changed in the latest merge._")
    parts.append("")

    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


@_root_app.command()
def scan(
    repo_path: Path = typer.Argument(
        ...,
        help="Path to the Git repository to scan.",
        exists=True,
        file_okay=False,
        dir_okay=True,
        resolve_path=True,
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Print the generated content without writing to disk.",
    ),
    write: bool = typer.Option(
        False,
        "--write",
        "-w",
        help="Write updated README.md without asking for confirmation.",
    ),
    yes: bool = typer.Option(
        False,
        "--yes",
        "-y",
        help="Alias for --write; write without confirmation prompt.",
    ),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Enable verbose logging."),
    llm_provider: str = typer.Option(
        "none",
        "--llm-provider",
        help=(
            "LLM provider for the Living Architecture Agent: "
            "none (default), groq, openrouter, or gemini."
        ),
    ),
    api_key: str = typer.Option(
        "",
        "--api-key",
        help=(
            "API key for the chosen LLM provider.  Falls back to the relevant "
            "environment variable (GROQ_API_KEY / OPENROUTER_API_KEY / GEMINI_API_KEY) "
            "when not supplied."
        ),
    ),
) -> None:
    """Scan a Git repository and update its README.md with a Mermaid diagram.

    By default the command prints a diff of what would change and prompts
    for confirmation.  Use ``--write`` / ``--yes`` to skip the prompt, or
    ``--dry-run`` to preview without writing.

    Optionally pass ``--llm-provider`` to enhance the Overview section with a
    "Living Architecture Agent" prompt.  Falls back to deterministic output
    when no key is available or the provider fails.
    """
    if verbose:
        logging.basicConfig(level=logging.DEBUG)
    else:
        logging.basicConfig(level=logging.WARNING)

    # --- Scan ---
    try:
        typer.echo(f"🔍 Scanning {repo_path} …")
        analysis = scan_repo(repo_path)
    except ValueError as exc:
        typer.secho(f"Error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc

    # --- Optional LLM enrichment ---
    enhanced_summary = ""
    if llm_provider and llm_provider != "none":
        typer.echo(f"🤖 Enhancing with {llm_provider} …")
        enhanced_summary = enrich_with_llm(analysis, provider=llm_provider, api_key=api_key)
        if not enhanced_summary:
            typer.secho(
                "⚠️  LLM enrichment skipped (no key or provider error) — "
                "using deterministic fallback.",
                fg=typer.colors.YELLOW,
            )

    new_content = _build_readme_section(analysis, enhanced_summary=enhanced_summary)

    if dry_run:
        typer.echo("\n--- Dry run: generated content ---\n")
        typer.echo(new_content)
        typer.echo("\n--- End of dry run ---")
        raise typer.Exit(code=0)

    # --- Patch README ---
    readme_path = repo_path / "README.md"
    if not readme_path.exists():
        # Create a minimal README so patch_readme can work.
        readme_path.write_text(f"# {repo_path.name}\n", encoding="utf-8")
        typer.secho("Created README.md (did not exist).", fg=typer.colors.YELLOW)

    try:
        result = patch_readme(readme_path, new_content)
    except ValueError as exc:
        typer.secho(f"Error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc

    if not result.changed:
        typer.secho("✅ README.md is already up-to-date.", fg=typer.colors.GREEN)
        raise typer.Exit(code=0)

    # --- Show diff ---
    _print_diff(result.original, result.patched)

    # --- Confirm ---
    should_write = write or yes
    if not should_write:
        should_write = typer.confirm("\nWrite changes to README.md?", default=True)

    if should_write:
        readme_path.write_text(result.patched, encoding="utf-8")
        typer.secho("✅ README.md updated.", fg=typer.colors.GREEN)
        raise typer.Exit(code=0)
    else:
        typer.secho("Aborted — no changes written.", fg=typer.colors.YELLOW)
        raise typer.Exit(code=1)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _print_diff(original: str, patched: str) -> None:
    """Print a simplified diff of the README changes.

    Args:
        original: Original README content.
        patched: Patched README content.
    """
    orig_lines = original.splitlines()
    new_lines = patched.splitlines()

    added = set(new_lines) - set(orig_lines)
    removed = set(orig_lines) - set(new_lines)

    typer.echo("\n--- Changes to README.md ---")
    for line in orig_lines:
        if line in removed:
            typer.secho(f"- {line}", fg=typer.colors.RED)
    for line in new_lines:
        if line in added:
            typer.secho(f"+ {line}", fg=typer.colors.GREEN)
    typer.echo("---\n")


@_root_app.command()
def serve(
    port: int = typer.Option(8000, "--port", "-p", help="TCP port to listen on."),
    host: str = typer.Option("127.0.0.1", "--host", help="Bind address."),
    reload: bool = typer.Option(
        False,
        "--reload",
        help="Enable auto-reload on code changes (development only).",
    ),
) -> None:
    """Start the GitGazer web UI on http://<host>:<port>/.

    Opens a FastAPI server with a Mermaid.js-powered architecture visualiser
    for public GitHub repositories.  Pass ``--reload`` during development.
    """
    try:
        import uvicorn
    except ImportError as exc:  # pragma: no cover
        typer.secho("uvicorn is required: pip install uvicorn", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc

    typer.secho(
        f"🕸️  GitGazer web UI → http://{host}:{port}/",
        fg=typer.colors.BRIGHT_CYAN,
    )
    uvicorn.run(
        "gitgazer.web:create_app",
        factory=True,
        host=host,
        port=port,
        reload=reload,
        log_level="info",
    )


@_root_app.command()
def version() -> None:
    """Print the installed GitGazer version and exit."""
    from gitgazer import __version__

    typer.echo(f"gitgazer {__version__}")
