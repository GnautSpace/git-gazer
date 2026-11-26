"""Loop-prevention guard for GitGazer CI workflows.

Provides :func:`should_skip` to decide whether a commit should be ignored,
preventing GitGazer from triggering itself in an infinite GitHub Actions loop.
"""

import logging

logger = logging.getLogger(__name__)


def should_skip(commit_message: str, author_login: str) -> bool:
    """Return ``True`` when a commit should be skipped by GitGazer.

    A commit is skipped when **either** of the following is true:

    * The commit message contains ``[skip ci]`` (case-insensitive).
    * The author login ends with ``[bot]`` (e.g. ``github-actions[bot]``).

    Args:
        commit_message: The full commit message string.
        author_login: The VCS author / actor login (e.g. ``octocat`` or
            ``github-actions[bot]``).

    Returns:
        ``True`` if the commit should be skipped; ``False`` otherwise.

    Examples:
        >>> should_skip("chore: update README [skip ci]", "alice")
        True
        >>> should_skip("feat: add feature", "github-actions[bot]")
        True
        >>> should_skip("feat: add feature", "alice")
        False
    """
    if "[skip ci]" in commit_message.lower():
        logger.debug("Skipping commit: '[skip ci]' found in message.")
        return True

    if author_login.endswith("[bot]"):
        logger.debug("Skipping commit: author '%s' is a bot.", author_login)
        return True

    return False
