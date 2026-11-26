"""Mermaid.js diagram builder and validator for GitGazer.

Responsibilities
----------------
* :func:`build_diagram` — convert a list of module names (and optionally a
  set of changed-file paths) into a validated ``flowchart LR`` Mermaid string.
* :func:`validate_mermaid` — syntactically vet a Mermaid diagram string and
  raise :class:`MermaidSafetyError` on the first detected violation.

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


class MermaidSafetyError(Exception):
    """Raised when a Mermaid diagram fails validation."""


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def build_diagram(
    modules: list[str],
    changed_files: list[str] | None = None,
    edges: list[tuple[str, str]] | None = None,
) -> str:
    """Build a validated ``flowchart LR`` Mermaid diagram.

    Args:
        modules: Logical module / package names to represent as nodes.
            Duplicate entries are deduplicated while preserving order.
        changed_files: File paths that changed in the latest merge commit.
            Nodes whose module name is a prefix of any changed file will be
            highlighted with the ``:::changed`` CSS class.
        edges: Optional list of ``(from_module, to_module)`` dependency
            pairs.  When *None*, no edges are drawn.

    Returns:
        A validated Mermaid ``flowchart LR`` source string.

    Raises:
        MermaidSafetyError: If the generated diagram fails validation.
    """
    changed_files = changed_files or []
    edges = edges or []

    # Deduplicate while preserving insertion order.
    seen: set[str] = set()
    unique_modules: list[str] = []
    for m in modules:
        if m not in seen:
            seen.add(m)
            unique_modules.append(m)

    if not unique_modules:
        # Produce a minimal valid diagram for an empty repo.
        diagram = 'flowchart LR\n    EMPTY["(no modules detected)"]'
        validate_mermaid(diagram)
        return diagram

    # Determine which modules were touched by recent changes.
    changed_modules: set[str] = _find_changed_modules(unique_modules, changed_files)

    # Build node id → label mapping.
    node_ids: dict[str, str] = {m: _slugify(m) for m in unique_modules}

    lines: list[str] = ["flowchart LR"]

    if len(unique_modules) <= _NODE_CAP:
        # Simple flat graph.
        for module in unique_modules:
            lines.append(_node_line(module, node_ids[module], module in changed_modules))
        for src, dst in edges:
            if src in node_ids and dst in node_ids:
                lines.append(f"    {node_ids[src]} --> {node_ids[dst]}")
    else:
        # Group into subgraphs by top-level directory / package prefix.
        groups = _group_modules(unique_modules)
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

    # Append classDef for highlighted nodes if any changed.
    if changed_modules:
        lines.append("    classDef changed fill:#f90,stroke:#c60,color:#000")

    diagram = "\n".join(lines)
    validate_mermaid(diagram)
    return diagram


def validate_mermaid(diagram: str) -> None:
    """Validate a Mermaid diagram string for common syntax errors.

    Checks performed:

    1. The diagram is not empty.
    2. The diagram starts with a recognised graph type directive.
    3. Every ``subgraph`` block is closed by a matching ``end``.
    4. Square brackets, round brackets, and curly braces are balanced within
       each node definition line.
    5. Node labels containing non-alphanumeric characters are wrapped in
       double-quotes.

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

    # Count subgraph / end balance.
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

        # Check bracket balance inside label definitions (lines with [, (, {).
        _check_bracket_balance(stripped_line, lineno)

        # Check that labels with special chars are quoted.
        _check_label_quoting(stripped_line, lineno)

    if subgraph_depth != 0:
        raise MermaidSafetyError(f"{subgraph_depth} unclosed 'subgraph' block(s) detected.")


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _slugify(name: str) -> str:
    """Convert *name* to a safe ASCII Mermaid node identifier.

    Strips accents, replaces non-alphanumeric characters with underscores,
    ensures the result starts with a letter, avoids Mermaid reserved words
    (``subgraph``, ``end``, ``flowchart``, ``graph``), and truncates to 40
    characters.

    Args:
        name: Raw module or file name.

    Returns:
        A short, ASCII-safe identifier string.
    """
    # Normalise unicode → ASCII approximation.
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
        # Escape any internal double-quotes.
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

    A module is considered touched if any changed file path starts with the
    module name (using ``/`` as the path separator).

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


def _group_modules(modules: list[str]) -> dict[str, list[str]]:
    """Cluster *modules* into groups so the total fits within ``_NODE_CAP``.

    Groups by top-level package (the portion of the name before the first
    ``.`` or ``/``).  Groups with a single member are kept as-is; tiny groups
    are merged into an "other" bucket until the count is ≤ ``_NODE_CAP``.

    Args:
        modules: Full list of module names (len > _NODE_CAP).

    Returns:
        Ordered dict mapping group name → list of member module names.
    """
    raw_groups: dict[str, list[str]] = defaultdict(list)
    for module in modules:
        top = module.split(".")[0].split("/")[0] or module
        raw_groups[top].append(module)

    # If still too many groups, merge smallest into "other".
    while len(raw_groups) > _NODE_CAP:
        smallest_key = min(raw_groups, key=lambda k: len(raw_groups[k]))
        other = raw_groups.pop(smallest_key)
        raw_groups.setdefault("other", []).extend(other)

    return dict(raw_groups)


def _check_bracket_balance(line: str, lineno: int) -> None:
    """Raise :class:`MermaidSafetyError` if brackets are unbalanced on *line*.

    Only inspects lines that appear to contain a node definition (i.e. lines
    containing ``[`` outside of a quoted string context).  Arrow lines and
    pure identifier lines are skipped.

    Args:
        line: A single stripped Mermaid source line.
        lineno: 1-based line number for error messages.

    Raises:
        MermaidSafetyError: If a bracket pair is not properly closed.
    """
    # Only check lines that look like node definitions.
    if "[" not in line and "(" not in line and "{" not in line:
        return
    # Skip pure comment or directive lines.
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

    Scans for Mermaid node label patterns of the form ``id[label]`` where
    *label* contains spaces or punctuation without being wrapped in quotes.

    Args:
        line: A single stripped Mermaid source line.
        lineno: 1-based line number for error messages.

    Raises:
        MermaidSafetyError: If an unquoted label with special characters is
            detected.
    """
    # Match node patterns: identifier followed by [label] where label is not quoted.
    # Pattern: word_chars [ not-starting-with-quote, containing space/punct ]
    unquoted_label_re = re.compile(r'\w+\[([^"\]][^\]]*)\]')
    for match in unquoted_label_re.finditer(line):
        label_content = match.group(1)
        if _NEEDS_QUOTING_RE.search(label_content):
            raise MermaidSafetyError(
                f"Unquoted label containing special characters on line {lineno}: "
                f"{label_content!r}. Wrap it in double-quotes."
            )
