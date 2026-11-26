"""Shared data models for GitGazer."""

from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class RepoAnalysis:
    """Complete analysis result for a single repository scan."""

    root: Path
    """Absolute path to the repository root."""

    entry_points: list[Path]
    """Files identified as application entry points."""

    modules: list[str]
    """Top-level logical modules / packages detected in the repo."""

    changed_files: list[str]
    """Files changed in the most recent merge commit (empty if none found)."""

    summary: str
    """Plain-text architectural summary (≤ 300 words)."""

    diagram: str
    """Validated Mermaid `flowchart LR` source."""

    language_stats: dict[str, int] = field(default_factory=dict)
    """Mapping of detected language → file count."""

    manifests: list[str] = field(default_factory=list)
    """Manifest file names found (e.g. ``pyproject.toml``, ``package.json``)."""


@dataclass
class PatchResult:
    """Result of a README patch operation."""

    original: str
    """The README content before patching."""

    patched: str
    """The README content after patching (identical to ``original`` when unchanged)."""

    changed: bool
    """``True`` when ``patched`` differs from ``original``."""
