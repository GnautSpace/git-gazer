"""Command-line interface for GitGazer.

Exposes:
    gitgazer scan <path>  — scan a repository and optionally write README.md
"""

from __future__ import annotations

import logging
from pathlib import Path

import typer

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
        visible = [e for e in entries if not e.name.startswith(".") and e.name not in _SKIP_DIRS]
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


def _build_readme_section(analysis: RepoAnalysis) -> str:
    """Compose the full content block to inject between the GitGazer markers.

    Args:
        analysis: Completed repository analysis.

    Returns:
        Multi-line string to place between the markers (no marker lines included).
    """
    folder_tree = _build_folder_tree(analysis.root)

    parts: list[str] = [
        "## Overview",
        "",
        analysis.summary,
        "",
        "## Folder Structure",
        "",
        folder_tree,
        "",
        "## Architecture Diagram",
        "",
        "```mermaid",
        analysis.diagram,
        "```",
        "",
    ]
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
) -> None:
    """Scan a Git repository and update its README.md with a Mermaid diagram.

    By default the command prints a diff of what would change and prompts
    for confirmation.  Use ``--write`` / ``--yes`` to skip the prompt, or
    ``--dry-run`` to preview without writing.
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

    new_content = _build_readme_section(analysis)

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
    except ImportError:  # pragma: no cover
        typer.secho("uvicorn is required: pip install uvicorn", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2)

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
