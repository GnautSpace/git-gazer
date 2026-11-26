"""FastAPI web application for GitGazer.

Exposes a single-page UI (Jinja2 template with Tailwind + Mermaid.js from CDN)
that accepts a public GitHub repository URL, shallow-clones it into a
temporary directory, runs the same analysis pipeline as ``gitgazer scan``,
and returns the diagram / summary / module breakdown as JSON.
"""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from typing_extensions import deprecated  # noqa: F401  (re-exported for typing)

from gitgazer.scanner import scan_repo
from gitgazer.server.render import render_index

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

#: Regex for a valid public GitHub repository URL.
_GITHUB_URL_RE: re.Pattern[str] = re.compile(
    r"^https?://(?:www\.)?github\.com/(?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+)/?$"
)

#: Maximum time allowed for the shallow clone, in seconds.
_CLONE_TIMEOUT_SECONDS: int = 60

_TEMPLATE_DIR: Path = Path(__file__).parent / "server" / "templates"


# ---------------------------------------------------------------------------
# Request / response models
# ---------------------------------------------------------------------------


class AnalyseRequest(BaseModel):
    """Request body for ``POST /analyse``."""

    url: str = Field(..., description="Public GitHub repository URL to analyse.")


class AnalyseResponse(BaseModel):
    """Response body for ``POST /analyse``."""

    repo_name: str = Field(..., description="Owner/repo identifier.")
    summary: str = Field(..., description="Plain-text architectural summary.")
    diagram: str = Field(..., description="Validated Mermaid flowchart source.")
    modules: list[str] = Field(..., description="Detected top-level modules.")
    entry_points: list[str] = Field(..., description="Detected entry-point files.")
    languages: dict[str, int] = Field(..., description="Language → file count.")
    changed_files: list[str] = Field(..., description="Files changed in latest merge.")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _validate_github_url(url: str) -> str:
    """Validate a GitHub repository URL and return the normalised form.

    Args:
        url: Raw URL submitted by the user.

    Returns:
        Normalised ``https://github.com/<owner>/<repo>`` URL (``.git``
        suffix stripped).

    Raises:
        HTTPException: 422 when the URL is not a valid public GitHub repo URL.
    """
    normalised = url.strip().removesuffix(".git")
    match = _GITHUB_URL_RE.match(normalised)
    if not match:
        raise HTTPException(
            status_code=422,
            detail=(
                "Please provide a valid public GitHub repository URL, e.g. "
                "https://github.com/octocat/Hello-World"
            ),
        )
    owner, repo = match.group("owner"), match.group("repo")
    return f"https://github.com/{owner}/{repo}", f"{owner}/{repo}"


def _clone_repo(url: str, dest: Path) -> None:
    """Shallow-clone *url* into *dest*, raising on failure or timeout.

    Args:
        url: HTTPS URL of the repository to clone.
        dest: Destination directory (must not exist yet).

    Raises:
        HTTPException: 400 when the clone fails; 504 when it times out.
    """
    try:
        subprocess.run(
            [
                "git",
                "clone",
                "--depth",
                "1",
                "--single-branch",
                "--quiet",
                url,
                str(dest),
            ],
            capture_output=True,
            text=True,
            timeout=_CLONE_TIMEOUT_SECONDS,
            check=True,
        )
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(
            status_code=504,
            detail=f"Clone exceeded {_CLONE_TIMEOUT_SECONDS}s timeout.",
        ) from exc
    except subprocess.CalledProcessError as exc:
        stderr = (exc.stderr or "").strip()
        logger.warning("Clone failed for %s: %s", url, stderr)
        raise HTTPException(
            status_code=400,
            detail=(
                f"Could not clone {url}. Is the repository public? "
                f"({stderr or 'clone failed'})"
            ),
        ) from exc
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=500,
            detail="git executable not found on the server.",
        ) from exc


def _analyse_remote_repo(url: str, repo_name: str) -> AnalyseResponse:
    """Clone *url* into a temp dir, scan it, and clean up.

    Args:
        url: Normalised GitHub URL.
        repo_name: ``owner/repo`` display name.

    Returns:
        Fully populated :class:`AnalyseResponse`.

    Raises:
        HTTPException: Propagated from clone / scan failures.
    """
    tmpdir = Path(tempfile.mkdtemp(prefix="gitgazer-"))
    try:
        _clone_repo(url, tmpdir / "repo")
        analysis = scan_repo(tmpdir / "repo")
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    return AnalyseResponse(
        repo_name=repo_name,
        summary=analysis.summary,
        diagram=analysis.diagram,
        modules=analysis.modules,
        entry_points=[str(p) for p in analysis.entry_points],
        languages=analysis.language_stats,
        changed_files=analysis.changed_files,
    )


# ---------------------------------------------------------------------------
# Application factory
# ---------------------------------------------------------------------------


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Log startup/shutdown of the web app."""
    logger.info("GitGazer web app starting.")
    yield
    logger.info("GitGazer web app shutting down.")


def create_app() -> FastAPI:
    """Build and return the GitGazer FastAPI application.

    Routes:
        * ``GET /`` — the single-page UI (Jinja2 template).
        * ``POST /analyse`` — clone + scan a public GitHub repository.
        * ``GET /healthz`` — liveness probe.

    Returns:
        A configured :class:`fastapi.FastAPI` instance.
    """
    app = FastAPI(
        title="GitGazer",
        description="Analyse a public GitHub repository and render its architecture.",
        version="0.1.0",
        lifespan=_lifespan,
    )

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    async def index() -> HTMLResponse:
        """Serve the single-page analysis UI."""
        return HTMLResponse(render_index())

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, str]:
        """Liveness probe."""
        return {"status": "ok"}

    @app.post(
        "/analyse",
        response_model=AnalyseResponse,
        summary="Analyse a public GitHub repository",
    )
    async def analyse(request: AnalyseRequest) -> AnalyseResponse:
        """Clone, scan, and return the architecture of a public GitHub repo.

        The repository is shallow-cloned into a temporary directory that is
        always removed afterwards; nothing is written to disk permanently.
        """
        url, repo_name = _validate_github_url(request.url)
        return _analyse_remote_repo(url, repo_name)

    return app
