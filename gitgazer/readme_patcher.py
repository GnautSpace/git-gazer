"""Safe README patching for GitGazer.

The only file this module is allowed to modify is ``README.md``.  All content
outside the ``<!-- GITGAZER:START -->`` / ``<!-- GITGAZER:END -->`` markers is
treated as read-only.
"""

import logging
from pathlib import Path

from gitgazer.models import PatchResult

logger = logging.getLogger(__name__)

START_MARKER: str = "<!-- GITGAZER:START -->"
END_MARKER: str = "<!-- GITGAZER:END -->"


def patch_readme(readme_path: Path, new_content: str) -> PatchResult:
    """Replace (or append) the GitGazer section in a ``README.md`` file.

    The function is **pure with respect to I/O**: it reads the file but does
    *not* write it.  Writing is the caller's responsibility, allowing the
    function to be tested without touching the filesystem.

    Behaviour:
    * **Both markers present** — replaces everything strictly between them
      (the marker lines themselves are preserved).
    * **Neither marker present** — appends the entire block (markers +
      content) to the end of the file.
    * **Only one marker present** — raises :class:`ValueError`; the file is
      left untouched.

    Args:
        readme_path: Path to the ``README.md`` file to read.
        new_content: The new body text to place between the markers.
            Should *not* include the marker lines themselves.

    Returns:
        A :class:`~gitgazer.models.PatchResult` with the original text,
        the patched text, and a boolean indicating whether anything changed.

    Raises:
        ValueError: If exactly one marker is present (mismatched markers).
        OSError: If the file cannot be read.
    """
    original = readme_path.read_text(encoding="utf-8")

    has_start = START_MARKER in original
    has_end = END_MARKER in original

    if has_start ^ has_end:
        present = START_MARKER if has_start else END_MARKER
        missing = END_MARKER if has_start else START_MARKER
        raise ValueError(
            f"Mismatched GitGazer markers in {readme_path}: "
            f"found {present!r} but not {missing!r}. "
            "Fix the markers manually before running gitgazer."
        )

    if has_start and has_end:
        patched = _replace_between_markers(original, new_content)
    else:
        # Append the entire block; ensure we start on a fresh line.
        separator = "\n" if original.endswith("\n") else "\n\n"
        patched = (
            original + separator + START_MARKER + "\n" + new_content + "\n" + END_MARKER + "\n"
        )

    changed = patched != original
    if changed:
        logger.debug("README patch: content changed.")
    else:
        logger.debug("README patch: no change detected.")

    return PatchResult(original=original, patched=patched, changed=changed)


def _replace_between_markers(text: str, new_content: str) -> str:
    """Return *text* with the region between the GitGazer markers replaced.

    The marker lines themselves are preserved.  Everything between them
    (exclusive) is swapped out for *new_content*.

    Args:
        text: The full README string containing both markers.
        new_content: Replacement body (without marker lines).

    Returns:
        The full README string with the section replaced.
    """
    start_idx = text.index(START_MARKER)
    end_idx = text.index(END_MARKER)

    # Grab everything up to and including the start marker line.
    before = text[: start_idx + len(START_MARKER)]

    # Grab everything from the end marker line onwards.
    after = text[end_idx:]

    return before + "\n" + new_content + "\n" + after
