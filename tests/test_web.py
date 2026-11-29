"""Tests for gitgazer.web — FastAPI application routes and helpers."""

from __future__ import annotations

import shutil
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from gitgazer.web import _validate_github_url, create_app

# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def client() -> TestClient:
    """Return a synchronous TestClient wrapping the FastAPI app."""
    return TestClient(create_app())


def _make_fake_repo(tmp_path: Path) -> Path:
    """Create a minimal fake git repo under ``tmp_path/repo`` and return it."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".git").mkdir()
    (repo / "mypkg").mkdir()
    (repo / "mypkg" / "__init__.py").write_text("", encoding="utf-8")
    return repo


def _post_analysed(tmp_path: Path, client: TestClient) -> dict:
    """POST /analyse with a mocked clone that copies in a fake repo.

    Returns the JSON response body.
    """
    fake_repo = _make_fake_repo(tmp_path)

    def fake_clone(url: str, dest: Path, github_token: str = "") -> None:
        shutil.copytree(fake_repo, dest)

    with (
        patch("gitgazer.web._clone_repo", side_effect=fake_clone),
        patch("subprocess.run") as mock_run,
    ):
        mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
        resp = client.post("/analyse", json={"url": "https://github.com/owner/repo"})

    assert resp.status_code == 200
    return resp.json()


# ---------------------------------------------------------------------------
# GET / — index page
# ---------------------------------------------------------------------------


class TestIndex:
    def test_returns_200(self, client: TestClient) -> None:
        resp = client.get("/")
        assert resp.status_code == 200

    def test_content_type_html(self, client: TestClient) -> None:
        resp = client.get("/")
        assert "text/html" in resp.headers["content-type"]

    def test_contains_mermaid_cdn(self, client: TestClient) -> None:
        resp = client.get("/")
        assert "mermaid" in resp.text.lower()

    def test_contains_tailwind_cdn(self, client: TestClient) -> None:
        resp = client.get("/")
        assert "tailwindcss" in resp.text.lower()

    def test_contains_gitgazer_branding(self, client: TestClient) -> None:
        resp = client.get("/")
        assert "GitGazer" in resp.text


# ---------------------------------------------------------------------------
# GET /healthz
# ---------------------------------------------------------------------------


def test_healthz(client: TestClient) -> None:
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


# ---------------------------------------------------------------------------
# _validate_github_url helper
# ---------------------------------------------------------------------------


class TestValidateGithubUrl:
    @pytest.mark.parametrize(
        "url,expected_name",
        [
            ("https://github.com/octocat/Hello-World", "octocat/Hello-World"),
            ("https://github.com/owner/repo/", "owner/repo"),
            ("https://github.com/owner/repo.git", "owner/repo"),
            ("http://github.com/owner/repo", "owner/repo"),
            ("https://www.github.com/owner/repo", "owner/repo"),
        ],
    )
    def test_valid_urls(self, url: str, expected_name: str) -> None:
        _, name = _validate_github_url(url)
        assert name == expected_name

    @pytest.mark.parametrize(
        "bad_url",
        [
            "https://gitlab.com/owner/repo",
            "https://github.com/owner",
            "not-a-url",
            "",
            "ftp://github.com/owner/repo",
        ],
    )
    def test_invalid_urls_raise_422(self, bad_url: str) -> None:
        with pytest.raises(HTTPException) as exc_info:
            _validate_github_url(bad_url)
        assert exc_info.value.status_code == 422


# ---------------------------------------------------------------------------
# POST /analyse — mocked
# ---------------------------------------------------------------------------


class TestAnalyse:
    def test_invalid_url_returns_422(self, client: TestClient) -> None:
        resp = client.post("/analyse", json={"url": "https://gitlab.com/x/y"})
        assert resp.status_code == 422

    def test_missing_url_field_returns_422(self, client: TestClient) -> None:
        resp = client.post("/analyse", json={})
        assert resp.status_code == 422

    def test_clone_failure_returns_400(self, client: TestClient) -> None:
        with patch("gitgazer.web._clone_repo") as mock_clone:
            mock_clone.side_effect = HTTPException(status_code=400, detail="clone failed")
            resp = client.post("/analyse", json={"url": "https://github.com/owner/repo"})
        assert resp.status_code == 400

    def test_successful_analysis_returns_200(self, client: TestClient, tmp_path: Path) -> None:
        data = _post_analysed(tmp_path, client)

        assert "diagram" in data
        assert "summary" in data
        assert "modules" in data
        assert isinstance(data["modules"], list)
        assert isinstance(data["languages"], dict)
        assert "mypkg" in data["modules"]

    def test_response_includes_repo_name(self, client: TestClient, tmp_path: Path) -> None:
        data = _post_analysed(tmp_path, client)
        assert data["repo_name"] == "owner/repo"

    def test_diagram_is_valid_mermaid(self, client: TestClient, tmp_path: Path) -> None:
        from gitgazer.mermaid import validate_mermaid

        data = _post_analysed(tmp_path, client)
        validate_mermaid(data["diagram"])  # must not raise

    def test_diagram_uses_flowchart_lr(self, client: TestClient, tmp_path: Path) -> None:
        data = _post_analysed(tmp_path, client)
        assert data["diagram"].startswith("flowchart LR")

    def test_timeout_returns_504(self, client: TestClient) -> None:
        with patch("gitgazer.web._clone_repo") as mock_clone:
            mock_clone.side_effect = HTTPException(status_code=504, detail="timeout")
            resp = client.post("/analyse", json={"url": "https://github.com/owner/repo"})
        assert resp.status_code == 504

    def test_temp_dir_cleaned_after_scan(
        self, client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The temp clone directory must be removed after the scan."""
        fake_repo = _make_fake_repo(tmp_path)
        created_dirs: list[Path] = []

        real_mkdtemp = __import__("tempfile").mkdtemp

        def tracking_mkdtemp(*args: object, **kwargs: object) -> str:
            path = real_mkdtemp(*args, **kwargs)  # type: ignore[arg-type]
            created_dirs.append(Path(path))
            return path

        def fake_clone(url: str, dest: Path, github_token: str = "") -> None:
            shutil.copytree(fake_repo, dest)

        monkeypatch.setattr("tempfile.mkdtemp", tracking_mkdtemp)

        with (
            patch("gitgazer.web._clone_repo", side_effect=fake_clone),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
            resp = client.post("/analyse", json={"url": "https://github.com/owner/repo"})

        assert resp.status_code == 200
        assert created_dirs, "mkdtemp was never called"
        for d in created_dirs:
            assert not d.exists(), f"Temp dir {d} was not cleaned up"


# ---------------------------------------------------------------------------
# render_index
# ---------------------------------------------------------------------------


def test_render_index_returns_string() -> None:
    from gitgazer.server.render import render_index

    html = render_index()
    assert isinstance(html, str)
    assert html.strip().startswith("<!DOCTYPE html>")


def test_render_index_no_template_artifacts() -> None:
    from gitgazer.server.render import render_index

    html = render_index()
    assert "{{" not in html
    assert "{%" not in html


def test_render_index_has_analyse_endpoint() -> None:
    from gitgazer.server.render import render_index

    html = render_index()
    assert "/analyse" in html
    assert "copyReadme" in html


# ---------------------------------------------------------------------------
# README section — JavaScript output validation (Python-side checks)
# ---------------------------------------------------------------------------


class TestBuildReadmeSectionJS:
    """Verify structural properties of buildReadmeSection output via the web API."""

    def test_response_includes_key_files(self, client: TestClient, tmp_path: Path) -> None:
        """POST /analyse response must include a key_files list."""
        data = _post_analysed(tmp_path, client)
        assert "key_files" in data
        assert isinstance(data["key_files"], list)

    def test_key_files_entries_have_required_fields(
        self, client: TestClient, tmp_path: Path
    ) -> None:
        data = _post_analysed(tmp_path, client)
        for fi in data["key_files"]:
            assert "path" in fi
            assert "layer" in fi
            assert "purpose" in fi

    def test_diagram_contains_classdefs(self, client: TestClient, tmp_path: Path) -> None:
        """The returned Mermaid diagram must contain at least one classDef."""
        data = _post_analysed(tmp_path, client)
        assert "classDef" in data["diagram"]

    def test_render_index_contains_all_readme_section_headers(self, client: TestClient) -> None:
        """The page source must reference each section header the JS emits."""
        resp = client.get("/")
        html = resp.text
        for section in ("Overview", "Architecture", "Key Files", "Tech Stack", "Quickstart"):
            assert section in html, f"Section header '{section}' missing from rendered page"


# ---------------------------------------------------------------------------
# GitHub token & LLM enrichment
# ---------------------------------------------------------------------------


class TestGitHubTokenAndLLM:
    """Tests for the optional github_token and LLM enrichment fields."""

    def test_response_includes_enhanced_summary_field(
        self, client: TestClient, tmp_path: Path
    ) -> None:
        """The /analyse response must always include an enhanced_summary field."""
        data = _post_analysed(tmp_path, client)
        assert "enhanced_summary" in data
        # With no provider, enhanced_summary should be empty string.
        assert data["enhanced_summary"] == ""

    def test_response_includes_project_name_field(self, client: TestClient, tmp_path: Path) -> None:
        """The /analyse response must include a project_name field."""
        data = _post_analysed(tmp_path, client)
        assert "project_name" in data
        assert isinstance(data["project_name"], str)

    def test_github_token_accepted_in_request(self, client: TestClient) -> None:
        """Requests with a github_token field must be accepted (not rejected as 422)."""
        with patch("gitgazer.web._clone_repo") as mock_clone:
            mock_clone.side_effect = HTTPException(status_code=400, detail="clone failed")
            resp = client.post(
                "/analyse",
                json={
                    "url": "https://github.com/owner/repo",
                    "github_token": "ghp_fake_token",
                },
            )
        # 400 (clone failed) is acceptable — the request was not rejected as 422.
        assert resp.status_code == 400

    def test_llm_provider_none_returns_empty_enhanced(
        self, client: TestClient, tmp_path: Path
    ) -> None:
        """When llm_provider is 'none', enhanced_summary must be empty."""
        data = _post_analysed(tmp_path, client)
        assert data["enhanced_summary"] == ""

    def test_llm_enrichment_called_when_provider_set(
        self, client: TestClient, tmp_path: Path
    ) -> None:
        """When a provider is set and enrichment returns prose, it appears in the response."""
        fake_repo = _make_fake_repo(tmp_path)

        def fake_clone(url: str, dest: Path, github_token: str = "") -> None:
            shutil.copytree(fake_repo, dest)

        with (
            patch("gitgazer.web._clone_repo", side_effect=fake_clone),
            patch("gitgazer.web.enrich_with_llm", return_value="LLM-generated overview."),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
            resp = client.post(
                "/analyse",
                json={
                    "url": "https://github.com/owner/repo",
                    "llm_provider": "groq",
                    "api_key": "sk-fake",
                },
            )

        assert resp.status_code == 200
        data = resp.json()
        assert data["enhanced_summary"] == "LLM-generated overview."

    def test_llm_failure_falls_back_gracefully(self, client: TestClient, tmp_path: Path) -> None:
        """When LLM enrichment fails, the request still succeeds with empty enhanced_summary."""
        fake_repo = _make_fake_repo(tmp_path)

        def fake_clone(url: str, dest: Path, github_token: str = "") -> None:
            shutil.copytree(fake_repo, dest)

        with (
            patch("gitgazer.web._clone_repo", side_effect=fake_clone),
            patch("gitgazer.web.enrich_with_llm", return_value=""),  # simulates failure/fallback
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
            resp = client.post(
                "/analyse",
                json={
                    "url": "https://github.com/owner/repo",
                    "llm_provider": "groq",
                },
            )

        assert resp.status_code == 200
        assert resp.json()["enhanced_summary"] == ""

    def test_token_not_echoed_in_clone_failure_response(self, client: TestClient) -> None:
        """A github_token must never appear in a clone-failure error response body."""
        secret_token = "ghp_supersecrettoken123"

        with patch("gitgazer.web._clone_repo") as mock_clone:
            mock_clone.side_effect = HTTPException(
                status_code=400, detail="clone failed without token info"
            )
            resp = client.post(
                "/analyse",
                json={"url": "https://github.com/owner/repo", "github_token": secret_token},
            )

        assert resp.status_code == 400
        assert secret_token not in resp.text

    def test_render_index_has_github_token_input(self, client: TestClient) -> None:
        """The UI must include a GitHub token password input."""
        resp = client.get("/")
        assert "github-token" in resp.text

    def test_render_index_has_llm_provider_selector(self, client: TestClient) -> None:
        """The UI must include an LLM provider selector."""
        resp = client.get("/")
        assert "llm-provider" in resp.text
        assert "groq" in resp.text.lower()
        assert "openrouter" in resp.text.lower()
        assert "gemini" in resp.text.lower()
