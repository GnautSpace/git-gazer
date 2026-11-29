"""Mermaid.js diagram builder and validator for GitGazer.

Responsibilities
----------------
* :func:`build_diagram` — convert a list of module names (and optionally a
  set of changed-file paths and semantic group metadata) into a validated
  ``flowchart LR`` Mermaid string with meaningful subgraph clustering.
* :func:`validate_mermaid` — syntactically vet a Mermaid diagram string and
  raise :class:`MermaidSafetyError` on the first detected violation.
* :func:`sanitize_mermaid` — normalize LLM-generated or combined Mermaid
  source so that ``end`` always sits on its own line, ``classDef``/``class``
  statements are well-formed, and dangling ``class`` references to undefined
  class names are removed before the diagram reaches the renderer.

Safety invariants (enforced at runtime):
- All node labels containing spaces, punctuation, or special characters are
  wrapped in double-quotes.
- Graphs are capped at 20 top-level nodes; excess modules are grouped into
  ``subgraph`` blocks.
- Every ``subgraph`` must be closed by a matching ``end``.
- Square brackets ``[``, round brackets ``(``, and curly braces ``{`` must be
  balanced inside label definitions.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from collections import defaultdict

logger = logging.getLogger(__name__)

# Maximum number of top-level nodes before subgraph grouping kicks in.
_NODE_CAP: int = 20

# Characters that force a label to be double-quoted.
_NEEDS_QUOTING_RE = re.compile(r"[^A-Za-z0-9_]")

# Valid Mermaid arrow styles.
_ARROW_RE = re.compile(r"-+>|=+>|\.+>")

# Mermaid reserved words that cannot be used as bare node identifiers.
_RESERVED_WORDS: frozenset[str] = frozenset(
    {"subgraph", "end", "flowchart", "graph", "classDef", "class", "direction"}
)

# Semantic layer → human-readable subgraph label.
_GROUP_LABELS: dict[str, str] = {
    "entry": "Entry / UI",
    "core": "Core / Agent Logic",
    "ai": "AI / LLM Layer",
    "integration": "Integrations & Clients",
    "data": "Data & Storage",
    "other": "Other Components",
}

# Canonical layer ordering for subgraph layout (top → bottom).
_GROUP_ORDER: list[str] = ["entry", "core", "ai", "integration", "data", "other"]

# Per-layer Mermaid classDef definitions.
# Colors are rich, saturated, high-contrast fills for the dark UI background,
# with bright borders and near-white text for legibility.
# Format: layer → (class name, classDef declaration)
_GROUP_CLASSDEFS: dict[str, tuple[str, str]] = {
    "entry": (
        "entryLayer",
        "classDef entryLayer fill:#3730a3,stroke:#818cf8,color:#f8fafc",
    ),
    "core": (
        "coreLayer",
        "classDef coreLayer fill:#0e4d6e,stroke:#38bdf8,color:#f8fafc",
    ),
    "ai": (
        "aiLayer",
        "classDef aiLayer fill:#5b21b6,stroke:#a78bfa,color:#f8fafc",
    ),
    "integration": (
        "integrationLayer",
        "classDef integrationLayer fill:#92400e,stroke:#fbbf24,color:#f8fafc",
    ),
    "data": (
        "dataLayer",
        "classDef dataLayer fill:#064e3b,stroke:#34d399,color:#f8fafc",
    ),
    "other": (
        "otherLayer",
        "classDef otherLayer fill:#1e293b,stroke:#94a3b8,color:#f8fafc",
    ),
}


class MermaidSafetyError(Exception):
    """Raised when a Mermaid diagram fails validation."""


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def build_diagram(
    modules: list[str],
    changed_files: list[str] | None = None,
    edges: list[tuple[str, str]] | None = None,
    module_groups: dict[str, str] | None = None,
) -> str:
    """Build a validated ``flowchart LR`` Mermaid diagram.

    When *module_groups* is supplied the diagram uses semantic ``subgraph``
    blocks (Application & Entry Points / Core & Domain Logic / Data &
    External Services) and applies per-group color ``classDef`` styles so
    nodes render in distinct colours in both GitHub Markdown and the GitGazer
    web UI.  Without group data it falls back to a flat or prefix-clustered
    layout.

    Args:
        modules: Logical module / package names to represent as nodes.
            Duplicate entries are deduplicated while preserving order.
        changed_files: File paths that changed in the latest merge commit.
        edges: Optional list of ``(from_module, to_module)`` dependency pairs.
        module_groups: Optional mapping of module name → semantic group
            (``'entry'``, ``'core'``, ``'data'``, ``'other'``).

    Returns:
        A validated Mermaid ``flowchart LR`` source string.

    Raises:
        MermaidSafetyError: If the generated diagram fails validation.
    """
    changed_files = changed_files or []
    edges = edges or []
    module_groups = module_groups or {}

    # Deduplicate while preserving insertion order.
    seen: set[str] = set()
    unique_modules: list[str] = []
    for m in modules:
        if m not in seen:
            seen.add(m)
            unique_modules.append(m)

    if not unique_modules:
        diagram = 'flowchart LR\n    EMPTY["(no modules detected)"]'
        validate_mermaid(diagram)
        return diagram

    changed_modules: set[str] = _find_changed_modules(unique_modules, changed_files)
    node_ids: dict[str, str] = {m: _slugify(m) for m in unique_modules}
    lines: list[str] = ["flowchart LR"]

    use_groups = bool(module_groups) and len(set(module_groups.values())) > 1
    total = len(unique_modules)

    if use_groups and total <= _NODE_CAP:
        # Semantic subgraph layout.
        lines.extend(
            _emit_semantic_subgraphs(unique_modules, module_groups, node_ids, changed_modules)
        )
    elif total <= _NODE_CAP:
        # Flat graph — no subgraphs needed.
        for module in unique_modules:
            lines.append(_node_line(module, node_ids[module], module in changed_modules))
    else:
        # Too many modules: cluster by semantic group first, then by prefix.
        groups = _group_modules_semantic(unique_modules, module_groups)
        for group_name, group_members in groups.items():
            safe_group = _safe_subgraph_name(group_name)
            lines.append(f"    subgraph {safe_group}")
            for module in group_members:
                lines.append(
                    _node_line(module, node_ids[module], module in changed_modules, indent=8)
                )
            lines.append("    end")

    for src, dst in edges:
        if src in node_ids and dst in node_ids:
            lines.append(f"    {node_ids[src]} --> {node_ids[dst]}")

    # Emit per-layer color classDefs for the layers actually present.
    layers_present: set[str] = {module_groups.get(m, "other") for m in unique_modules}
    for layer in _GROUP_ORDER:
        if layer in layers_present:
            _, classdef = _GROUP_CLASSDEFS[layer]
            lines.append(f"    {classdef}")

    # Apply layer class to each node (overridden by :::changed when applicable).
    for module in unique_modules:
        nid = node_ids[module]
        layer = module_groups.get(module, "other")
        class_name, _ = _GROUP_CLASSDEFS.get(layer, _GROUP_CLASSDEFS["other"])
        if module not in changed_modules:
            lines.append(f"    class {nid} {class_name}")

    if changed_modules:
        lines.append("    classDef changed fill:#f90,stroke:#c60,color:#000")
        for module in changed_modules:
            lines.append(f"    class {node_ids[module]} changed")

    diagram = "\n".join(lines)
    validate_mermaid(diagram)
    return diagram


def _emit_semantic_subgraphs(
    modules: list[str],
    module_groups: dict[str, str],
    node_ids: dict[str, str],
    changed_modules: set[str],
) -> list[str]:
    """Emit ``subgraph`` blocks in canonical semantic order.

    Only emits a subgraph block when it has at least one member; groups with
    a single member that share a name with the whole repo are still wrapped
    for clarity.

    Args:
        modules: Ordered deduplicated module list.
        module_groups: Module → group mapping.
        node_ids: Module → slugified Mermaid id mapping.
        changed_modules: Set of modules touched by recent changes.

    Returns:
        List of Mermaid source lines (without the leading ``flowchart LR``).
    """
    # Determine which groups are actually occupied.
    occupied: dict[str, list[str]] = {g: [] for g in _GROUP_ORDER}
    for m in modules:
        g = module_groups.get(m, "other")
        occupied.setdefault(g, []).append(m)

    # Count non-empty groups.
    non_empty = [g for g in _GROUP_ORDER if occupied.get(g)]
    lines: list[str] = []

    for group in _GROUP_ORDER:
        members = occupied.get(group, [])
        if not members:
            continue
        # Only wrap in subgraph when there are multiple non-empty groups.
        if len(non_empty) > 1:
            label = _GROUP_LABELS.get(group, group)
            lines.append(f"    subgraph {_safe_subgraph_name(label)}")
            for m in members:
                lines.append(_node_line(m, node_ids[m], m in changed_modules, indent=8))
            lines.append("    end")
        else:
            for m in members:
                lines.append(_node_line(m, node_ids[m], m in changed_modules))
    return lines


def validate_mermaid(diagram: str) -> None:
    """Validate a Mermaid diagram string for common syntax errors.

    Checks performed:

    1. The diagram is not empty.
    2. The diagram starts with a recognised graph type directive.
    3. Every ``subgraph`` block is closed by a matching ``end``.
    4. Square brackets, round brackets, and curly braces are balanced within
       each node definition line (``classDef``, ``class``, and ``style``
       lines are exempt from bracket-balance checking).
    5. Node labels containing non-alphanumeric characters are wrapped in
       double-quotes (``classDef``, ``class``, and ``style`` lines are
       exempt from label-quoting checking).

    Args:
        diagram: The Mermaid source string to validate.

    Raises:
        MermaidSafetyError: On the first detected violation.
    """
    stripped = diagram.strip()

    if not stripped:
        raise MermaidSafetyError("Diagram is empty.")

    first_line = stripped.splitlines()[0].strip()
    valid_prefixes = ("flowchart", "graph", "sequenceDiagram", "classDiagram", "subgraph")
    if not any(first_line.startswith(p) for p in valid_prefixes):
        raise MermaidSafetyError(
            f"Diagram must begin with a graph type directive (e.g. 'flowchart LR'), "
            f"got: {first_line!r}"
        )

    # Lines that use Mermaid class/style syntax — exempt from structural checks.
    _STYLE_PREFIXES = ("classdef ", "class ", "style ")

    subgraph_depth = 0
    for lineno, line in enumerate(stripped.splitlines(), start=1):
        stripped_line = line.strip()
        if stripped_line.startswith("subgraph"):
            subgraph_depth += 1
        elif stripped_line == "end":
            subgraph_depth -= 1
            if subgraph_depth < 0:
                raise MermaidSafetyError(
                    f"Unexpected 'end' on line {lineno} with no matching 'subgraph'."
                )

        # Skip bracket and quoting checks for styling directives.
        if stripped_line.lower().startswith(_STYLE_PREFIXES):
            continue

        _check_bracket_balance(stripped_line, lineno)
        _check_label_quoting(stripped_line, lineno)

    if subgraph_depth != 0:
        raise MermaidSafetyError(f"{subgraph_depth} unclosed 'subgraph' block(s) detected.")


def _split_outside_quotes(s: str, sep: str = ";") -> list[str]:
    """Split *s* on *sep*, ignoring separators inside double quotes."""
    parts: list[str] = []
    buf: list[str] = []
    in_q = False
    for ch in s:
        if ch == '"':
            in_q = not in_q
        if ch == sep and not in_q:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    parts.append("".join(buf))
    return parts


def sanitize_mermaid(diagram: str) -> str:
    """Normalize LLM-generated Mermaid source to fix common parser errors.

    1. Splits semicolon-concatenated tokens (outside quotes) onto separate
       lines, dropping stray ``end`` tokens left over from styling lines.
    2. Expands ``class a,b,c Name`` into one ``class`` line per node.
    3. Strips trailing semicolons from classDef / class / style lines.
    4. Removes ``class X Y`` lines where ``Y`` is not a declared classDef.
    """
    if not diagram or not diagram.strip():
        return diagram

    # Pass 1: split on ';' outside quotes
    expanded: list[str] = []
    for raw_line in diagram.splitlines():
        indent = len(raw_line) - len(raw_line.lstrip())
        pad = " " * indent
        stripped = raw_line.strip()

        parts = [p.strip() for p in _split_outside_quotes(stripped) if p.strip()]
        if len(parts) <= 1:
            expanded.append(raw_line.rstrip(";"))
            continue

        is_styling_line = stripped.lower().startswith(("class ", "classdef ", "style "))
        for part in parts:
            if part == "end" and is_styling_line:
                continue
            expanded.append(pad + part)

    # Pass 2: expand multi-node class statements
    expanded2: list[str] = []
    _CLASS_STMT_RE = re.compile(r"^(class\s+)([A-Za-z0-9_,]+)\s+([A-Za-z0-9_]+)\s*$")
    for raw_line in expanded:
        indent = len(raw_line) - len(raw_line.lstrip())
        pad = " " * indent
        stripped = raw_line.strip().rstrip(";")

        lower = stripped.lower()
        if lower.startswith(("classdef ", "class ", "style ")):
            m = _CLASS_STMT_RE.match(stripped)
            if m and "," in m.group(2):
                class_name = m.group(3)
                for node_id in m.group(2).split(","):
                    node_id = node_id.strip()
                    if node_id:
                        expanded2.append(f"{pad}class {node_id} {class_name}")
                continue
            expanded2.append(pad + stripped)
        else:
            expanded2.append(raw_line.rstrip(";"))

    # Pass 3: collect declared classDef names
    _CLASSDEF_NAME_RE = re.compile(r"^\s*classDef\s+(\S+)", re.IGNORECASE)
    declared_classes: set[str] = {"changed"}
    for line in expanded2:
        m = _CLASSDEF_NAME_RE.match(line)
        if m:
            declared_classes.add(m.group(1))

    # Pass 4: drop class statements that reference undefined classes
    _CLASS_ASSIGN_RE = re.compile(r"^\s*class\s+\S+\s+(\S+)\s*$", re.IGNORECASE)
    final: list[str] = []
    for line in expanded2:
        m = _CLASS_ASSIGN_RE.match(line)
        if m and m.group(1) not in declared_classes:
            logger.debug("sanitize_mermaid: removing undefined class reference %r", line)
            continue
        final.append(line)

    return "\n".join(final)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _slugify(name: str) -> str:
    """Convert *name* to a safe ASCII Mermaid node identifier.

    Strips accents, replaces non-alphanumeric characters with underscores,
    ensures the result starts with a letter, avoids Mermaid reserved words,
    and truncates to 40 characters.

    Args:
        name: Raw module or file name.

    Returns:
        A short, ASCII-safe identifier string.
    """
    nfkd = unicodedata.normalize("NFKD", name)
    ascii_str = nfkd.encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^A-Za-z0-9]", "_", ascii_str).strip("_")
    if not slug:
        slug = "node"
    if slug[0].isdigit():
        slug = "m_" + slug
    if slug.lower() in _RESERVED_WORDS:
        slug = "n_" + slug
    return slug[:40]


def _quote_label(label: str) -> str:
    """Wrap *label* in double-quotes if it contains non-alphanumeric characters.

    Already-quoted labels are returned unchanged.

    Args:
        label: A node display label.

    Returns:
        The label, quoted if necessary.
    """
    if label.startswith('"') and label.endswith('"'):
        return label
    if _NEEDS_QUOTING_RE.search(label):
        escaped = label.replace('"', '\\"')
        return f'"{escaped}"'
    return label


def _node_line(module: str, node_id: str, is_changed: bool, indent: int = 4) -> str:
    """Render a single Mermaid node definition line.

    Args:
        module: Human-readable module name (used as the display label).
        node_id: Mermaid-safe node identifier.
        is_changed: When ``True``, appends the ``:::changed`` CSS class.
        indent: Number of leading spaces.

    Returns:
        A single Mermaid node line, e.g. ``    srv["my service"]:::changed``.
    """
    label = _quote_label(module)
    suffix = ":::changed" if is_changed else ""
    pad = " " * indent
    return f"{pad}{node_id}[{label}]{suffix}"


def _safe_subgraph_name(name: str) -> str:
    """Return a Mermaid-safe subgraph label (quoted if necessary).

    Args:
        name: Raw group / directory name.

    Returns:
        A quoted or plain subgraph identifier.
    """
    if _NEEDS_QUOTING_RE.search(name):
        escaped = name.replace('"', '\\"')
        return f'"{escaped}"'
    return name


def _find_changed_modules(modules: list[str], changed_files: list[str]) -> set[str]:
    """Return the subset of *modules* touched by *changed_files*.

    Args:
        modules: Detected module names.
        changed_files: File paths changed in the latest merge.

    Returns:
        Set of module names that overlap with the changed file set.
    """
    changed: set[str] = set()
    for module in modules:
        prefix = module.replace(".", "/")
        for f in changed_files:
            if f == prefix or f.startswith(prefix + "/") or f.startswith(prefix + "."):
                changed.add(module)
                break
    return changed


def _group_modules_semantic(
    modules: list[str],
    module_groups: dict[str, str],
) -> dict[str, list[str]]:
    """Cluster modules into groups for over-cap diagrams, preferring semantic groups.

    Uses semantic group labels when available, falls back to prefix clustering
    and merges tiny groups into 'other' until count ≤ _NODE_CAP.

    Args:
        modules: Full list of module names (len > _NODE_CAP).
        module_groups: Module → semantic group mapping.

    Returns:
        Ordered dict mapping group label → list of member module names.
    """
    raw_groups: dict[str, list[str]] = defaultdict(list)
    for module in modules:
        if module in module_groups:
            label = _GROUP_LABELS.get(module_groups[module], module_groups[module])
        else:
            top = module.split(".")[0].split("/")[0] or module
            label = top
        raw_groups[label].append(module)

    while len(raw_groups) > _NODE_CAP:
        smallest_key = min(raw_groups, key=lambda k: len(raw_groups[k]))
        other = raw_groups.pop(smallest_key)
        raw_groups.setdefault("Other Components", []).extend(other)

    return dict(raw_groups)


def _group_modules(modules: list[str]) -> dict[str, list[str]]:
    """Cluster *modules* into groups so the total fits within ``_NODE_CAP``.

    Groups by top-level package prefix; merges smallest into 'other' until
    count ≤ ``_NODE_CAP``.

    Args:
        modules: Full list of module names (len > _NODE_CAP).

    Returns:
        Ordered dict mapping group name → list of member module names.
    """
    raw_groups: dict[str, list[str]] = defaultdict(list)
    for module in modules:
        top = module.split(".")[0].split("/")[0] or module
        raw_groups[top].append(module)

    while len(raw_groups) > _NODE_CAP:
        smallest_key = min(raw_groups, key=lambda k: len(raw_groups[k]))
        other = raw_groups.pop(smallest_key)
        raw_groups.setdefault("other", []).extend(other)

    return dict(raw_groups)


def _check_bracket_balance(line: str, lineno: int) -> None:
    """Raise :class:`MermaidSafetyError` if brackets are unbalanced on *line*.

    Args:
        line: A single stripped Mermaid source line.
        lineno: 1-based line number for error messages.

    Raises:
        MermaidSafetyError: If a bracket pair is not properly closed.
    """
    if "[" not in line and "(" not in line and "{" not in line:
        return
    if line.startswith("%%") or line.startswith("flowchart") or line.startswith("graph"):
        return

    pairs = {"[": "]", "(": ")", "{": "}"}
    stack: list[str] = []
    in_quote = False

    for ch in line:
        if ch == '"':
            in_quote = not in_quote
            continue
        if in_quote:
            continue
        if ch in pairs:
            stack.append(pairs[ch])
        elif ch in pairs.values():
            if not stack or stack[-1] != ch:
                raise MermaidSafetyError(f"Unbalanced bracket '{ch}' on line {lineno}: {line!r}")
            stack.pop()

    if stack:
        raise MermaidSafetyError(f"Unclosed bracket(s) {stack!r} on line {lineno}: {line!r}")


def _check_label_quoting(line: str, lineno: int) -> None:
    """Raise :class:`MermaidSafetyError` if a node label needs quoting but isn't.

    Args:
        line: A single stripped Mermaid source line.
        lineno: 1-based line number for error messages.

    Raises:
        MermaidSafetyError: If an unquoted label with special characters is detected.
    """
    unquoted_label_re = re.compile(r'\w+\[([^"\]][^\]]*)\]')
    for match in unquoted_label_re.finditer(line):
        label_content = match.group(1)
        if _NEEDS_QUOTING_RE.search(label_content):
            raise MermaidSafetyError(
                f"Unquoted label containing special characters on line {lineno}: "
                f"{label_content!r}. Wrap it in double-quotes."
            )
