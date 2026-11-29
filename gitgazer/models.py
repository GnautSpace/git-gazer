"""Shared data models for GitGazer."""

import re
from dataclasses import dataclass, field
from pathlib import Path

# ---------------------------------------------------------------------------
# Architectural layer constants
# ---------------------------------------------------------------------------

#: Five-layer architecture taxonomy used throughout GitGazer.
#: Keys are the canonical short strings stored in ``ModuleInfo.group`` and
#: ``FileInfo.layer``; values are the human-readable subgraph / table labels.
LAYER_LABELS: dict[str, str] = {
    "entry": "Entry / UI",
    "core": "Core / Agent Logic",
    "ai": "AI / LLM Layer",
    "integration": "Integrations & Clients",
    "data": "Data & Storage",
    "other": "Other Components",
}

#: Canonical rendering order (top → bottom in architecture diagrams).
LAYER_ORDER: list[str] = ["entry", "core", "ai", "integration", "data", "other"]

#: Legacy alias kept for callers that import ``GROUP_LABELS``.
GROUP_LABELS: dict[str, str] = LAYER_LABELS


def layer_label(layer: str) -> str:
    """Return the human-readable label for *layer*, falling back gracefully.

    Args:
        layer: Canonical layer key (e.g. ``'entry'``, ``'ai'``).

    Returns:
        Human-readable label string.
    """
    return LAYER_LABELS.get(layer, layer.replace("_", " ").capitalize())


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------


@dataclass
class ModuleInfo:
    """Detailed, content-derived information about a single top-level module."""

    name: str
    """Module / package name (matches the diagram node label)."""

    path: str
    """Representative file path inside the repository."""

    docstring: str = ""
    """First meaningful docstring line found in the module (may be empty)."""

    classes: list[str] = field(default_factory=list)
    """Top-level class names defined in the module."""

    functions: list[str] = field(default_factory=list)
    """Top-level function names defined in the module."""

    imports: list[str] = field(default_factory=list)
    """External / third-party package names imported by the module."""

    internal_imports: list[str] = field(default_factory=list)
    """Sibling repository modules imported by the module."""

    is_entry_point: bool = False
    """Whether this module hosts an application entry point."""

    group: str = "core"
    """Semantic layer: one of ``LAYER_ORDER`` values."""

    @property
    def purpose(self) -> str:
        """Return a one-line description of the module's responsibility.

        Derives from the docstring when available, otherwise falls back to
        naming and structural heuristics.  Private (``_``-prefixed) symbols
        are skipped when public ones exist; snake_case names are converted to
        readable phrases.
        """
        if self.docstring:
            return self.docstring

        public_classes = [c for c in self.classes if not c.startswith("_")]
        public_functions = [f for f in self.functions if not f.startswith("_")]

        if public_classes:
            labels = [_snake_to_phrase(c) for c in public_classes[:3]]
            return f"defines {', '.join(labels)}"
        if self.classes:
            labels = [_snake_to_phrase(c) for c in self.classes[:3]]
            return f"defines {', '.join(labels)}"
        if public_functions:
            labels = [_snake_to_phrase(f) for f in public_functions[:3]]
            return f"provides {', '.join(labels)}"
        if self.functions:
            labels = [_snake_to_phrase(f) for f in self.functions[:3]]
            return f"provides {', '.join(labels)}"
        if self.is_entry_point:
            return "application entry point"
        return "supporting module"


def _snake_to_phrase(name: str) -> str:
    """Convert a snake_case or CamelCase symbol name to a readable phrase.

    Examples::

        fetch_live_nasa_climate  → "live NASA climate fetching"
        UserAuthService          → "user auth service"
        build_diagram            → "diagram building"

    Args:
        name: A Python identifier (snake_case or CamelCase).

    Returns:
        A lowercase, human-readable phrase.
    """
    spaced = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name)
    # snake_case → spaces
    spaced = spaced.replace("_", " ").lower().strip()

    # Reorder verb-first patterns to noun-verb form for readability.
    # e.g. "fetch live nasa climate" → "live NASA climate fetching"
    words = spaced.split()
    _VERB_MAP = {
        "fetch": "fetching",
        "build": "building",
        "render": "rendering",
        "parse": "parsing",
        "scan": "scanning",
        "validate": "validation",
        "patch": "patching",
        "generate": "generation",
        "create": "creation",
        "run": "running",
        "get": "retrieval",
        "load": "loading",
        "save": "saving",
        "send": "sending",
        "process": "processing",
    }
    # Known acronyms to preserve upper-case
    _ACRONYMS = {"nasa", "api", "url", "html", "css", "json", "xml", "sql", "ai", "ml", "id"}

    if words and words[0] in _VERB_MAP:
        verb_phrase = _VERB_MAP[words[0]]
        rest = [w.upper() if w in _ACRONYMS else w for w in words[1:]]
        return " ".join(rest + [verb_phrase]) if rest else verb_phrase

    return " ".join(w.upper() if w in _ACRONYMS else w for w in words)


@dataclass
class FileInfo:
    """Content-derived information about a single key source file."""

    path: str
    """Repository-relative file path."""

    module: str = ""
    """Owning top-level module name."""

    layer: str = "core"
    """Semantic layer key — one of the keys in ``LAYER_LABELS``."""

    docstring: str = ""
    """First meaningful docstring line found in the file (may be empty)."""

    classes: list[str] = field(default_factory=list)
    """Public class names defined in the file (``_``-prefixed filtered out at scan time)."""

    functions: list[str] = field(default_factory=list)
    """Public function names defined in the file (``_``-prefixed filtered out at scan time)."""

    role: str = ""
    """Human-readable, architectural prose description synthesised at scan time.

    When non-empty this is preferred over the auto-derived :attr:`purpose`.
    It is written in the style of a systems-architect note, e.g.
    "Exposes REST endpoints for order management and delegates to the payment
    service for capture and refund operations."
    """

    code_snippets: list[str] = field(default_factory=list)
    """Short representative code excerpts extracted from the file.

    Each entry is a brief, self-contained snippet (≤ 8 lines) that illustrates
    the file's most architecturally significant behaviour — e.g. a route
    handler signature, an LLM call, an external HTTP request, or a key
    class definition.  Populated by :func:`~gitgazer.scanner._extract_key_files`
    and consumed by the LLM enrichment layer.
    """

    @property
    def purpose(self) -> str:
        """Return the best available plain-English description of this file.

        Priority: ``role`` (architect prose) → ``docstring`` → symbol-derived phrase.
        """
        if self.role:
            return self.role
        if self.docstring:
            return self.docstring
        if self.classes:
            labels = [_snake_to_phrase(c) for c in self.classes[:3]]
            return f"Defines {', '.join(labels)}."
        if self.functions:
            labels = [_snake_to_phrase(f) for f in self.functions[:3]]
            return f"Provides {', '.join(labels)}."
        return "Supporting source file."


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

    modules_info: list[ModuleInfo] = field(default_factory=list)
    """Content-derived details for each detected module."""

    purpose_summary: str = ""
    """Concise 'What This Repo Does' paragraph (docstring/README-derived)."""

    run_instructions: list[str] = field(default_factory=list)
    """How to run the project (entry points, scripts, servers)."""

    external_integrations: list[str] = field(default_factory=list)
    """External services / APIs / models the repo integrates with."""

    module_groups: dict[str, str] = field(default_factory=dict)
    """Mapping of module name → semantic layer key."""

    key_files: list["FileInfo"] = field(default_factory=list)
    """Content-derived details for each key source file."""

    project_name: str = ""
    """Canonical project name inferred from manifests or the repo slug."""


@dataclass
class PatchResult:
    """Result of a README patch operation."""

    original: str
    """The README content before patching."""

    patched: str
    """The README content after patching (identical to ``original`` when unchanged)."""

    changed: bool
    """``True`` when ``patched`` differs from ``original``."""
