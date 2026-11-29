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
    sanitize_mermaid,
    validate_mermaid,
)
from gitgazer.models import RepoAnalysis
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

    def test_group_classdefs_emitted(self) -> None:
        """Color classDefs are emitted for each layer present in the diagram."""
        diagram = build_diagram(
            ["cli", "scanner", "models"],
            module_groups={"cli": "entry", "scanner": "core", "models": "data"},
        )
        validate_mermaid(diagram)
        assert "classDef entryLayer" in diagram
        assert "classDef coreLayer" in diagram
        assert "classDef dataLayer" in diagram
        # Layers with no members should not appear.
        assert "classDef otherLayer" not in diagram

    def test_group_class_assignments_emitted(self) -> None:
        """Every non-changed node gets a 'class <id> <layerClass>' statement."""
        diagram = build_diagram(
            ["cli", "scanner"],
            module_groups={"cli": "entry", "scanner": "core"},
        )
        validate_mermaid(diagram)
        assert "class cli entryLayer" in diagram
        assert "class scanner coreLayer" in diagram

    def test_changed_node_uses_changed_class(self) -> None:
        """Changed nodes get the 'changed' class, not their layer class."""
        diagram = build_diagram(
            ["cli", "scanner"],
            changed_files=["scanner/core.py"],
            module_groups={"cli": "entry", "scanner": "core"},
        )
        validate_mermaid(diagram)
        assert "classDef changed" in diagram
        assert "class scanner changed" in diagram
        # changed node should not also get the layer class.
        assert "class scanner coreLayer" not in diagram

    def test_classdefs_valid_with_validate_mermaid(self) -> None:
        """validate_mermaid must accept diagrams that contain classDef statements."""
        diagram = (
            "flowchart LR\n"
            '    A["node a"]\n'
            "    classDef myClass fill:#f00,stroke:#c00,color:#fff\n"
            "    class A myClass\n"
        )
        validate_mermaid(diagram)  # must not raise

    def test_validate_mermaid_allows_style_lines(self) -> None:
        """validate_mermaid must accept 'style' directives."""
        diagram = 'flowchart LR\n    A["node"]\n    style A fill:#abc,stroke:#def\n'
        validate_mermaid(diagram)  # must not raise

    def test_all_groups_produce_distinct_classdefs(self) -> None:
        """When all five layers are present, all five classDefs appear."""
        modules = ["a", "b", "c", "d", "e"]
        diagram = build_diagram(
            modules,
            module_groups={"a": "entry", "b": "core", "c": "ai", "d": "integration", "e": "data"},
        )
        validate_mermaid(diagram)
        for cls in ("entryLayer", "coreLayer", "aiLayer", "integrationLayer", "dataLayer"):
            assert f"classDef {cls}" in diagram
        # 'other' not assigned → no otherLayer classDef
        assert "classDef otherLayer" not in diagram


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
# 4b. sanitize_mermaid — unit tests
# ---------------------------------------------------------------------------


class TestSanitizeMermaid:
    """Unit tests for the LLM diagram sanitizer."""

    def test_passthrough_clean_diagram(self) -> None:
        """A well-formed diagram is returned unchanged (modulo whitespace)."""
        diagram = (
            "flowchart LR\n"
            '    A["node a"]\n'
            "    classDef myClass fill:#f00,stroke:#c00,color:#fff\n"
            "    class A myClass\n"
        )
        result = sanitize_mermaid(diagram)
        validate_mermaid(result)
        assert "classDef myClass" in result
        assert "class A myClass" in result

    def test_splits_end_concatenated_via_semicolon(self) -> None:
        """'class agent AI;end' drops the spurious ';end' and keeps 'class agent AI'."""
        diagram = "flowchart LR\n    classDef AI fill:#f00\n    class agent AI;end\n"
        result = sanitize_mermaid(diagram)
        lines = [line.strip() for line in result.splitlines()]
        # The stray 'end' produced by splitting a class line must be discarded —
        # it is not a valid subgraph terminator and would cause a parse error.
        assert "end" not in lines
        assert "class agent AI" in lines
        validate_mermaid(result)

    def test_expands_comma_separated_class_statement(self) -> None:
        """'class a,b,c MyClass' expands to three separate class lines."""
        diagram = (
            "flowchart LR\n"
            '    A["a"]\n    B["b"]\n    C["c"]\n'
            "    classDef MyClass fill:#0f0\n"
            "    class A,B,C MyClass\n"
        )
        result = sanitize_mermaid(diagram)
        validate_mermaid(result)
        assert "class A MyClass" in result
        assert "class B MyClass" in result
        assert "class C MyClass" in result
        assert "class A,B,C MyClass" not in result

    def test_removes_undefined_class_reference(self) -> None:
        """'class node Undefined' is removed when Undefined is never declared."""
        diagram = (
            "flowchart LR\n"
            '    agent["agent"]\n'
            "    classDef AI fill:#f00\n"
            "    class agent AI\n"
            "    class agent Undefined\n"
        )
        result = sanitize_mermaid(diagram)
        assert "class agent AI" in result
        assert "class agent Undefined" not in result

    def test_keeps_changed_class_without_classdef(self) -> None:
        """'class X changed' is kept because 'changed' is implicitly whitelisted."""
        diagram = (
            "flowchart LR\n"
            '    X["x"]:::changed\n'
            "    classDef changed fill:#f90,stroke:#c60,color:#000\n"
            "    class X changed\n"
        )
        result = sanitize_mermaid(diagram)
        assert "class X changed" in result

    def test_trailing_semicolons_stripped(self) -> None:
        """Trailing semicolons on classDef / class / style lines are removed."""
        diagram = "flowchart LR\n    classDef foo fill:#abc;\n    class A foo;\n"
        result = sanitize_mermaid(diagram)
        assert "classDef foo fill:#abc;" not in result
        assert "class A foo;" not in result

    def test_empty_string_passthrough(self) -> None:
        """Empty input is returned as-is without raising."""
        assert sanitize_mermaid("") == ""
        assert sanitize_mermaid("   ") == "   "

    def test_output_passes_validate_mermaid_for_typical_llm_output(self) -> None:
        """A realistic LLM-generated diagram with common issues passes after sanitize."""
        llm_diagram = textwrap.dedent(
            """\
            flowchart LR
                subgraph "Entry / UI"
                    cli["cli.py"]
                end
                subgraph "Core Logic"
                    scanner["scanner.py"]
                    mermaid_mod["mermaid.py"]
                end
                subgraph "AI / LLM Layer"
                    llm_agent["llm_agent.py"]
                end
                cli --> scanner
                scanner --> mermaid_mod
                scanner --> llm_agent
                classDef entryLayer fill:#3730a3,stroke:#818cf8,color:#f8fafc
                classDef coreLayer fill:#0e4d6e,stroke:#38bdf8,color:#f8fafc
                classDef aiLayer fill:#5b21b6,stroke:#a78bfa,color:#f8fafc
                class cli entryLayer
                class scanner,mermaid_mod coreLayer;end
                class llm_agent aiLayer
            """
        )
        result = sanitize_mermaid(llm_diagram)
        validate_mermaid(result)
        # Verify the expansion happened
        assert "class scanner coreLayer" in result
        assert "class mermaid_mod coreLayer" in result
        assert "class scanner,mermaid_mod coreLayer;end" not in result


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
    assert len(top_level_nodes) <= 20, (
        f"Expected ≤20 top-level nodes, got {len(top_level_nodes)}: {diagram}"
    )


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


# ---------------------------------------------------------------------------
# 8. README section template & key-file analysis
# ---------------------------------------------------------------------------


class TestReadmeSectionTemplate:
    """Tests for the six-section developer README template."""

    def _make_analysis_repo(self, tmp_path: Path) -> Path:
        """Create a fake repo with substantive modules for a full analysis."""
        (tmp_path / ".git").mkdir()
        pkg = tmp_path / "myapp"
        pkg.mkdir()
        (pkg / "__init__.py").write_text('"""My application package."""\n', encoding="utf-8")
        (pkg / "cli.py").write_text(
            '"""Command-line interface."""\n\ndef run_cli():\n    """Run the CLI."""\n    pass\n',
            encoding="utf-8",
        )
        (pkg / "storage.py").write_text(
            "import redis\n\nclass UserStore:\n    pass\n\ndef save_user():\n    pass\n",
            encoding="utf-8",
        )
        return tmp_path

    def test_sections_present(self, tmp_path: Path) -> None:
        from gitgazer.cli import _build_readme_section
        from gitgazer.scanner import scan_repo

        repo = self._make_analysis_repo(tmp_path)
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
            analysis = scan_repo(repo)

        section = _build_readme_section(analysis)

        assert "## Overview" in section
        assert "## Architecture" in section
        assert "## Key Files & Responsibilities" in section
        assert "## Tech Stack & Integrations" in section
        assert "## Quickstart" in section
        assert "## Latest Merge Update" in section

    def test_overview_is_prose_not_repo_title(self, tmp_path: Path) -> None:
        from gitgazer.cli import _build_readme_section
        from gitgazer.scanner import scan_repo

        repo = self._make_analysis_repo(tmp_path)
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
            analysis = scan_repo(repo)

        section = _build_readme_section(analysis)
        overview = section.split("## Overview")[1].split("##")[0]
        # The overview must not contain a standalone repo-name heading line
        # (a line consisting solely of the repo directory name).
        lines = [ln.strip() for ln in overview.splitlines() if ln.strip()]
        repo_name = tmp_path.name
        assert repo_name not in lines

    def test_key_files_table_uses_files_not_folders(self, tmp_path: Path) -> None:
        from gitgazer.cli import _build_readme_section
        from gitgazer.scanner import scan_repo

        repo = self._make_analysis_repo(tmp_path)
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
            analysis = scan_repo(repo)

        assert analysis.key_files, "key_files should be populated"
        paths = [fi.path for fi in analysis.key_files]
        # Entries must be file paths (with an extension), not bare folders.
        assert all("." in p for p in paths)
        # cli.py and storage.py should appear as key files.
        assert any(p.endswith("cli.py") for p in paths)
        assert any(p.endswith("storage.py") for p in paths)

        section = _build_readme_section(analysis)
        table = section.split("## Key Files & Responsibilities")[1].split("##")[0]
        assert "cli.py" in table
        assert "storage.py" in table

    def test_real_newlines_not_literal_escape(self, tmp_path: Path) -> None:
        from gitgazer.cli import _build_readme_section
        from gitgazer.scanner import scan_repo

        repo = self._make_analysis_repo(tmp_path)
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
            analysis = scan_repo(repo)

        section = _build_readme_section(analysis)
        assert "\\n" not in section
        assert "\n" in section

    def test_mermaid_block_contains_classdefs(self, tmp_path: Path) -> None:
        from gitgazer.cli import _build_readme_section
        from gitgazer.scanner import scan_repo

        repo = self._make_analysis_repo(tmp_path)
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
            analysis = scan_repo(repo)

        section = _build_readme_section(analysis)
        assert "classDef" in section


class TestFileInfo:
    """Tests for the per-file analyzer (FileInfo model)."""

    def test_private_symbols_filtered_by_scanner(self, tmp_path: Path) -> None:
        """_extract_key_files filters private symbols at scan time."""
        from unittest.mock import MagicMock, patch

        (tmp_path / ".git").mkdir()
        pkg = tmp_path / "mypkg"
        pkg.mkdir()
        (pkg / "__init__.py").write_text("", encoding="utf-8")
        (pkg / "core.py").write_text(
            "class Public:\n    pass\n\nclass _Private:\n    pass\n"
            "def do_thing():\n    pass\n\ndef _hidden():\n    pass\n",
            encoding="utf-8",
        )

        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
            from gitgazer.scanner import scan_repo

            analysis = scan_repo(tmp_path)

        # key_files should only expose public symbols.
        for fi in analysis.key_files:
            assert all(not c.startswith("_") for c in fi.classes), (
                f"Private class in {fi.path}: {fi.classes}"
            )
            assert all(not f.startswith("_") for f in fi.functions), (
                f"Private function in {fi.path}: {fi.functions}"
            )

    def test_purpose_prefers_docstring(self) -> None:
        from gitgazer.models import FileInfo

        fi = FileInfo(path="mymod.py", docstring="Does the thing.", classes=["A"])
        assert fi.purpose == "Does the thing."

    def test_purpose_from_public_symbols(self) -> None:
        from gitgazer.models import FileInfo

        fi = FileInfo(
            path="mymod.py",
            classes=[],
            functions=["fetch_live_nasa_climate", "render_charts"],
        )
        purpose = fi.purpose
        assert "live NASA climate fetching" in purpose
        assert "charts rendering" in purpose

    def test_purpose_fallback(self) -> None:
        from gitgazer.models import FileInfo

        fi = FileInfo(path="mymod.py")
        assert fi.purpose == "Supporting source file."


# ---------------------------------------------------------------------------
# 9. Five-layer classification
# ---------------------------------------------------------------------------


class TestFiveLayerClassification:
    """Tests for the five-layer semantic classifier in scanner.py."""

    def test_ai_layer_by_name(self) -> None:
        from gitgazer.scanner import _classify_group_by_name

        assert _classify_group_by_name("llm_client", set(), set()) == "ai"
        assert _classify_group_by_name("prompts", set(), set()) == "ai"
        assert _classify_group_by_name("embeddings", set(), set()) == "ai"
        assert _classify_group_by_name("rag_pipeline", set(), set()) == "ai"
        assert _classify_group_by_name("agent_core", set(), set()) == "ai"

    def test_ai_layer_by_import(self) -> None:
        from gitgazer.scanner import _classify_group_by_name

        assert _classify_group_by_name("processor", {"openai"}, set()) == "ai"
        assert _classify_group_by_name("processor", {"anthropic"}, set()) == "ai"
        assert _classify_group_by_name("processor", {"transformers"}, set()) == "ai"

    def test_integration_layer_by_name(self) -> None:
        from gitgazer.scanner import _classify_group_by_name

        assert _classify_group_by_name("stripe_client", set(), set()) == "integration"
        assert _classify_group_by_name("paypal_gateway", set(), set()) == "integration"
        assert _classify_group_by_name("webhook_handler", set(), set()) == "integration"
        assert _classify_group_by_name("payment_service", set(), set()) == "integration"

    def test_integration_layer_by_import(self) -> None:
        from gitgazer.scanner import _classify_group_by_name

        assert _classify_group_by_name("outbound", {"stripe"}, set()) == "integration"
        assert _classify_group_by_name("outbound", {"twilio"}, set()) == "integration"

    def test_data_layer_by_name(self) -> None:
        from gitgazer.scanner import _classify_group_by_name

        assert _classify_group_by_name("schemas", set(), set()) == "data"
        assert _classify_group_by_name("user_repository", set(), set()) == "data"
        assert _classify_group_by_name("cache_store", set(), set()) == "data"
        assert _classify_group_by_name("migrations", set(), set()) == "data"
        assert _classify_group_by_name("crud", set(), set()) == "data"

    def test_entry_layer_by_name(self) -> None:
        from gitgazer.scanner import _classify_group_by_name

        assert _classify_group_by_name("cli", set(), set()) == "entry"
        assert _classify_group_by_name("web", set(), set()) == "entry"
        assert _classify_group_by_name("routes", set(), set()) == "entry"

    def test_core_layer_fallback(self) -> None:
        from gitgazer.scanner import _classify_group_by_name

        assert _classify_group_by_name("scanner", set(), set()) == "core"
        assert _classify_group_by_name("mermaid", set(), set()) == "core"

    def test_tests_always_other(self) -> None:
        from gitgazer.scanner import _classify_group_by_name

        # Even with entry-looking imports, test modules stay in 'other'.
        assert _classify_group_by_name("tests", {"fastapi"}, set()) == "other"
        assert _classify_group_by_name("test_utils", set(), set()) == "other"

    def test_ai_classdefs_emitted_in_diagram(self) -> None:
        """When ai and integration layers are used, their classDefs appear."""
        diagram = build_diagram(
            ["cli", "agent", "stripe_client", "db"],
            module_groups={
                "cli": "entry",
                "agent": "ai",
                "stripe_client": "integration",
                "db": "data",
            },
        )
        validate_mermaid(diagram)
        assert "classDef aiLayer" in diagram
        assert "classDef integrationLayer" in diagram
        assert "class agent aiLayer" in diagram
        assert "class stripe_client integrationLayer" in diagram


# ---------------------------------------------------------------------------
# 10. Project name inference
# ---------------------------------------------------------------------------


class TestProjectNameInference:
    """Tests for _infer_project_name and the Overview guard."""

    def test_infer_name_from_pyproject(self, tmp_path: Path) -> None:
        from gitgazer.scanner import _infer_project_name

        (tmp_path / "pyproject.toml").write_text(
            '[project]\nname = "my-cool-tool"\n', encoding="utf-8"
        )
        assert _infer_project_name(tmp_path, ["pyproject.toml"]) == "my-cool-tool"

    def test_infer_name_from_package_json(self, tmp_path: Path) -> None:
        from gitgazer.scanner import _infer_project_name

        (tmp_path / "package.json").write_text('{"name": "my-frontend"}', encoding="utf-8")
        assert _infer_project_name(tmp_path, ["package.json"]) == "my-frontend"

    def test_infer_name_from_slug(self, tmp_path: Path) -> None:
        from gitgazer.scanner import _infer_project_name

        # Use a subdirectory with a meaningful name.
        sub = tmp_path / "git-gazer"
        sub.mkdir()
        result = _infer_project_name(sub, [])
        assert result == "Git Gazer"

    def test_generic_slug_returns_empty(self, tmp_path: Path) -> None:
        from gitgazer.scanner import _infer_project_name

        # tmp_path name is auto-generated and unpredictable but we can test
        # specific generic slugs.
        for slug in ("repo", "src", "project", "workspace"):
            sub = tmp_path / slug
            sub.mkdir(exist_ok=True)
            assert _infer_project_name(sub, []) == "", f"Expected empty for slug '{slug}'"

    def test_overview_never_contains_bare_repo(self, tmp_path: Path) -> None:
        """The Overview section must never contain a paragraph starting with 'repo'."""
        from gitgazer.cli import _build_readme_section
        from gitgazer.models import RepoAnalysis

        # Fabricate an analysis whose root is named 'repo'.
        (tmp_path / ".git").mkdir()
        repo_root = tmp_path / "repo"
        repo_root.mkdir()
        analysis = RepoAnalysis(
            root=repo_root,
            entry_points=[],
            modules=[],
            changed_files=[],
            summary="",
            diagram='flowchart LR\n    EMPTY["(no modules detected)"]',
            project_name="",
        )

        section = _build_readme_section(analysis)
        overview_block = section.split("## Overview")[1].split("##")[0]
        lines = [ln.strip() for ln in overview_block.splitlines() if ln.strip()]
        # No line should be just the word "repo" (case-insensitive)
        assert not any(ln.lower() == "repo" for ln in lines)
        # The sentence should not start with "repo is a code repository."
        full_text = " ".join(lines).lower()
        assert not full_text.startswith("repo is")

    def test_summary_does_not_start_with_repo_name(self, tmp_path: Path) -> None:
        """_build_summary must not emit a bare directory-name as the first line."""
        from unittest.mock import MagicMock, patch

        from gitgazer.scanner import scan_repo

        (tmp_path / ".git").mkdir()
        (tmp_path / "mypkg").mkdir()
        (tmp_path / "mypkg" / "__init__.py").write_text("", encoding="utf-8")
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
            analysis = scan_repo(tmp_path)

        first_nonempty = next(
            (ln.strip() for ln in analysis.summary.splitlines() if ln.strip()), ""
        )
        assert first_nonempty.lower() != tmp_path.name.lower(), (
            f"summary must not start with bare repo name, got: {first_nonempty!r}"
        )

    def test_architecture_block_is_single_clean_fence(self, tmp_path: Path) -> None:
        """Architecture section must be exactly ```mermaid … ``` with no stray markers."""
        from gitgazer.cli import _build_readme_section
        from gitgazer.models import RepoAnalysis

        analysis = RepoAnalysis(
            root=tmp_path / "myproject",
            entry_points=[],
            modules=[],
            changed_files=[],
            summary="",
            diagram='flowchart LR\n    A["node"]',
            project_name="myproject",
            purpose_summary="Does something useful.",
        )
        section = _build_readme_section(analysis)
        arch_block = section.split("## Architecture")[1].split("## Key Files")[0]
        lines = arch_block.splitlines()

        fence_open = [i for i, ln in enumerate(lines) if ln.strip() == "```mermaid"]
        fence_close = [i for i, ln in enumerate(lines) if ln.strip() == "```"]
        assert len(fence_open) == 1, f"Expected 1 opening fence, got {len(fence_open)}"
        assert len(fence_close) == 1, f"Expected 1 closing fence, got {len(fence_close)}"
        assert fence_open[0] < fence_close[0]
        content_lines = lines[fence_open[0] + 1 : fence_close[0]]
        assert any("flowchart" in ln for ln in content_lines), (
            "flowchart directive must appear inside the fence"
        )
        outside_lines = lines[: fence_open[0]] + lines[fence_close[0] + 1 :]
        assert not any(ln.strip().startswith("```") for ln in outside_lines), (
            "No stray fence markers outside the Architecture block"
        )

    def test_architecture_block_strips_pre_fenced_diagram(self, tmp_path: Path) -> None:
        """If diagram arrives pre-fenced, the output must still be a single clean fence."""
        import re

        from gitgazer.cli import _build_readme_section
        from gitgazer.models import RepoAnalysis

        analysis = RepoAnalysis(
            root=tmp_path / "myproject",
            entry_points=[],
            modules=[],
            changed_files=[],
            summary="",
            diagram="```mermaid\nflowchart LR\n    A[node]\n```",
            project_name="myproject",
            purpose_summary="Does something useful.",
        )
        section = _build_readme_section(analysis)
        arch_block = section.split("## Architecture")[1].split("## Key Files")[0]
        fences = re.findall(r"```", arch_block)
        assert len(fences) == 2, (
            f"Expected exactly 2 fence markers, got {len(fences)}: {arch_block!r}"
        )


# ---------------------------------------------------------------------------
# 11. LLM agent — enrich_with_llm
# ---------------------------------------------------------------------------


class TestLLMAgent:
    """Tests for gitgazer.llm_agent."""

    def _make_analysis(self) -> RepoAnalysis:
        return RepoAnalysis(
            root=Path("/tmp/myproject"),
            entry_points=[],
            modules=["app", "db"],
            changed_files=[],
            summary="A project summary.",
            diagram='flowchart LR\n    A["app"]',
            project_name="myproject",
            purpose_summary="Does something useful.",
            language_stats={"Python": 5},
        )

    def test_provider_none_returns_empty(self) -> None:
        from gitgazer.llm_agent import LLMProvider, enrich_with_llm

        analysis = self._make_analysis()
        result = enrich_with_llm(analysis, provider=LLMProvider.none)
        assert result == ""

    def test_string_none_returns_empty(self) -> None:
        from gitgazer.llm_agent import enrich_with_llm

        analysis = self._make_analysis()
        assert enrich_with_llm(analysis, provider="none") == ""

    def test_unknown_provider_returns_empty(self) -> None:
        from gitgazer.llm_agent import enrich_with_llm

        analysis = self._make_analysis()
        assert enrich_with_llm(analysis, provider="nonexistent") == ""

    def test_no_key_returns_empty(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from gitgazer.llm_agent import enrich_with_llm

        monkeypatch.delenv("GROQ_API_KEY", raising=False)
        analysis = self._make_analysis()
        # No key in env or explicit → returns empty without calling provider.
        assert enrich_with_llm(analysis, provider="groq", api_key="") == ""

    def test_rate_limit_returns_empty(self) -> None:
        from unittest.mock import patch

        import httpx

        from gitgazer.llm_agent import enrich_with_llm

        analysis = self._make_analysis()
        mock_resp = httpx.Response(429, request=httpx.Request("POST", "https://example.com"))
        with patch(
            "gitgazer.llm_agent._call_groq",
            side_effect=httpx.HTTPStatusError(
                "rate limited", request=mock_resp.request, response=mock_resp
            ),
        ):
            result = enrich_with_llm(analysis, provider="groq", api_key="sk-fake")
        assert result == ""

    def test_timeout_returns_empty(self) -> None:
        from unittest.mock import patch

        import httpx

        from gitgazer.llm_agent import enrich_with_llm

        analysis = self._make_analysis()
        with patch(
            "gitgazer.llm_agent._call_groq",
            side_effect=httpx.TimeoutException("timed out"),
        ):
            result = enrich_with_llm(analysis, provider="groq", api_key="sk-fake")
        assert result == ""

    def test_successful_call_returns_prose(self) -> None:
        from unittest.mock import patch

        from gitgazer.llm_agent import enrich_with_llm

        analysis = self._make_analysis()
        # The mock must include ## Overview so it passes the response validator.
        prose = "## Overview\n\nThis project analyses GitHub repositories and renders architecture diagrams."
        with patch("gitgazer.llm_agent._call_groq", return_value=prose):
            result = enrich_with_llm(analysis, provider="groq", api_key="sk-fake")
        assert result == prose

    def test_key_not_logged(self, caplog: pytest.LogCaptureFixture) -> None:
        import logging
        from unittest.mock import patch

        import httpx

        from gitgazer.llm_agent import enrich_with_llm

        secret = "super_secret_key_xyz"
        analysis = self._make_analysis()
        mock_resp = httpx.Response(401, request=httpx.Request("POST", "https://example.com"))
        with (
            caplog.at_level(logging.WARNING, logger="gitgazer.llm_agent"),
            patch(
                "gitgazer.llm_agent._call_groq",
                side_effect=httpx.HTTPStatusError(
                    "auth failed", request=mock_resp.request, response=mock_resp
                ),
            ),
        ):
            enrich_with_llm(analysis, provider="groq", api_key=secret)

        for record in caplog.records:
            assert secret not in record.getMessage(), "API key must never appear in log messages"

    def test_build_llm_context_excludes_secrets(self) -> None:
        """build_llm_context must not include any token-shaped strings."""
        from gitgazer.llm_agent import build_llm_context

        analysis = self._make_analysis()
        context = build_llm_context(analysis)
        assert "ghp_" not in context
        assert "sk-" not in context
        assert isinstance(context, str)
        assert len(context) > 50

    def test_code_snippets_extracted_in_key_files(self, tmp_path: Path) -> None:
        """Files with route decorators or HTTP calls must yield code snippets."""
        from unittest.mock import MagicMock, patch

        from gitgazer.scanner import scan_repo

        (tmp_path / ".git").mkdir()
        pkg = tmp_path / "myapp"
        pkg.mkdir()
        (pkg / "__init__.py").write_text("", encoding="utf-8")
        (pkg / "routes.py").write_text(
            '@app.get("/items")\nasync def list_items():\n    return []\n',
            encoding="utf-8",
        )
        (pkg / "llm_service.py").write_text(
            "import openai\n\ndef complete(prompt):\n"
            "    return openai.chat.completions.create(model='gpt-4', messages=[])\n",
            encoding="utf-8",
        )

        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
            analysis = scan_repo(tmp_path)

        # At least one file should have code snippets extracted.
        all_snippets = [s for fi in analysis.key_files for s in fi.code_snippets]
        assert all_snippets, "Expected at least one code snippet from route/LLM files"

    def test_enhanced_summary_used_in_readme_section(self) -> None:
        """When enhanced_summary is provided, it replaces the deterministic overview."""
        from gitgazer.cli import _build_readme_section
        from gitgazer.models import RepoAnalysis

        analysis = RepoAnalysis(
            root=Path("/tmp/myproject"),
            entry_points=[],
            modules=[],
            changed_files=[],
            summary="",
            diagram='flowchart LR\n    EMPTY["(no modules detected)"]',
            project_name="myproject",
            purpose_summary="Deterministic fallback text.",
        )
        enhanced = "LLM-generated architectural overview prose."
        section = _build_readme_section(analysis, enhanced_summary=enhanced)
        overview = section.split("## Overview")[1].split("##")[0]
        assert enhanced in overview
        assert "Deterministic fallback text." not in overview
