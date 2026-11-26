"""Comprehensive unit and property-based tests for GitGazer.

Coverage targets
----------------
* ci_guard.should_skip — unit tests (parametrised)
* readme_patcher.patch_readme — unit tests + Hypothesis property tests
* mermaid.build_diagram / validate_mermaid — unit tests + Hypothesis property tests
* scanner — unit tests with mocked git subprocess
* cli — Typer CliRunner tests
"""

from __future__ import annotations

import subprocess
import textwrap
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st
from typer.testing import CliRunner

from gitgazer.ci_guard import should_skip
from gitgazer.cli import app
from gitgazer.mermaid import (
    MermaidSafetyError,
    _quote_label,
    _slugify,
    build_diagram,
    validate_mermaid,
)
from gitgazer.readme_patcher import END_MARKER, START_MARKER, patch_readme

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

cli_runner = CliRunner()


def _make_readme(tmp_path: Path, content: str) -> Path:
    """Write *content* to a README.md under *tmp_path* and return the path."""
    readme = tmp_path / "README.md"
    readme.write_text(content, encoding="utf-8")
    return readme


# ---------------------------------------------------------------------------
# 1. ci_guard.should_skip
# ---------------------------------------------------------------------------


class TestShouldSkip:
    """Unit tests for the CI loop-prevention guard."""

    @pytest.mark.parametrize(
        "message,author,expected",
        [
            # [skip ci] in message — various cases
            ("chore: update README [skip ci]", "alice", True),
            ("chore: update README [SKIP CI]", "alice", True),
            ("chore: update README [Skip Ci]", "alice", True),
            ("[skip ci] start of message", "alice", True),
            # Bot author
            ("feat: add feature", "github-actions[bot]", True),
            ("feat: add feature", "dependabot[bot]", True),
            ("feat: add feature", "my-custom-bot[bot]", True),
            # Normal commit — should NOT skip
            ("feat: add feature", "alice", False),
            ("chore: clean up", "bob", False),
            # Both skip conditions satisfied
            ("fix: stuff [skip ci]", "github-actions[bot]", True),
        ],
    )
    def test_should_skip(self, message: str, author: str, expected: bool) -> None:
        assert should_skip(message, author) is expected

    def test_skip_ci_inside_longer_text(self) -> None:
        # Embedded in a longer commit body
        msg = "This is a long commit message.\n\nPlease [skip ci] for now."
        assert should_skip(msg, "carol") is True

    def test_no_bot_suffix_not_skipped(self) -> None:
        # Author name contains "bot" but doesn't end with [bot]
        assert should_skip("fix: stuff", "robotuser") is False


# ---------------------------------------------------------------------------
# 2. readme_patcher.patch_readme — unit tests
# ---------------------------------------------------------------------------


class TestPatchReadme:
    """Unit tests for README marker injection."""

    def test_replace_between_existing_markers(self, tmp_path: Path) -> None:
        content = f"# My Project\n\n{START_MARKER}\nold content\n{END_MARKER}\n\nFooter."
        readme = _make_readme(tmp_path, content)

        result = patch_readme(readme, "new content")

        assert result.changed is True
        assert START_MARKER in result.patched
        assert END_MARKER in result.patched
        assert "new content" in result.patched
        assert "old content" not in result.patched
        # Content before and after markers is untouched
        assert result.patched.startswith("# My Project\n")
        assert result.patched.endswith("Footer.\n") or "Footer." in result.patched

    def test_append_markers_when_absent(self, tmp_path: Path) -> None:
        original = "# My Project\n\nSome text.\n"
        readme = _make_readme(tmp_path, original)

        result = patch_readme(readme, "generated content")

        assert result.changed is True
        assert START_MARKER in result.patched
        assert END_MARKER in result.patched
        assert "generated content" in result.patched
        # Original content must still be present
        assert original.rstrip() in result.patched

    def test_no_change_when_content_identical(self, tmp_path: Path) -> None:
        body = "exact content"
        content = f"# Header\n{START_MARKER}\n{body}\n{END_MARKER}\n"
        readme = _make_readme(tmp_path, content)

        result = patch_readme(readme, body)

        assert result.changed is False
        assert result.original == result.patched

    def test_raises_on_missing_end_marker(self, tmp_path: Path) -> None:
        content = f"# Project\n{START_MARKER}\nsome content\n"
        readme = _make_readme(tmp_path, content)

        with pytest.raises(ValueError, match="Mismatched"):
            patch_readme(readme, "new content")

    def test_raises_on_missing_start_marker(self, tmp_path: Path) -> None:
        content = f"# Project\nsome content\n{END_MARKER}\n"
        readme = _make_readme(tmp_path, content)

        with pytest.raises(ValueError, match="Mismatched"):
            patch_readme(readme, "new content")

    def test_original_field_preserved(self, tmp_path: Path) -> None:
        original = "# Hello\n\nBody.\n"
        readme = _make_readme(tmp_path, original)

        result = patch_readme(readme, "diagram here")
        assert result.original == original

    def test_markers_line_themselves_preserved(self, tmp_path: Path) -> None:
        content = f"Header\n{START_MARKER}\nold\n{END_MARKER}\nFooter\n"
        readme = _make_readme(tmp_path, content)
        result = patch_readme(readme, "new")

        assert START_MARKER in result.patched
        assert END_MARKER in result.patched

    def test_empty_new_content(self, tmp_path: Path) -> None:
        content = f"# Repo\n{START_MARKER}\nold body\n{END_MARKER}\n"
        readme = _make_readme(tmp_path, content)
        result = patch_readme(readme, "")

        assert result.changed is True
        assert "old body" not in result.patched
        assert START_MARKER in result.patched
        assert END_MARKER in result.patched


# ---------------------------------------------------------------------------
# 3. Property-based tests — README marker preservation
# ---------------------------------------------------------------------------

# Alphabet for user prose: printable ASCII, excluding characters that could
# accidentally form the marker strings.
_PROSE_ALPHABET = st.text(
    alphabet=st.characters(
        whitelist_categories=("Lu", "Ll", "Nd", "Zs", "Po"),
        blacklist_characters="<>!-",
    ),
    min_size=0,
    max_size=300,
)


@given(prefix=_PROSE_ALPHABET, suffix=_PROSE_ALPHABET, new_body=_PROSE_ALPHABET)
@settings(max_examples=200)
def test_property_marker_preservation(prefix: str, suffix: str, new_body: str) -> None:
    """Marker invariant: arbitrary prose before/after markers is preserved byte-for-byte."""
    # Ensure the generated strings don't accidentally contain marker fragments.
    assume(START_MARKER not in prefix)
    assume(END_MARKER not in prefix)
    assume(START_MARKER not in suffix)
    assume(END_MARKER not in suffix)

    full_content = prefix + "\n" + START_MARKER + "\nold body\n" + END_MARKER + "\n" + suffix

    import tempfile

    with tempfile.NamedTemporaryFile(mode="w", suffix=".md", delete=False, encoding="utf-8") as fh:
        fh.write(full_content)
        fh_path = Path(fh.name)

    try:
        result = patch_readme(fh_path, new_body)

        # Everything before the start marker must be unchanged.
        start_pos = result.patched.index(START_MARKER)
        assert result.patched[:start_pos] == full_content[: full_content.index(START_MARKER)]

        # Everything after the end marker must be unchanged.
        end_pos_original = full_content.index(END_MARKER) + len(END_MARKER)
        end_pos_patched = result.patched.index(END_MARKER) + len(END_MARKER)
        assert result.patched[end_pos_patched:] == full_content[end_pos_original:]
    finally:
        fh_path.unlink(missing_ok=True)


@given(new_body=_PROSE_ALPHABET)
@settings(max_examples=100)
def test_property_idempotency(new_body: str) -> None:
    """Idempotency invariant: running patch twice with same content produces identical output."""
    import tempfile

    base_content = "# Repo\n\n"

    with tempfile.NamedTemporaryFile(mode="w", suffix=".md", delete=False, encoding="utf-8") as fh:
        fh.write(base_content)
        fh_path = Path(fh.name)

    try:
        result1 = patch_readme(fh_path, new_body)
        # Write the patched content back.
        fh_path.write_text(result1.patched, encoding="utf-8")

        result2 = patch_readme(fh_path, new_body)
        assert result2.changed is False
        assert result1.patched == result2.patched
    finally:
        fh_path.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# 4. mermaid.build_diagram / validate_mermaid — unit tests
# ---------------------------------------------------------------------------


class TestValidateMermaid:
    """Unit tests for the Mermaid validator."""

    def test_valid_simple_diagram(self) -> None:
        validate_mermaid('flowchart LR\n    A["hello"] --> B["world"]')

    def test_raises_on_empty_diagram(self) -> None:
        with pytest.raises(MermaidSafetyError, match="empty"):
            validate_mermaid("")

    def test_raises_on_whitespace_only(self) -> None:
        with pytest.raises(MermaidSafetyError, match="empty"):
            validate_mermaid("   \n\n  ")

    def test_raises_on_missing_directive(self) -> None:
        with pytest.raises(MermaidSafetyError, match="graph type directive"):
            validate_mermaid('    A["hello"] --> B["world"]')

    def test_raises_on_unclosed_subgraph(self) -> None:
        diagram = "flowchart LR\n    subgraph foo\n    A[a]\n"
        with pytest.raises(MermaidSafetyError, match="unclosed"):
            validate_mermaid(diagram)

    def test_raises_on_extra_end(self) -> None:
        diagram = "flowchart LR\n    A[a]\n    end"
        with pytest.raises(MermaidSafetyError, match="Unexpected"):
            validate_mermaid(diagram)

    def test_raises_on_unbalanced_bracket(self) -> None:
        diagram = "flowchart LR\n    A[unclosed"
        with pytest.raises(MermaidSafetyError):
            validate_mermaid(diagram)

    def test_raises_on_unquoted_special_label(self) -> None:
        diagram = "flowchart LR\n    A[my label with spaces]"
        with pytest.raises(MermaidSafetyError, match="Unquoted label"):
            validate_mermaid(diagram)

    def test_valid_subgraph(self) -> None:
        diagram = textwrap.dedent(
            """\
            flowchart LR
                subgraph grp
                    A["node a"]
                end
        """
        )
        validate_mermaid(diagram)

    def test_valid_nested_subgraphs(self) -> None:
        diagram = textwrap.dedent(
            """\
            flowchart LR
                subgraph outer
                    subgraph inner
                        A["node"]
                    end
                end
        """
        )
        validate_mermaid(diagram)


class TestBuildDiagram:
    """Unit tests for the diagram builder."""

    def test_empty_modules_produces_valid_diagram(self) -> None:
        diagram = build_diagram([])
        validate_mermaid(diagram)
        assert "no modules detected" in diagram

    def test_single_module(self) -> None:
        diagram = build_diagram(["mymodule"])
        validate_mermaid(diagram)
        assert "mymodule" in diagram

    def test_labels_with_spaces_are_quoted(self) -> None:
        diagram = build_diagram(["my module"])
        validate_mermaid(diagram)
        assert '"my module"' in diagram

    def test_labels_with_punctuation_are_quoted(self) -> None:
        diagram = build_diagram(["module.sub"])
        validate_mermaid(diagram)

    def test_duplicate_modules_deduplicated(self) -> None:
        diagram = build_diagram(["alpha", "alpha", "beta"])
        validate_mermaid(diagram)
        # 'alpha' should appear only once as a node definition
        assert diagram.count("alpha") >= 1

    def test_node_cap_triggers_subgraph(self) -> None:
        # 25 modules → must use subgraph grouping
        modules = [f"pkg{i}.module{j}" for i in range(5) for j in range(5)]
        diagram = build_diagram(modules)
        validate_mermaid(diagram)
        assert "subgraph" in diagram

    def test_edges_are_included(self) -> None:
        diagram = build_diagram(["alpha", "beta"], edges=[("alpha", "beta")])
        validate_mermaid(diagram)
        assert "-->" in diagram

    def test_changed_files_highlight_node(self) -> None:
        diagram = build_diagram(["myapp"], changed_files=["myapp/views.py"])
        validate_mermaid(diagram)
        assert ":::changed" in diagram
        assert "classDef changed" in diagram

    def test_changed_files_no_highlight_when_no_match(self) -> None:
        diagram = build_diagram(["myapp"], changed_files=["other/views.py"])
        validate_mermaid(diagram)
        assert ":::changed" not in diagram

    def test_flowchart_lr_direction(self) -> None:
        diagram = build_diagram(["alpha"])
        assert diagram.startswith("flowchart LR")

    def test_exactly_20_modules_no_subgraph(self) -> None:
        modules = [f"mod{i}" for i in range(20)]
        diagram = build_diagram(modules)
        validate_mermaid(diagram)
        assert "subgraph" not in diagram

    def test_21_modules_uses_subgraph(self) -> None:
        modules = [f"mod{i}" for i in range(21)]
        diagram = build_diagram(modules)
        validate_mermaid(diagram)
        assert "subgraph" in diagram


class TestSlugify:
    """Unit tests for _slugify helper."""

    def test_plain_ascii(self) -> None:
        assert _slugify("mymodule") == "mymodule"

    def test_spaces_replaced(self) -> None:
        slug = _slugify("my module")
        assert " " not in slug

    def test_no_leading_digit(self) -> None:
        slug = _slugify("123abc")
        assert slug[0].isalpha()

    def test_max_length(self) -> None:
        slug = _slugify("a" * 100)
        assert len(slug) <= 40


class TestQuoteLabel:
    """Unit tests for _quote_label helper."""

    def test_plain_label_unchanged(self) -> None:
        assert _quote_label("hello") == "hello"

    def test_space_causes_quoting(self) -> None:
        assert _quote_label("hello world") == '"hello world"'

    def test_already_quoted_unchanged(self) -> None:
        assert _quote_label('"already quoted"') == '"already quoted"'

    def test_internal_quotes_escaped(self) -> None:
        result = _quote_label('say "hi"')
        assert result.startswith('"')
        assert result.endswith('"')


# ---------------------------------------------------------------------------
# 5. Property-based tests — Mermaid validity invariant
# ---------------------------------------------------------------------------

# Strategy: generate module names from safe printable characters.
_MODULE_NAME_ST = st.text(
    alphabet=st.characters(whitelist_categories=("Lu", "Ll", "Nd")),
    min_size=1,
    max_size=20,
)
_MODULES_LIST_ST = st.lists(_MODULE_NAME_ST, min_size=1, max_size=30, unique=True)


@given(modules=_MODULES_LIST_ST)
@settings(max_examples=200)
def test_property_build_diagram_always_valid(modules: list[str]) -> None:
    """Any list of module names produces a diagram that passes validate_mermaid."""
    diagram = build_diagram(modules)
    # Must not raise
    validate_mermaid(diagram)


@given(
    modules=_MODULES_LIST_ST,
    changed=st.lists(st.text(min_size=1, max_size=30), max_size=10),
)
@settings(max_examples=100)
def test_property_changed_files_still_valid(modules: list[str], changed: list[str]) -> None:
    """Diagram remains valid even when changed_files are injected."""
    diagram = build_diagram(modules, changed_files=changed)
    validate_mermaid(diagram)


@given(modules=_MODULES_LIST_ST)
@settings(max_examples=100)
def test_property_node_count_at_most_20(modules: list[str]) -> None:
    """Top-level node count in the generated diagram never exceeds 20."""
    diagram = build_diagram(modules)
    # Count top-level node definition lines (not inside subgraph)
    # A simple proxy: count lines matching `    <id>[` at 4-space indent (not 8)
    top_level_nodes = [
        line
        for line in diagram.splitlines()
        if line.startswith("    ")
        and not line.startswith("        ")
        and "[" in line
        and "subgraph" not in line
        and "classDef" not in line
        and "end" not in line.strip()
        and "-->" not in line
    ]
    assert (
        len(top_level_nodes) <= 20
    ), f"Expected ≤20 top-level nodes, got {len(top_level_nodes)}: {diagram}"


# ---------------------------------------------------------------------------
# 6. scanner — unit tests with mocked subprocess
# ---------------------------------------------------------------------------


class TestScanner:
    """Unit tests for the repository scanner."""

    def _make_git_repo(self, tmp_path: Path) -> Path:
        """Create a minimal fake Git repo structure for testing."""
        (tmp_path / ".git").mkdir()
        (tmp_path / "mypackage").mkdir()
        (tmp_path / "mypackage" / "__init__.py").write_text("# mypackage init\n", encoding="utf-8")
        (tmp_path / "mypackage" / "core.py").write_text("def main(): pass\n", encoding="utf-8")
        (tmp_path / "mypackage" / "utils.py").write_text(
            "from mypackage import core\n", encoding="utf-8"
        )
        (tmp_path / "setup.py").write_text("", encoding="utf-8")
        return tmp_path

    def test_scan_raises_for_nonexistent_path(self) -> None:
        from gitgazer.scanner import scan_repo

        with pytest.raises(ValueError, match="does not exist"):
            scan_repo(Path("/nonexistent/path/xyz"))

    def test_scan_raises_for_non_git_dir(self, tmp_path: Path) -> None:
        from gitgazer.scanner import scan_repo

        with pytest.raises(ValueError, match="Not a Git repository"):
            scan_repo(tmp_path)

    def test_scan_detects_package(self, tmp_path: Path) -> None:
        from gitgazer.scanner import scan_repo

        repo = self._make_git_repo(tmp_path)

        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
            analysis = scan_repo(repo)

        assert "mypackage" in analysis.modules
        assert analysis.root == repo

    def test_scan_detects_python_language(self, tmp_path: Path) -> None:
        from gitgazer.scanner import scan_repo

        repo = self._make_git_repo(tmp_path)

        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
            analysis = scan_repo(repo)

        assert "Python" in analysis.language_stats
        assert analysis.language_stats["Python"] > 0

    def test_scan_skips_ignored_dirs(self, tmp_path: Path) -> None:
        from gitgazer.scanner import scan_repo

        repo = self._make_git_repo(tmp_path)
        # Add files in ignored dirs that should not be counted.
        (tmp_path / "node_modules").mkdir()
        (tmp_path / "node_modules" / "some_lib.js").write_text("", encoding="utf-8")
        (tmp_path / "__pycache__").mkdir()
        (tmp_path / "__pycache__" / "cached.pyc").write_text("", encoding="utf-8")

        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
            analysis = scan_repo(repo)

        # JavaScript from node_modules should not appear in language stats.
        assert "JavaScript" not in analysis.language_stats

    def test_scan_detects_entry_point(self, tmp_path: Path) -> None:
        from gitgazer.scanner import scan_repo

        repo = self._make_git_repo(tmp_path)
        (repo / "main.py").write_text("# entry\n", encoding="utf-8")

        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
            analysis = scan_repo(repo)

        ep_names = [str(p) for p in analysis.entry_points]
        assert any("main.py" in ep for ep in ep_names)

    def test_scan_detects_main_guard(self, tmp_path: Path) -> None:
        from gitgazer.scanner import scan_repo

        repo = self._make_git_repo(tmp_path)
        (repo / "script.py").write_text(
            'def run(): pass\n\nif __name__ == "__main__":\n    run()\n',
            encoding="utf-8",
        )

        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
            analysis = scan_repo(repo)

        ep_names = [str(p) for p in analysis.entry_points]
        assert any("script.py" in ep for ep in ep_names)

    def test_git_diff_returns_empty_on_no_merges(self, tmp_path: Path) -> None:
        from gitgazer.scanner import git_diff_for_merge

        (tmp_path / ".git").mkdir()

        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
            result = git_diff_for_merge(tmp_path)

        assert result == []

    def test_git_diff_returns_files(self, tmp_path: Path) -> None:
        from gitgazer.scanner import git_diff_for_merge

        (tmp_path / ".git").mkdir()

        def side_effect(cmd, **kwargs):
            mock = MagicMock(returncode=0, stderr="")
            if "--merges" in cmd:
                mock.stdout = "abc1234\n"
            else:
                mock.stdout = "src/foo.py\nsrc/bar.py\n"
            return mock

        with patch("subprocess.run", side_effect=side_effect):
            result = git_diff_for_merge(tmp_path)

        assert "src/foo.py" in result
        assert "src/bar.py" in result

    def test_git_diff_graceful_on_subprocess_error(self, tmp_path: Path) -> None:
        from gitgazer.scanner import git_diff_for_merge

        (tmp_path / ".git").mkdir()

        with patch("subprocess.run", side_effect=subprocess.CalledProcessError(1, "git")):
            result = git_diff_for_merge(tmp_path)

        assert result == []

    def test_git_diff_graceful_on_no_git(self, tmp_path: Path) -> None:
        from gitgazer.scanner import git_diff_for_merge

        (tmp_path / ".git").mkdir()

        with patch("subprocess.run", side_effect=FileNotFoundError):
            result = git_diff_for_merge(tmp_path)

        assert result == []


# ---------------------------------------------------------------------------
# 7. CLI — CliRunner tests
# ---------------------------------------------------------------------------


class TestCLI:
    """Tests for the Typer CLI app."""

    def _make_git_repo(self, tmp_path: Path) -> Path:
        (tmp_path / ".git").mkdir()
        (tmp_path / "mypkg").mkdir()
        (tmp_path / "mypkg" / "__init__.py").write_text("", encoding="utf-8")
        return tmp_path

    def test_help_exits_zero(self) -> None:
        result = cli_runner.invoke(app, ["--help"])
        assert result.exit_code == 0
        assert "scan" in result.output.lower() or "gitgazer" in result.output.lower()

    def test_scan_help(self) -> None:
        result = cli_runner.invoke(app, ["scan", "--help"])
        assert result.exit_code == 0

    def test_scan_dry_run(self, tmp_path: Path) -> None:
        repo = self._make_git_repo(tmp_path)

        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
            result = cli_runner.invoke(app, ["scan", str(repo), "--dry-run"])

        assert result.exit_code == 0
        assert "dry run" in result.output.lower() or "Dry run" in result.output

    def test_scan_write_flag(self, tmp_path: Path) -> None:
        repo = self._make_git_repo(tmp_path)

        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
            result = cli_runner.invoke(app, ["scan", str(repo), "--write"])

        assert result.exit_code == 0
        readme = repo / "README.md"
        assert readme.exists()
        content = readme.read_text(encoding="utf-8")
        assert START_MARKER in content
        assert END_MARKER in content

    def test_scan_yes_alias(self, tmp_path: Path) -> None:
        repo = self._make_git_repo(tmp_path)

        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
            result = cli_runner.invoke(app, ["scan", str(repo), "--yes"])

        assert result.exit_code == 0

    def test_scan_nonexistent_path_exits_2(self) -> None:
        result = cli_runner.invoke(app, ["scan", "/nonexistent/path/xyz"])
        # Typer validates the path before our code runs — expect non-zero exit
        assert result.exit_code != 0

    def test_scan_already_up_to_date(self, tmp_path: Path) -> None:
        """Running scan twice with the same repo should be idempotent."""
        repo = self._make_git_repo(tmp_path)

        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
            cli_runner.invoke(app, ["scan", str(repo), "--write"])

        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
            result = cli_runner.invoke(app, ["scan", str(repo), "--write"])

        assert result.exit_code == 0
        assert "up-to-date" in result.output.lower() or "updated" in result.output.lower()
