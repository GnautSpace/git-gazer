"""FastAPI web application for GitGazer.

Exposes a single-page UI (Jinja2 template with Tailwind + Mermaid.js from CDN)
that accepts a public GitHub repository URL, shallow-clones it into a
temporary directory, runs the same analysis pipeline as ``gitgazer scan``,
optionally enhances the summary with a Living Architecture Agent LLM prompt,
and returns the diagram / summary / module breakdown as JSON.

Security contract
-----------------
* ``github_token`` and ``api_key`` fields are accepted but **never** logged,
  echoed in error responses, or persisted anywhere.
* The token is passed to ``git clone`` via a credential-helper env var so it
  never appears in process arguments visible to ``ps``.
"""

from __future__ import annotations

import base64
import logging
import os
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

from gitgazer.llm_agent import enrich_with_llm
from gitgazer.mermaid import sanitize_mermaid
from gitgazer.scanner import extract_deep_code_context, scan_repo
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


# ---------------------------------------------------------------------------
# Request / response models
# ---------------------------------------------------------------------------


class AnalyseRequest(BaseModel):
    """Request body for ``POST /analyse``."""

    url: str = Field(..., description="GitHub repository URL to analyse.")
    github_token: str = Field(
        default="",
        description=(
            "Optional read-only GitHub personal access token.  Enables access "
            "to private repositories and raises the API rate limit.  Never "
            "logged or echoed."
        ),
    )
    llm_provider: str = Field(
        default="none",
        description=(
            "Optional LLM provider for the Living Architecture Agent: "
            "'none' (deterministic fallback), 'groq', 'openrouter', or 'gemini'."
        ),
    )
    api_key: str = Field(
        default="",
        description=(
            "Optional API key for the chosen LLM provider.  Falls back to the "
            "relevant environment variable (GROQ_API_KEY, OPENROUTER_API_KEY, "
            "GEMINI_API_KEY) when empty.  Never logged or echoed."
        ),
    )


class AnalyseResponse(BaseModel):
    """Response body for ``POST /analyse``."""

    repo_name: str = Field(..., description="Owner/repo identifier.")
    project_name: str = Field(default="", description="Canonical project name from manifests.")
    summary: str = Field(..., description="Plain-text architectural summary.")
    enhanced_summary: str = Field(
        default="",
        description=(
            "LLM-enhanced architectural overview prose.  Empty string when no "
            "provider is configured or the provider call failed."
        ),
    )
    diagram: str = Field(..., description="Validated Mermaid flowchart source.")
    modules: list[str] = Field(..., description="Detected top-level modules.")
    entry_points: list[str] = Field(..., description="Detected entry-point files.")
    languages: dict[str, int] = Field(..., description="Language → file count.")
    changed_files: list[str] = Field(..., description="Files changed in latest merge.")
    key_files: list[dict[str, str]] = Field(
        default_factory=list,
        description="Key source files with layer and purpose.",
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _validate_github_url(url: str) -> tuple[str, str]:
    """Validate a GitHub repository URL and return the normalised form.

    Args:
        url: Raw URL submitted by the user.

    Returns:
        ``(normalised_url, owner/repo)`` tuple.

    Raises:
        HTTPException: 422 when the URL is not a valid GitHub repo URL.
    """
    normalised = url.strip().removesuffix(".git")
    match = _GITHUB_URL_RE.match(normalised)
    if not match:
        raise HTTPException(
            status_code=422,
            detail=(
                "Please provide a valid GitHub repository URL, e.g. "
                "https://github.com/octocat/Hello-World"
            ),
        )
    owner, repo = match.group("owner"), match.group("repo")
    return f"https://github.com/{owner}/{repo}", f"{owner}/{repo}"


def _clone_repo(url: str, dest: Path, github_token: str = "") -> None:
    """Shallow-clone *url* into *dest*, optionally authenticating with *github_token*.

    The token is passed via ``GIT_CONFIG_COUNT`` / ``http.extraHeader`` as an
    ``Authorization: Basic`` header (base64 of ``x-access-token:<token>``).
    This is the scheme GitHub's git endpoint accepts and means the raw token
    never appears in process arguments or in the clone URL, so special
    characters cannot cause URL/port-parsing errors.

    Args:
        url: HTTPS URL of the repository to clone.
        dest: Destination directory (must not exist yet).
        github_token: Optional GitHub PAT.  Leading/trailing whitespace is
            stripped automatically.  Empty string means anonymous.

    Raises:
        HTTPException: 400 on clone failure; 504 on timeout; 500 on missing git.
    """
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"

    # Normalise the token once so the same value is used for both injection
    # and scrubbing.
    token = github_token.strip() if github_token else ""

    if token:
        # GitHub's git-over-HTTPS accepts Basic auth where the credential is
        # base64("x-access-token:<PAT>").  Using extraHeader keeps the token
        # out of the clone URL and out of /proc/<pid>/cmdline.
        basic_creds = base64.b64encode(f"x-access-token:{token}".encode()).decode("ascii")
        env["GIT_CONFIG_COUNT"] = "1"
        env["GIT_CONFIG_KEY_0"] = "http.extraHeader"
        env["GIT_CONFIG_VALUE_0"] = f"Authorization: Basic {basic_creds}"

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
            env=env,
        )
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(
            status_code=504,
            detail=f"Clone exceeded {_CLONE_TIMEOUT_SECONDS}s timeout.",
        ) from exc
    except subprocess.CalledProcessError as exc:
        stderr = (exc.stderr or "").strip()
        # Scrub the raw token from any error output before surfacing it.
        if token:
            stderr = stderr.replace(token, "***")
        logger.warning("Clone failed for %s", url)
        raise HTTPException(
            status_code=400,
            detail=(
                f"Could not clone {url}. Is the repository accessible? ({stderr or 'clone failed'})"
            ),
        ) from exc
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=500,
            detail="git executable not found on the server.",
        ) from exc


def _analyse_remote_repo(
    url: str,
    repo_name: str,
    github_token: str = "",
    llm_provider: str = "none",
    api_key: str = "",
) -> AnalyseResponse:
    """Clone *url* into a temp dir, scan it, optionally enrich with LLM, and clean up.

    The temporary directory is kept alive until after :func:`enrich_with_llm`
    returns so that the analysis object (whose ``root`` points into the temp
    dir) is valid throughout the enrichment step.

    Args:
        url: Normalised GitHub URL.
        repo_name: ``owner/repo`` display name.
        github_token: Optional GitHub PAT (never logged or included in errors).
        llm_provider: LLM provider name or ``'none'``.
        api_key: Optional explicit API key for the LLM provider.

    Returns:
        Fully populated :class:`AnalyseResponse`.

    Raises:
        HTTPException: Propagated from clone / scan failures.
    """
    tmpdir = Path(tempfile.mkdtemp(prefix="gitgazer-"))
    analysis = None
    enhanced: str = ""
    try:
        _clone_repo(url, tmpdir / "repo", github_token=github_token)
        analysis = scan_repo(tmpdir / "repo")

        # Collect deep code context while the cloned repo is still on disk.
        # This gives the LLM actual source, manifests, CI workflows, and env vars.
        code_context: str = ""
        if llm_provider != "none":
            from gitgazer.scanner import _walk_repo

            all_files, _, _, _ = _walk_repo(tmpdir / "repo")
            code_context = extract_deep_code_context(tmpdir / "repo", all_files)

        # Optional LLM enrichment — always falls back cleanly.
        # Runs before cleanup so analysis.root is still valid (though enrich
        # only uses the in-memory analysis object).
        enhanced = enrich_with_llm(
            analysis, provider=llm_provider, api_key=api_key, code_context=code_context
        )
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    # At this point, both analysis and enhanced are defined (any exception
    # above would have been re-raised before we reach here).
    assert analysis is not None  # guaranteed by the try/except structure above

    return AnalyseResponse(
        repo_name=repo_name,
        project_name=analysis.project_name,
        summary=analysis.summary,
        enhanced_summary=enhanced,
        diagram=sanitize_mermaid(analysis.diagram),
        modules=analysis.modules,
        entry_points=[str(p) for p in analysis.entry_points],
        languages=analysis.language_stats,
        changed_files=analysis.changed_files,
        key_files=[
            {
                "path": fi.path,
                "module": fi.module,
                "layer": fi.layer,
                "purpose": fi.purpose,
            }
            for fi in analysis.key_files
        ],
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
        * ``POST /analyse`` — clone + scan a GitHub repository.
        * ``GET /healthz`` — liveness probe.

    Returns:
        A configured :class:`fastapi.FastAPI` instance.
    """
    app = FastAPI(
        title="GitGazer",
        description="Analyse a GitHub repository and render its architecture.",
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
        summary="Analyse a GitHub repository",
    )
    async def analyse(request: AnalyseRequest) -> AnalyseResponse:
        """Clone, scan, and return the architecture of a GitHub repository.

        The repository is shallow-cloned into a temporary directory that is
        always removed afterwards; nothing is written to disk permanently.
        ``github_token`` and ``api_key`` are never logged or echoed.
        """
        url, repo_name = _validate_github_url(request.url)
        return _analyse_remote_repo(
            url,
            repo_name,
            github_token=request.github_token,
            llm_provider=request.llm_provider,
            api_key=request.api_key,
        )

    return app
