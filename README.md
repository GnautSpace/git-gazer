# git-gazer

<!-- GITGAZER:START -->
## Overview

Analyse a Git repository and keep its README diagram up-to-date.
It integrates with FastAPI, Typer CLI, Uvicorn ASGI.
The codebase is primarily Python (15 source files tracked).

## Architecture

```mermaid
flowchart LR
    subgraph "Entry / UI"
        gitgazer[gitgazer]
    end
    subgraph "Other Components"
        tests[tests]
    end
    tests --> gitgazer
    classDef entryLayer fill:#4f46e5,stroke:#3730a3,color:#e0e7ff
    classDef otherLayer fill:#475569,stroke:#334155,color:#f1f5f9
    class gitgazer entryLayer
    class tests otherLayer
```

## Key Files & Responsibilities

| File | Layer | What It Does |
|------|-------|--------------|
| `gitgazer/cli.py` | Entry / UI | Command-line interface for GitGazer |
| `gitgazer/server/render.py` | Entry / UI | HTML rendering helpers for the GitGazer web UI |
| `gitgazer/web.py` | Entry / UI | FastAPI web application for GitGazer |
| `gitgazer/ci_guard.py` | Core / Agent Logic | Loop-prevention guard for GitGazer CI workflows |
| `gitgazer/mermaid.py` | Core / Agent Logic | Mermaid.js diagram builder and validator for GitGazer |
| `gitgazer/readme_patcher.py` | Core / Agent Logic | Safe README patching for GitGazer |
| `gitgazer/scanner.py` | Core / Agent Logic | Repository scanner for GitGazer |
| `gitgazer/models.py` | AI / LLM Layer | Shared data models for GitGazer |

## Tech Stack & Integrations

- FastAPI
- Hypothesis
- Typer
- Uvicorn
- pytest

## Quickstart

```bash
pip install -e .
gitgazer
```

## Latest Merge Update

_No merge commit found, or no files changed in the latest merge._

<!-- GITGAZER:END -->
