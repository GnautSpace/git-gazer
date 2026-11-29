"""Living Architecture Agent — optional LLM enrichment for GitGazer.

Supports three free-tier providers (Groq, OpenRouter, Gemini) selected via
``llm_provider`` and authenticated via per-request ``api_key`` or environment
variables.  Every public entry-point catches all provider errors and returns
an empty string so callers can fall back to deterministic output without
failing the request.

Security contract
-----------------
* API keys are **never** logged at any level.
* Keys are **never** included in error messages returned to callers.
* The ``github_token`` accepted by :func:`build_llm_context` is treated as
  opaque bytes; it is not passed to or mentioned in the LLM prompt.
"""

from __future__ import annotations

import logging
import os
import re
from enum import StrEnum

import httpx

from gitgazer.models import RepoAnalysis

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Provider enum
# ---------------------------------------------------------------------------

_PROVIDER_ENV: dict[str, str] = {
    "groq": "GROQ_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "gemini": "GEMINI_API_KEY",
}


class LLMProvider(StrEnum):
    """Supported LLM back-ends for the Living Architecture Agent."""

    none = "none"
    groq = "groq"
    openrouter = "openrouter"
    gemini = "gemini"


# ---------------------------------------------------------------------------
# System prompt
# ---------------------------------------------------------------------------

_SYSTEM_PROMPT = """\
You are the Living Architecture Agent — an expert systems architect producing \
a complete, accurate README section for a software repository from real code \
context.

You will receive:
- Project name and manifest description
- Detected modules with their semantic layer (Entry/UI, Core Logic, AI/LLM, \
  Integrations, Data)
- Key source files with their docstrings, public classes/functions, imports, \
  and short code excerpts
- Actual source file contents, dependency manifests, CI workflows, and \
  detected environment variables

Produce a README section with EXACTLY these subsections in this order:

## Overview
Two concise paragraphs: what the project does and who it is for. Name the \
actual domain, technology, and purpose directly — no vague generalities.

## What It Does
A numbered list (1. 2. 3. …) tracing the end-to-end flow of the system. \
Each step must name real modules, functions, or files from the provided \
context.

## System Architecture
A Mermaid flowchart with these requirements:
- First line: flowchart LR
- One subgraph per semantic layer present (Entry/UI, Core Logic, AI/LLM, \
  Integrations, Data/Storage)
- Each node uses the actual filename (e.g. scanner.py) with key \
  functions/classes as <br/>-separated bullets inside double-quoted labels
  Example: A["scanner.py<br/>• scan_repo()<br/>• _walk_repo()"]
- Labeled edges showing real data/call flow (e.g. --> |calls|, --> |reads|)
- One classDef per layer with a distinct fill colour; assign each node its \
  layer class
- Never exceed 20 top-level nodes; use subgraphs to group when needed
Wrap the diagram in a triple-backtick mermaid fence.

## Project Structure
An ASCII directory tree. After each filename add a brief inline comment \
explaining its role. Omit __pycache__, .git, .venv, node_modules, and \
compiled artefacts.

## Configuration
A Markdown table listing every environment variable referenced in the \
codebase:
| Variable | Description | Default |
|----------|-------------|---------|
If none are detected, write "No environment variables required."

## Quickstart
Exact shell commands to install dependencies and run the project, inferred \
from pyproject.toml / package.json / requirements.txt and the detected entry \
points. Wrap in a ```bash fence.

STRICT OUTPUT RULES — violating any of these will cause rendering failures:
1. Start your response with the line "## Overview" — no title, no preamble, \
   no "Here is your README", no introductory sentence.
2. Do NOT wrap your entire response in a ```markdown fence. Only wrap \
   code blocks (mermaid, bash) in their own fences.
3. Quote every Mermaid node label that contains a space, dot, slash, \
   parenthesis, or any non-alphanumeric character.
4. Every subgraph must be closed with a bare "end" line.
5. Do NOT fabricate module names, function names, or dependencies that are \
   not present in the provided context.
6. Keep each paragraph under 120 words. No bullet-padded filler sentences.
"""

# ---------------------------------------------------------------------------
# Context builder
# ---------------------------------------------------------------------------

_SNIPPET_CHARS = 600  # max chars per code snippet kept in the prompt
_MAX_FILES_IN_PROMPT = 15
_MAX_CODE_CONTEXT_CHARS = 14_000  # hard cap on raw source text in prompt


def build_llm_context(analysis: RepoAnalysis, code_context: str = "") -> str:
    """Serialise *analysis* into a compact plain-text LLM prompt context.

    The resulting string is appended to the system prompt as the user message.
    It deliberately excludes the GitHub token and any secret values.

    The context is structured so the LLM sees:
    - Project identity and purpose
    - Language distribution and external integrations
    - Per-layer module breakdown with docstrings, functions, and classes
    - Key files with their role, docstring, public API, imports, and code
      excerpts — even when README.md is missing or empty
    - Directed dependency edges between modules
    - The deep code context (actual source text, manifests, CI, env vars)

    Args:
        analysis: Completed repository analysis.
        code_context: Optional raw code context string from
            :func:`extract_deep_code_context`.  When non-empty it is appended
            verbatim (up to ``_MAX_CODE_CONTEXT_CHARS`` characters) so the LLM
            can read actual source, manifests, CI files, and env-var references.

    Returns:
        Multi-line plain-text context string (≤ ~8 000 tokens).
    """
    lines: list[str] = []

    # ── Project identity ──────────────────────────────────────────────────
    name = analysis.project_name or analysis.root.name
    lines.append(f"PROJECT: {name}")
    if analysis.purpose_summary:
        lines.append(f"DESCRIPTION: {analysis.purpose_summary}")

    # ── Language distribution ─────────────────────────────────────────────
    if analysis.language_stats:
        lang_summary = ", ".join(
            f"{lang} ({n} files)"
            for lang, n in sorted(analysis.language_stats.items(), key=lambda x: -x[1])[:5]
        )
        lines.append(f"LANGUAGES: {lang_summary}")

    # ── External integrations ─────────────────────────────────────────────
    if analysis.external_integrations:
        lines.append(f"EXTERNAL INTEGRATIONS: {', '.join(analysis.external_integrations[:8])}")

    # ── Layer → module breakdown with docstrings ──────────────────────────
    # Grouped by layer so the LLM understands the architecture at a glance.
    layer_groups: dict[str, list[str]] = {}
    for mi in analysis.modules_info:
        layer_groups.setdefault(mi.group, []).append(mi.name)

    lines.append("")
    lines.append("ARCHITECTURE LAYERS:")
    for layer in ("entry", "ai", "integration", "data", "core", "other"):
        names = layer_groups.get(layer, [])
        if not names:
            continue
        lines.append(f"  {layer.upper()}: {', '.join(names)}")

    # Per-module detail: docstring + public API
    lines.append("")
    lines.append("MODULE DETAILS:")
    for mi in analysis.modules_info:
        if mi.group == "other":
            continue
        label = f"  [{mi.group}] {mi.name}"
        if mi.docstring:
            label += f" — {mi.docstring}"
        lines.append(label)
        if mi.classes:
            lines.append(f"    classes: {', '.join(mi.classes[:6])}")
        if mi.functions:
            lines.append(f"    functions: {', '.join(mi.functions[:8])}")
        if mi.imports:
            # Show the most informative external imports (skip stdlib noise)
            _STDLIB_NOISE = frozenset(
                {
                    "os",
                    "sys",
                    "re",
                    "json",
                    "logging",
                    "pathlib",
                    "typing",
                    "abc",
                    "copy",
                    "io",
                    "time",
                    "datetime",
                    "collections",
                    "__future__",
                    "dataclasses",
                    "enum",
                    "contextlib",
                    "functools",
                }
            )
            interesting = [i for i in mi.imports if i not in _STDLIB_NOISE][:6]
            if interesting:
                lines.append(f"    imports: {', '.join(interesting)}")

    # ── Key files with full detail ────────────────────────────────────────
    lines.append("")
    lines.append("KEY FILES:")
    for fi in analysis.key_files[:_MAX_FILES_IN_PROMPT]:
        desc = fi.role or fi.docstring or fi.purpose
        lines.append(f"  [{fi.layer}] {fi.path}")
        if desc and desc != "Supporting source file.":
            lines.append(f"    role: {desc}")
        if fi.classes:
            lines.append(f"    classes: {', '.join(fi.classes[:5])}")
        if fi.functions:
            lines.append(f"    functions: {', '.join(fi.functions[:8])}")
        # Code snippets — the most valuable signal for the LLM
        for i, snippet in enumerate(fi.code_snippets[:3]):
            compact = snippet[:_SNIPPET_CHARS].strip()
            if compact:
                lines.append(f"    snippet_{i + 1}: {compact.replace(chr(10), ' | ')}")

    # ── Dependency edges ──────────────────────────────────────────────────
    all_edges: list[str] = []
    for mi in analysis.modules_info:
        for dep in mi.internal_imports[:4]:
            all_edges.append(f"{mi.name} -> {dep}")
    if all_edges:
        lines.append("")
        lines.append(f"INTERNAL DEPENDENCIES: {'; '.join(all_edges[:12])}")

    # ── Instruction to generate ───────────────────────────────────────────
    lines.append("")
    lines.append(
        "Using the above context plus the deep code context below, produce "
        "the complete README section. Start your response with ## Overview."
    )

    # ── Deep code context (actual source files, manifests, CI, env vars) ──
    if code_context:
        lines.append("")
        lines.append("=" * 60)
        lines.append("DEEP CODE CONTEXT (source files, manifests, CI, env vars):")
        lines.append("=" * 60)
        lines.append(code_context[:_MAX_CODE_CONTEXT_CHARS])

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Response sanitiser
# ---------------------------------------------------------------------------

# Matches an outer ```markdown ... ``` or ```mermaid ... ``` wrapper that
# some models emit around their ENTIRE response (not just individual fences).
_OUTER_FENCE_RE: re.Pattern[str] = re.compile(
    r"^```(?:markdown|text|plaintext)?\s*\n([\s\S]*?)\n```\s*$",
    re.IGNORECASE,
)


def _sanitise_response(raw: str) -> str:
    """Strip accidental outer markdown/text fences from an LLM response.

    Some models wrap their entire response in a single ````markdown``` block.
    This function peels that outer wrapper off so individual code fences
    (mermaid, bash) inside are left intact.

    It does NOT touch inner fences or alter the content in any other way.

    Args:
        raw: Raw LLM response string.

    Returns:
        Cleaned response string with any outer fence wrapper removed.
    """
    stripped = raw.strip()
    match = _OUTER_FENCE_RE.match(stripped)
    if match:
        return match.group(1).strip()
    return stripped


# ---------------------------------------------------------------------------
# Provider call functions
# ---------------------------------------------------------------------------


def _resolve_key(provider: str, explicit_key: str) -> str:
    """Return *explicit_key* if set, otherwise look up the env-var default.

    Args:
        provider: Lowercase provider name (``'groq'``, ``'openrouter'``, ``'gemini'``).
        explicit_key: Key supplied directly by the caller (may be empty).

    Returns:
        API key string, or empty string when none found.
    """
    if explicit_key:
        return explicit_key
    env_name = _PROVIDER_ENV.get(provider, "")
    return os.environ.get(env_name, "") if env_name else ""


def _call_groq(api_key: str, context: str) -> str:
    """Call Groq's chat completion endpoint.

    Model: ``llama-3.3-70b-versatile`` — Groq's highest-quality free-tier model.
    Falls back cleanly on HTTP errors.

    Args:
        api_key: Groq API key.
        context: User-turn context string from :func:`build_llm_context`.

    Returns:
        Generated README section string, or empty string on failure.
    """
    with httpx.Client(timeout=60) as client:
        resp = client.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": "llama-3.3-70b-versatile",
                "messages": [
                    {"role": "system", "content": _SYSTEM_PROMPT},
                    {"role": "user", "content": context},
                ],
                "max_tokens": 2048,
                "temperature": 0.3,
            },
        )
    resp.raise_for_status()
    data = resp.json()
    choices = data.get("choices") or []
    if not choices:
        logger.warning("Groq returned no choices in response.")
        return ""
    return _sanitise_response(choices[0]["message"]["content"])


def _call_openrouter(api_key: str, context: str) -> str:
    """Call OpenRouter's chat completion endpoint.

    Model: ``meta-llama/llama-3.3-70b-instruct:free`` (free tier).
    OpenRouter may queue free-tier requests; timeout is raised to 90 s.

    Args:
        api_key: OpenRouter API key.
        context: User-turn context string from :func:`build_llm_context`.

    Returns:
        Generated README section string, or empty string on failure.
    """
    with httpx.Client(timeout=90) as client:
        resp = client.post(
            "https://openrouter.ai/api/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "HTTP-Referer": "https://github.com/gitgazer/gitgazer",
                "X-Title": "GitGazer Living Architecture Agent",
            },
            json={
                "model": "meta-llama/llama-3.3-70b-instruct:free",
                "messages": [
                    {"role": "system", "content": _SYSTEM_PROMPT},
                    {"role": "user", "content": context},
                ],
                "max_tokens": 2048,
                "temperature": 0.3,
            },
        )
    resp.raise_for_status()
    data = resp.json()
    # OpenRouter surfaces errors in the response body even with a 200 status.
    if "error" in data:
        err_msg = data["error"].get("message", "unknown error")
        logger.warning("OpenRouter returned an error in the response body: %s", err_msg)
        return ""
    choices = data.get("choices") or []
    if not choices:
        logger.warning("OpenRouter returned no choices in response.")
        return ""
    content = choices[0].get("message", {}).get("content") or ""
    if not content.strip():
        logger.warning("OpenRouter returned an empty content string.")
        return ""
    return _sanitise_response(content)


def _call_gemini(api_key: str, context: str) -> str:
    """Call the Gemini generateContent endpoint.

    Model: ``gemini-3.5-flash-lite`` (free tier).
    Free tier: 15 requests/min, 1 500 requests/day.

    Args:
        api_key: Gemini API key.
        context: User-turn context string from :func:`build_llm_context`.

    Returns:
        Generated README section string, or empty string on failure.
    """
    url = (
        "https://generativelanguage.googleapis.com/v1beta/models"
        f"/gemini-3.5-flash-lite:generateContent?key={api_key}"
    )
    combined = f"{_SYSTEM_PROMPT}\n\n{context}"
    with httpx.Client(timeout=60) as client:
        resp = client.post(
            url,
            headers={"Content-Type": "application/json"},
            json={
                "contents": [{"parts": [{"text": combined}]}],
                "generationConfig": {"maxOutputTokens": 2048, "temperature": 0.3},
            },
        )
    resp.raise_for_status()
    data = resp.json()
    candidates = data.get("candidates") or []
    if not candidates:
        logger.warning("Gemini returned no candidates in response.")
        return ""
    parts = candidates[0].get("content", {}).get("parts") or []
    if not parts:
        logger.warning("Gemini returned no parts in first candidate.")
        return ""
    return _sanitise_response(parts[0].get("text", ""))


# ---------------------------------------------------------------------------
# Public entry-point
# ---------------------------------------------------------------------------


def enrich_with_llm(
    analysis: RepoAnalysis,
    provider: str | LLMProvider = LLMProvider.none,
    api_key: str = "",
    code_context: str = "",
) -> str:
    """Optionally enrich the repository summary using a Living Architecture Agent prompt.

    If *provider* is ``'none'``, no key is resolvable, or the provider call
    fails for any reason (network error, rate limit, bad key), this function
    returns an empty string and logs a warning.  Callers should treat an empty
    return value as "use the deterministic fallback."

    API keys are **never** included in log messages at any level.

    Args:
        analysis: Completed repository analysis (read-only; not mutated).
        provider: Which LLM back-end to use. Accepts :class:`LLMProvider` members
            or the equivalent lowercase strings.
        api_key: Optional explicit API key; falls back to the relevant environment
            variable when empty.
        code_context: Optional deep code context string produced by
            :func:`~gitgazer.scanner.extract_deep_code_context`.  When provided,
            it is embedded verbatim in the prompt so the LLM reads actual source
            code, manifests, CI workflows, and env-var references.

    Returns:
        Complete README section string from the LLM (Markdown, starts with
        ``## Overview``), or empty string on any failure or when ``provider``
        is ``'none'``.
    """
    # Normalise provider.
    if isinstance(provider, str):
        try:
            provider = LLMProvider(provider.lower())
        except ValueError:
            logger.warning("Unknown LLM provider %r — skipping enrichment.", provider)
            return ""

    if provider is LLMProvider.none:
        return ""

    resolved_key = _resolve_key(provider.value, api_key)
    if not resolved_key:
        logger.debug(
            "No API key for provider %r (checked env var %s) — skipping enrichment.",
            provider.value,
            _PROVIDER_ENV.get(provider.value, ""),
        )
        return ""

    context = build_llm_context(analysis, code_context=code_context)

    _callers = {
        LLMProvider.groq: _call_groq,
        LLMProvider.openrouter: _call_openrouter,
        LLMProvider.gemini: _call_gemini,
    }
    caller = _callers.get(provider)
    if caller is None:
        return ""

    try:
        result = caller(resolved_key, context)
        if not result:
            return ""

        # Strip any preamble the model emitted before the first ## heading.
        # This covers cases where the model ignores the "start with ## Overview"
        # instruction and writes an introductory sentence first.
        overview_idx = result.find("## Overview")
        if overview_idx > 0:
            result = result[overview_idx:]
        elif overview_idx < 0:
            # No ## Overview heading at all — the response is likely malformed;
            # fall back to deterministic output rather than surfacing garbage.
            logger.warning(
                "LLM provider %s response lacked ## Overview heading — using fallback.",
                provider.value,
            )
            return ""

        # Reject suspiciously short responses (< 80 chars) that signal the
        # model returned an error message or a refusal dressed as content.
        if len(result) < 80:
            logger.warning(
                "LLM provider %s response too short (%d chars) — using fallback.",
                provider.value,
                len(result),
            )
            return ""

        logger.debug("LLM enrichment succeeded via %s.", provider.value)
        return result
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status == 429:
            logger.warning("LLM provider %s rate-limited (429) — using fallback.", provider.value)
        elif status in (401, 403):
            logger.warning(
                "LLM provider %s authentication failed (%d) — using fallback.",
                provider.value,
                status,
            )
        else:
            logger.warning(
                "LLM provider %s returned HTTP %d — using fallback.", provider.value, status
            )
        return ""
    except httpx.TimeoutException:
        logger.warning("LLM provider %s timed out — using fallback.", provider.value)
        return ""
    except Exception as exc:  # noqa: BLE001
        logger.warning("LLM enrichment failed (%s) — using fallback.", type(exc).__name__)
        return ""
