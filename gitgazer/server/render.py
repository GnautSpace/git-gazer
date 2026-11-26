"""HTML rendering helpers for the GitGazer web UI.

Provides :func:`render_index` which returns the fully self-contained HTML
string for the single-page UI.  Using an inline function (rather than a Jinja2
file on disk) keeps the deployment as a single importable Python package with
no extra file-discovery headaches.
"""

from __future__ import annotations

_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>GitGazer — Repo Architecture Analyser</title>

  <!-- Tailwind CDN (play CDN — dev/demo only, fine for a tool demo) -->
  <script src="https://cdn.tailwindcss.com"></script>

  <!-- Mermaid.js CDN -->
  <script src="https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.min.js"></script>

  <script>
    // Tailwind dark-mode config
    tailwind.config = {
      darkMode: 'class',
      theme: {
        extend: {
          colors: {
            ghost: {
              50:  '#f0f0ff',
              100: '#e0e0ff',
              200: '#c0c0ff',
              300: '#9d9dff',
              400: '#7a7aff',
              500: '#5757e0',
              600: '#3a3ab8',
              700: '#282890',
              800: '#181868',
              900: '#0d0d40',
              950: '#060620',
            },
          },
          fontFamily: {
            mono: ['"JetBrains Mono"', '"Fira Mono"', 'Consolas', 'monospace'],
          },
        },
      },
    };
  </script>

  <style>
    /* ------------------------------------------------------------------ */
    /* Spooky-minimal GitGazer dark theme                                   */
    /* ------------------------------------------------------------------ */
    @import url('https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@300;400;600&display=swap');

    * { box-sizing: border-box; }

    html, body {
      margin: 0;
      padding: 0;
      background: #060620;
      color: #c0c0ff;
      font-family: 'JetBrains Mono', monospace;
      min-height: 100vh;
    }

    /* Ghost scanline overlay */
    body::before {
      content: '';
      position: fixed;
      inset: 0;
      pointer-events: none;
      background: repeating-linear-gradient(
        0deg,
        transparent,
        transparent 2px,
        rgba(90, 90, 200, 0.03) 2px,
        rgba(90, 90, 200, 0.03) 4px
      );
      z-index: 9999;
    }

    /* Glow effect on focusable inputs */
    input:focus, button:focus {
      outline: none;
      box-shadow: 0 0 0 2px #5757e0, 0 0 20px 2px rgba(87, 87, 224, 0.4);
    }

    /* Mermaid container — override Mermaid's white background */
    .mermaid svg {
      background: transparent !important;
      max-width: 100%;
    }

    /* scrollbars */
    ::-webkit-scrollbar { width: 6px; height: 6px; }
    ::-webkit-scrollbar-track { background: #0d0d40; }
    ::-webkit-scrollbar-thumb { background: #3a3ab8; border-radius: 3px; }

    /* Animated ghost title */
    @keyframes flicker {
      0%, 100% { opacity: 1; }
      92% { opacity: 1; }
      94% { opacity: 0.4; }
      96% { opacity: 1; }
      98% { opacity: 0.6; }
    }
    .flicker { animation: flicker 8s ease-in-out infinite; }

    /* Spinner */
    @keyframes spin { to { transform: rotate(360deg); } }
    .spinner {
      display: inline-block;
      width: 1rem; height: 1rem;
      border: 2px solid #3a3ab8;
      border-top-color: #9d9dff;
      border-radius: 50%;
      animation: spin 0.7s linear infinite;
      vertical-align: middle;
      margin-right: 0.4rem;
    }

    /* Copy-button flash */
    .copy-flash { background: #282890 !important; }

    /* Module pills */
    .module-pill {
      display: inline-block;
      padding: 2px 10px;
      border: 1px solid #3a3ab8;
      border-radius: 999px;
      font-size: 0.72rem;
      margin: 2px;
      color: #9d9dff;
      background: rgba(40, 40, 144, 0.3);
    }

    /* Collapsible section */
    details > summary { cursor: pointer; list-style: none; }
    details > summary::-webkit-details-marker { display: none; }
    details > summary::before { content: '▶ '; font-size: 0.65rem; }
    details[open] > summary::before { content: '▼ '; }
  </style>
</head>

<body class="dark min-h-screen flex flex-col">

  <!-- ════════════════════════ HEADER ════════════════════════════════════ -->
  <header class="border-b border-ghost-800 px-6 py-4 flex items-center gap-4">
    <span class="text-2xl select-none">👻</span>
    <h1 class="text-xl font-semibold tracking-widest text-ghost-200 flicker">
      GitGazer
    </h1>
    <span class="text-xs text-ghost-500 ml-2">repo architecture, laid bare</span>

    <div class="ml-auto text-xs text-ghost-600">
      v0.1.0 · <a href="/docs" class="text-ghost-400 hover:text-ghost-200 transition-colors">API docs</a>
    </div>
  </header>

  <!-- ════════════════════════ MAIN CONTENT ══════════════════════════════ -->
  <main class="flex-1 flex flex-col lg:flex-row gap-0 overflow-hidden">

    <!-- ── LEFT PANEL: input + summary + modules ──────────────────────── -->
    <aside id="left-panel"
      class="w-full lg:w-96 xl:w-[26rem] flex-shrink-0
             border-r border-ghost-800 flex flex-col overflow-y-auto"
    >

      <!-- Input -->
      <section class="p-5 border-b border-ghost-800">
        <label class="block text-xs text-ghost-400 mb-2 uppercase tracking-wider">
          GitHub Repository URL
        </label>
        <input
          id="repo-url"
          type="url"
          placeholder="https://github.com/owner/repo"
          class="w-full bg-ghost-950 border border-ghost-700 rounded
                 px-3 py-2 text-sm text-ghost-100 placeholder-ghost-600
                 focus:border-ghost-500 transition-colors"
          autocomplete="off"
          spellcheck="false"
        />
        <button
          id="analyse-btn"
          onclick="runAnalysis()"
          class="mt-3 w-full bg-ghost-700 hover:bg-ghost-600 active:bg-ghost-800
                 text-ghost-100 font-semibold rounded px-4 py-2 text-sm
                 transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
        >
          Analyse
        </button>
        <div id="error-box"
          class="hidden mt-3 p-3 bg-red-950 border border-red-800 rounded
                 text-red-300 text-xs whitespace-pre-wrap"
        ></div>
      </section>

      <!-- Summary -->
      <section id="summary-section" class="hidden p-5 border-b border-ghost-800">
        <div class="flex items-center justify-between mb-2">
          <h2 class="text-xs uppercase tracking-wider text-ghost-400">Overview</h2>
          <span id="repo-label" class="text-xs text-ghost-500"></span>
        </div>
        <pre id="summary-text"
          class="text-xs text-ghost-200 whitespace-pre-wrap leading-relaxed"
        ></pre>
      </section>

      <!-- Module breakdown -->
      <section id="modules-section" class="hidden p-5 border-b border-ghost-800">
        <h2 class="text-xs uppercase tracking-wider text-ghost-400 mb-3">Modules</h2>
        <div id="modules-list" class="flex flex-wrap gap-1"></div>
      </section>

      <!-- Language stats -->
      <section id="langs-section" class="hidden p-5 border-b border-ghost-800">
        <details open>
          <summary class="text-xs uppercase tracking-wider text-ghost-400 mb-2">Languages</summary>
          <div id="langs-bars" class="mt-3 space-y-2"></div>
        </details>
      </section>

      <!-- Entry points -->
      <section id="eps-section" class="hidden p-5">
        <details>
          <summary class="text-xs uppercase tracking-wider text-ghost-400 mb-2">Entry Points</summary>
          <ul id="eps-list" class="mt-2 space-y-1 text-xs text-ghost-300"></ul>
        </details>
      </section>

    </aside>

    <!-- ── RIGHT PANEL: diagram + readme preview ──────────────────────── -->
    <div class="flex-1 flex flex-col overflow-hidden">

      <!-- Diagram area -->
      <section class="flex-1 overflow-auto relative bg-ghost-950 p-6">
        <!-- Loading overlay -->
        <div id="loading-overlay"
          class="hidden absolute inset-0 bg-ghost-950/80
                 flex flex-col items-center justify-center gap-3 z-10"
        >
          <span class="text-4xl animate-bounce select-none">👻</span>
          <p class="text-sm text-ghost-300">
            <span class="spinner"></span>Haunting the repo…
          </p>
        </div>

        <!-- Empty state -->
        <div id="empty-state"
          class="h-full flex flex-col items-center justify-center
                 text-ghost-700 select-none gap-4"
        >
          <span class="text-7xl opacity-30">🕸️</span>
          <p class="text-sm">Enter a GitHub URL to see the architecture diagram.</p>
        </div>

        <!-- Rendered diagram -->
        <div id="diagram-container" class="hidden">
          <div id="mermaid-output" class="mermaid-wrapper overflow-auto"></div>
        </div>
      </section>

      <!-- README preview -->
      <section id="readme-section"
        class="hidden border-t border-ghost-800 max-h-72 overflow-auto"
      >
        <div class="flex items-center justify-between px-5 py-2
                    border-b border-ghost-800 bg-ghost-900/50 sticky top-0 z-10">
          <span class="text-xs uppercase tracking-wider text-ghost-400">
            Generated README Section
          </span>
          <button
            id="copy-btn"
            onclick="copyReadme()"
            class="text-xs text-ghost-400 hover:text-ghost-200
                   border border-ghost-700 rounded px-3 py-1 transition-colors"
          >
            Copy
          </button>
        </div>
        <pre id="readme-text"
          class="p-5 text-xs text-ghost-300 whitespace-pre-wrap font-mono leading-relaxed"
        ></pre>
      </section>

    </div>
  </main>

  <!-- ════════════════════════ SCRIPTS ═══════════════════════════════════ -->
  <script>
    // ── Mermaid init ──────────────────────────────────────────────────
    mermaid.initialize({
      startOnLoad: false,
      theme: 'dark',
      darkMode: true,
      themeVariables: {
        background: '#060620',
        primaryColor: '#282890',
        primaryTextColor: '#c0c0ff',
        primaryBorderColor: '#3a3ab8',
        lineColor: '#5757e0',
        secondaryColor: '#181868',
        tertiaryColor: '#0d0d40',
        edgeLabelBackground: '#0d0d40',
        clusterBkg: '#0d0d40',
        clusterBorder: '#3a3ab8',
      },
    });

    // ── State ─────────────────────────────────────────────────────────
    let _lastReadme = '';

    // ── Helpers ───────────────────────────────────────────────────────
    function show(id)  { document.getElementById(id).classList.remove('hidden'); }
    function hide(id)  { document.getElementById(id).classList.add('hidden'); }

    function setLoading(on) {
      const btn = document.getElementById('analyse-btn');
      btn.disabled = on;
      btn.textContent = on ? 'Analysing…' : 'Analyse';
      on ? show('loading-overlay') : hide('loading-overlay');
    }

    function showError(msg) {
      const box = document.getElementById('error-box');
      box.textContent = msg;
      box.classList.remove('hidden');
    }

    function clearError() {
      document.getElementById('error-box').classList.add('hidden');
    }

    // Build a simple README markdown string from the response
    function buildReadmeSection(data) {
      const lines = [];
      lines.push('<!-- GITGAZER:START -->');
      lines.push('## Overview', '', data.summary, '');
      lines.push('## Modules', '');
      lines.push(data.modules.map(m => `- \`${m}\``).join('\\n'), '');
      if (data.entry_points.length) {
        lines.push('## Entry Points', '');
        lines.push(data.entry_points.map(e => `- \`${e}\``).join('\\n'), '');
      }
      lines.push('## Architecture Diagram', '', '```mermaid', data.diagram, '```', '');
      lines.push('<!-- GITGAZER:END -->');
      return lines.join('\\n');
    }

    // Language bar chart
    function renderLangs(langs) {
      const container = document.getElementById('langs-bars');
      container.innerHTML = '';
      const total = Object.values(langs).reduce((a, b) => a + b, 0) || 1;
      const sorted = Object.entries(langs).sort((a, b) => b[1] - a[1]).slice(0, 8);
      sorted.forEach(([lang, count]) => {
        const pct = Math.round((count / total) * 100);
        const row = document.createElement('div');
        row.innerHTML = `
          <div class="flex justify-between text-xs mb-1">
            <span class="text-ghost-300">${lang}</span>
            <span class="text-ghost-500">${count} files</span>
          </div>
          <div class="h-1 bg-ghost-800 rounded overflow-hidden">
            <div class="h-1 bg-ghost-400 rounded transition-all duration-700"
                 style="width: ${pct}%"></div>
          </div>
        `;
        container.appendChild(row);
      });
    }

    // ── Render Mermaid ────────────────────────────────────────────────
    async function renderMermaid(diagramSrc) {
      const container = document.getElementById('mermaid-output');
      container.innerHTML = '';

      const { svg } = await mermaid.render('gitgazer-diagram', diagramSrc);
      container.innerHTML = svg;
      show('diagram-container');
      hide('empty-state');
    }

    // ── Main analysis flow ────────────────────────────────────────────
    async function runAnalysis() {
      const url = document.getElementById('repo-url').value.trim();
      if (!url) {
        showError('Please enter a GitHub repository URL.');
        return;
      }

      clearError();
      setLoading(true);

      // Hide previous results
      ['summary-section','modules-section','langs-section',
       'eps-section','readme-section'].forEach(hide);
      hide('diagram-container');
      show('empty-state');

      try {
        const res = await fetch('/analyse', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ url }),
        });

        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: res.statusText }));
          throw new Error(err.detail || `HTTP ${res.status}`);
        }

        const data = await res.json();

        // --- Summary ---
        document.getElementById('repo-label').textContent = data.repo_name;
        // Strip markdown headings from summary for cleaner display
        document.getElementById('summary-text').textContent =
          data.summary.replace(/^#{1,3} .+$/gm, '').trim();
        show('summary-section');

        // --- Modules ---
        const ml = document.getElementById('modules-list');
        ml.innerHTML = data.modules
          .slice(0, 30)
          .map(m => `<span class="module-pill">${escHtml(m)}</span>`)
          .join('');
        show('modules-section');

        // --- Languages ---
        if (Object.keys(data.languages).length) {
          renderLangs(data.languages);
          show('langs-section');
        }

        // --- Entry points ---
        if (data.entry_points.length) {
          const epList = document.getElementById('eps-list');
          epList.innerHTML = data.entry_points
            .slice(0, 10)
            .map(e => `<li class="font-mono text-ghost-400">${escHtml(e)}</li>`)
            .join('');
          show('eps-section');
        }

        // --- README preview ---
        _lastReadme = buildReadmeSection(data);
        document.getElementById('readme-text').textContent = _lastReadme;
        show('readme-section');

        // --- Diagram ---
        await renderMermaid(data.diagram);

      } catch (err) {
        showError('Error: ' + err.message);
        show('empty-state');
      } finally {
        setLoading(false);
      }
    }

    // ── Copy README ───────────────────────────────────────────────────
    function copyReadme() {
      if (!_lastReadme) return;
      navigator.clipboard.writeText(_lastReadme).then(() => {
        const btn = document.getElementById('copy-btn');
        btn.textContent = 'Copied!';
        btn.classList.add('copy-flash');
        setTimeout(() => {
          btn.textContent = 'Copy';
          btn.classList.remove('copy-flash');
        }, 1500);
      });
    }

    // ── Escape HTML ───────────────────────────────────────────────────
    function escHtml(s) {
      return s.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
    }

    // ── Enter key on input ────────────────────────────────────────────
    document.getElementById('repo-url').addEventListener('keydown', e => {
      if (e.key === 'Enter') runAnalysis();
    });
  </script>
</body>
</html>
"""


def render_index() -> str:
    """Return the complete HTML string for the GitGazer single-page UI.

    Returns:
        Self-contained HTML document as a string.
    """
    return _HTML
