"""HTML rendering helpers for the GitGazer web UI.

Provides :func:`render_index` which returns the fully self-contained HTML
string for the single-page UI.  Using an inline function (rather than a Jinja2
file on disk) keeps the deployment as a single importable Python package with
no extra file-discovery headaches.
"""

from __future__ import annotations

_HTML = r"""<!DOCTYPE html>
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
    /* Spooky-minimal GitGazer dark theme                                 */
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

    /* Mermaid container — the diagram lives in #mermaid-output, so the
       selectors target that id (there is no ".mermaid" element). */
    #mermaid-output svg {
      background: transparent !important;
      max-width: 100%;
    }
    #mermaid-output .cluster rect {
      fill: #0d0d40 !important;
      stroke: #3a3ab8 !important;
    }
    #mermaid-output .cluster-label span,
    #mermaid-output .cluster-label text {
      color: #c0c0ff !important;
      fill: #c0c0ff !important;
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

        <!-- Optional GitHub token (collapsible) -->
        <details class="mt-3">
          <summary class="text-xs text-ghost-500 hover:text-ghost-300 transition-colors cursor-pointer select-none">
            🔑 GitHub Token <span class="text-ghost-700">(optional — for private repos)</span>
          </summary>
          <div class="mt-2">
            <input
              id="github-token"
              type="password"
              placeholder="ghp_… (read-only token)"
              autocomplete="off"
              spellcheck="false"
              class="w-full bg-ghost-950 border border-ghost-700 rounded
                     px-3 py-2 text-sm text-ghost-100 placeholder-ghost-600
                     focus:border-ghost-500 transition-colors"
            />
            <p class="mt-1 text-xs text-ghost-600">
              Never stored or logged. Used only for the clone request.
            </p>
          </div>
        </details>

        <!-- Optional AI Enhancer (collapsible) -->
        <details class="mt-3">
          <summary class="text-xs text-ghost-500 hover:text-ghost-300 transition-colors cursor-pointer select-none">
            🤖 AI Enhancer <span class="text-ghost-700">(optional — Living Architecture Agent)</span>
          </summary>
          <div class="mt-2 space-y-2">
            <select
              id="llm-provider"
              class="w-full bg-ghost-950 border border-ghost-700 rounded
                     px-3 py-2 text-sm text-ghost-100
                     focus:border-ghost-500 transition-colors"
              onchange="toggleApiKeyInput()"
            >
              <option value="none">None (deterministic)</option>
              <option value="groq">Groq — llama-3.3-70b-versatile (free tier)</option>
              <option value="openrouter">OpenRouter — llama-3.3-70b-instruct:free</option>
              <option value="gemini">Gemini 3.5 Flash-Lite (free tier)</option>
            </select>
            <div id="api-key-row" class="hidden">
              <input
                id="api-key"
                type="password"
                placeholder="API key (or set env var on the server)"
                autocomplete="off"
                spellcheck="false"
                class="w-full bg-ghost-950 border border-ghost-700 rounded
                       px-3 py-2 text-sm text-ghost-100 placeholder-ghost-600
                       focus:border-ghost-500 transition-colors"
              />
              <p class="mt-1 text-xs text-ghost-600">
                Never stored or logged. Falls back to server env var if empty.
              </p>
            </div>
          </div>
        </details>

        <button
          id="analyse-btn"
          onclick="runAnalysis()"
          class="mt-4 w-full bg-ghost-700 hover:bg-ghost-600 active:bg-ghost-800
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
          <div class="flex items-center gap-2">
            <span id="ai-badge"
              class="hidden text-xs bg-ghost-800 border border-ghost-600
                     text-ghost-300 rounded px-2 py-0.5">
              ✨ AI-enhanced
            </span>
            <span id="repo-label" class="text-xs text-ghost-500"></span>
          </div>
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
      suppressErrorRendering: true,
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
    let _renderSeq = 0; // top-level so ids stay unique across renders

    // ── Helpers ───────────────────────────────────────────────────────
    function show(id) { document.getElementById(id).classList.remove('hidden'); }
    function hide(id) { document.getElementById(id).classList.add('hidden'); }

    // Escape HTML (defined early so every later function can use it).
    function escHtml(s) {
      return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
    }

    // Show/hide the API key row based on the selected provider.
    function toggleApiKeyInput() {
      const provider = document.getElementById('llm-provider').value;
      if (provider === 'none') {
        hide('api-key-row');
      } else {
        show('api-key-row');
      }
    }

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

    // ── README builder ────────────────────────────────────────────────
    // Build a developer-friendly README markdown string from the analysis
    // response.  When enhanced_summary is provided by the LLM, it IS the
    // complete README section; otherwise fall back to the deterministic
    // template.
    function buildReadmeSection(data) {
      const L = []; // accumulated lines

      // Strip markdown bold/code markers for plain text display.
      function plainText(s) {
        return s.replace(/\*\*([^*]+)\*\*/g, '$1').replace(/`([^`]+)`/g, '$1').trim();
      }

      L.push('<!-- GITGAZER:START -->');

      // ── LLM produced a full README section: use it directly ──────────
      const enhanced = (data.enhanced_summary || '').trim();
      if (enhanced) {
        // Start from ## Overview, discarding any preamble.
        const overviewIdx = enhanced.indexOf('## Overview');
        const content = overviewIdx >= 0 ? enhanced.slice(overviewIdx) : enhanced;

        // Strip an accidental outer ```markdown wrapper around the response.
        const unwrapped = content.replace(
          /^```(?:markdown|text|plaintext)?\s*\n([\s\S]*?)\n```\s*$/i,
          (_, inner) => inner.trim()
        ).trim();

        L.push(unwrapped);
        L.push('');
        L.push('<!-- GITGAZER:END -->');
        return L.join('\n');
      }

      // ── Deterministic fallback ───────────────────────────────────────

      // Overview
      L.push('## Overview', '');
      {
        const repoShortName = (data.repo_name || '').split('/').pop().toLowerCase();
        const purposeLine = data.summary
          .split('\n')
          .map(l => l.trim())
          .find(t =>
            t.length > 0 &&
            t.toLowerCase() !== repoShortName &&
            !/^(key modules|primary language|file breakdown|frameworks|external integrations|entry points|latest merge)/i.test(t)
          ) || '';
        const purpose = plainText(purposeLine);
        if (purpose) L.push(purpose);

        if (data.modules && data.modules.length) {
          L.push(`It exposes ${data.modules.length} top-level module(s): ${
            data.modules.slice(0, 4).map(m => '`' + m + '`').join(', ')
          }${data.modules.length > 4 ? ', and more' : ''}.`);
        }

        const totalFiles = Object.values(data.languages || {}).reduce((a, b) => a + b, 0);
        const primaryLang = Object.entries(data.languages || {})
          .sort((a, b) => b[1] - a[1])[0];
        if (primaryLang) {
          L.push(`The codebase is primarily ${primaryLang[0]} (${totalFiles} source files).`);
        }
        L.push('');
      }

      // Architecture
      L.push('## Architecture', '');
      L.push('```mermaid', data.diagram, '```', '');

      // Key Files & Responsibilities
      L.push('## Key Files & Responsibilities', '');
      L.push('| File | Layer | What It Does |');
      L.push('|------|-------|--------------|');
      {
        const LAYER_LABEL = {
          entry: 'Entry / UI',
          core: 'Core / Agent Logic',
          ai: 'AI / LLM Layer',
          integration: 'Integrations & Clients',
          data: 'Data & Storage',
          other: 'Other',
        };
        const kf = (data.key_files || []).filter(f =>
          !/^tests?\//i.test(f.path) && f.path !== '__init__.py'
        );
        if (kf.length) {
          kf.forEach(f => {
            const layer = LAYER_LABEL[f.layer] || f.layer;
            const purpose = (f.purpose || f.path).replace(/\|/g, '\\|');
            L.push(`| \`${f.path}\` | ${layer} | ${purpose} |`);
          });
        } else {
          // Fallback: use module list.
          (data.modules || [])
            .filter(m => !/^tests?$/i.test(m))
            .slice(0, 8)
            .forEach(m => L.push(`| \`${m}\` | Core / Domain | ${m} module |`));
        }
      }
      L.push('');

      // Tech Stack & Integrations
      L.push('## Tech Stack & Integrations', '');
      {
        const fwLine = data.summary.split('\n').find(l => /frameworks/i.test(l)) || '';
        const fwRaw = plainText(fwLine.replace(/^frameworks.*?:/i, '')).trim();
        const eiLine = data.summary.split('\n').find(l => /external integrations/i.test(l)) || '';
        const eiRaw = plainText(eiLine.replace(/^external integrations.*?:/i, '')).trim();

        // Merge both sources, deduplicate on first word.
        const mentioned = new Set();
        const addTech = item => {
          const key = item.trim().split(' ')[0].toLowerCase();
          if (item.trim() && !mentioned.has(key)) {
            L.push(`- ${item.trim()}`);
            mentioned.add(key);
            mentioned.add(item.trim().toLowerCase());
          }
        };
        if (fwRaw) fwRaw.split(',').forEach(s => addTech(s.trim()));
        if (eiRaw) eiRaw.split(',').forEach(s => addTech(s.trim()));
        if (mentioned.size === 0) {
          const primaryLang = Object.entries(data.languages || {})
            .sort((a, b) => b[1] - a[1])[0];
          if (primaryLang) L.push(`- ${primaryLang[0]} (primary language)`);
        }
      }
      L.push('');

      // Quickstart
      L.push('## Quickstart', '');
      {
        const eps = (data.entry_points || []).slice(0, 2);
        L.push('```bash');
        L.push('pip install -e .');
        if (eps.length) {
          eps.forEach(ep => L.push(`python ${ep}`));
        } else {
          L.push('# See project documentation for run commands');
        }
        L.push('```');
      }
      L.push('');

      // Latest Merge Update
      L.push('## Latest Merge Update', '');
      {
        const cf = data.changed_files || [];
        if (cf.length) {
          L.push(`The most recent merge touched ${cf.length} file(s):`);
          L.push('');
          cf.slice(0, 8).forEach(f => L.push(`- \`${f}\``));
          if (cf.length > 8) L.push(`- _…and ${cf.length - 8} more_`);
        } else {
          L.push('_No merge commit found, or no files changed in the latest merge._');
        }
      }
      L.push('');

      L.push('<!-- GITGAZER:END -->');
      return L.join('\n');
    }

    // ── Language bar chart ────────────────────────────────────────────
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
            <span class="text-ghost-300">${escHtml(lang)}</span>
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

    // ── Mermaid sanitising ────────────────────────────────────────────
    // Normalises LLM-generated diagrams before they reach the renderer:
    //   1. Splits semicolon-concatenated tokens onto separate lines (only
    //      OUTSIDE double quotes); stray `end` tokens left over from a
    //      class/classDef/style line are dropped.
    //   2. Expands `class a,b,c Name` into one `class` line per node.
    //   3. Strips trailing semicolons.
    //   4. Forces classDef/style fills into the dark palette (known layer
    //      names get the canonical colours; any light fill is darkened).
    //   5. Removes `class X Y` lines where Y is not a declared classDef.
    //   6. With { stripStyling: true }, drops ALL class/classDef/style lines.

    // Split `s` on `sep`, ignoring separators inside double quotes.
    function splitOutsideQuotes(s, sep = ';') {
      const parts = [];
      let buf = '';
      let inQuote = false;
      for (const ch of s) {
        if (ch === '"') inQuote = !inQuote;
        if (ch === sep && !inQuote) {
          parts.push(buf);
          buf = '';
        } else {
          buf += ch;
        }
      }
      parts.push(buf);
      return parts;
    }

    // True when a #rgb / #rrggbb colour is perceptually light.
    function isLightColor(hex) {
      let h = hex.replace('#', '');
      if (h.length === 3) h = h.split('').map(c => c + c).join('');
      if (h.length !== 6) return false;
      const [r, g, b] = [0, 2, 4].map(i => parseInt(h.slice(i, i + 2), 16));
      return (0.299 * r + 0.587 * g + 0.114 * b) / 255 > 0.55;
    }

    function sanitizeMermaid(src, { stripStyling = false } = {}) {
      if (!src || !src.trim()) return src;

      const P = {
        entry:       'fill:#3730a3,stroke:#818cf8,color:#f8fafc',
        core:        'fill:#0e4d6e,stroke:#38bdf8,color:#f8fafc',
        ai:          'fill:#5b21b6,stroke:#a78bfa,color:#f8fafc',
        integration: 'fill:#92400e,stroke:#fbbf24,color:#f8fafc',
        data:        'fill:#064e3b,stroke:#34d399,color:#f8fafc',
        other:       'fill:#1e293b,stroke:#94a3b8,color:#f8fafc',
        changed:     'fill:#f90,stroke:#c60,color:#000',
      };
      const DARK_PALETTE = {
        entrylayer: P.entry,
        corelayer: P.core,
        ailayer: P.ai,
        integrationlayer: P.integration,
        datalayer: P.data,
        otherlayer: P.other,
        ...P,
      };
      const FALLBACK_DARK = P.other;
      const LIGHT_NAMES =
        /^(white|yellow|pink|lightyellow|lightblue|lightgreen|lightgrey|lightgray|beige|ivory)$/i;

      // Force any light-filled style into the dark palette.
      const darken = styleStr => {
        const fill = /fill\s*:\s*(#[0-9a-fA-F]{3,6}|[a-z]+)/i.exec(styleStr);
        const fillVal = fill ? fill[1] : null;
        const light =
          !fillVal ||
          LIGHT_NAMES.test(fillVal) ||
          (fillVal.startsWith('#') && isLightColor(fillVal));
        return light ? FALLBACK_DARK : styleStr;
      };

      // Pass 1: split on ';' only OUTSIDE quotes.
      const pass1 = [];
      for (const rawLine of src.split('\n')) {
        const indent = rawLine.match(/^(\s*)/)[1];
        const stripped = rawLine.trim();
        const parts = splitOutsideQuotes(stripped).map(p => p.trim()).filter(Boolean);
        if (parts.length <= 1) {
          pass1.push(rawLine.replace(/;\s*$/, ''));
          continue;
        }
        const isStyling = /^(class|classdef|style)\s/.test(stripped.toLowerCase());
        for (const p of parts) {
          if (p === 'end' && isStyling) continue;
          pass1.push(indent + p);
        }
      }

      // Pass 2: expand class lists, recolour classDef / style.
      const pass2 = [];
      const CLASS_STMT_RE = /^class\s+([A-Za-z0-9_,]+)\s+([A-Za-z0-9_]+)\s*$/;
      const CLASSDEF_RE = /^(classDef\s+)(\S+)(\s+)(.*)$/i;
      const STYLE_RE = /^(style\s+)(\S+)(\s+)(.*)$/i;
      for (const rawLine of pass1) {
        const indent = rawLine.match(/^(\s*)/)[1];
        const s = rawLine.trim().replace(/;$/, '');
        const lower = s.toLowerCase();

        if (stripStyling && /^(classdef|class|style)\s/.test(lower)) continue;

        if (lower.startsWith('classdef ')) {
          const m = CLASSDEF_RE.exec(s);
          if (m) {
            const known = DARK_PALETTE[m[2].toLowerCase()];
            pass2.push(`${indent}${m[1]}${m[2]}${m[3]}${known || darken(m[4])}`);
          } else {
            pass2.push(indent + s);
          }
          continue;
        }
        if (lower.startsWith('style ')) {
          const m = STYLE_RE.exec(s);
          pass2.push(m ? `${indent}${m[1]}${m[2]}${m[3]}${darken(m[4])}` : indent + s);
          continue;
        }
        if (lower.startsWith('class ')) {
          const cm = CLASS_STMT_RE.exec(s);
          if (cm && cm[1].includes(',')) {
            cm[1].split(',').map(x => x.trim()).filter(Boolean)
              .forEach(n => pass2.push(`${indent}class ${n} ${cm[2]}`));
          } else {
            pass2.push(indent + s);
          }
          continue;
        }
        pass2.push(rawLine);
      }

      // Pass 3/4: drop class assignments to undeclared classes.
      const declared = new Set(['changed']);
      for (const l of pass2) {
        const m = /^\s*classDef\s+(\S+)/i.exec(l);
        if (m) declared.add(m[1]);
      }
      return pass2
        .filter(l => {
          const m = /^\s*class\s+\S+\s+(\S+)\s*$/i.exec(l);
          return !(m && !declared.has(m[1]));
        })
        .join('\n');
    }

    // ── Render Mermaid ────────────────────────────────────────────────
    // Deterministic safe fallback shown when every other attempt fails.
    const FALLBACK_DIAGRAM = `flowchart LR
    Entry["Entry / UI"]
    Core["Core Logic"]
    AI["AI / LLM Layer"]
    Integrations["Integrations"]
    Entry --> Core
    Core --> AI
    Core --> Integrations
    classDef entryLayer fill:#3730a3,stroke:#818cf8,color:#f8fafc
    classDef coreLayer fill:#0e4d6e,stroke:#38bdf8,color:#f8fafc
    classDef aiLayer fill:#5b21b6,stroke:#a78bfa,color:#f8fafc
    classDef integrationLayer fill:#92400e,stroke:#fbbf24,color:#f8fafc
    class Entry entryLayer
    class Core coreLayer
    class AI aiLayer
    class Integrations integrationLayer`;

    // Try to render `src`; returns the SVG string, or null on any failure.
    async function tryRender(src) {
      const id = 'gg-diagram-' + (++_renderSeq); // unique id every attempt
      try {
        await mermaid.parse(src);
        const { svg } = await mermaid.render(id, src);
        return svg;
      } catch (err) {
        console.warn('Mermaid render failed:', err && err.message);
        return null;
      } finally {
        // Remove any leftover temp/error nodes Mermaid dropped into <body>.
        document.getElementById(id)?.remove();
        document.getElementById('d' + id)?.remove();
      }
    }

    async function renderMermaid(diagramSrc) {
      const container = document.getElementById('mermaid-output');
      container.innerHTML = '';

      // Tier 1: the diagram as given.
      let svg = await tryRender(diagramSrc);
      // Tier 2: same diagram with all styling removed.
      if (!svg) svg = await tryRender(sanitizeMermaid(diagramSrc, { stripStyling: true }));
      // Tier 3: generic stub.
      if (!svg) svg = await tryRender(FALLBACK_DIAGRAM);

      if (svg) {
        container.innerHTML = svg;
      } else {
        container.innerHTML =
          '<p class="text-ghost-500 text-xs p-4">Diagram could not be rendered.</p>';
      }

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
      ['summary-section', 'modules-section', 'langs-section',
       'eps-section', 'readme-section'].forEach(hide);
      hide('diagram-container');
      hide('ai-badge');
      show('empty-state');

      const githubToken = document.getElementById('github-token').value.trim();
      const llmProvider = document.getElementById('llm-provider').value;
      const apiKey = document.getElementById('api-key').value.trim();

      try {
        const res = await fetch('/analyse', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            url,
            github_token: githubToken,
            llm_provider: llmProvider,
            api_key: apiKey,
          }),
        });

        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: res.statusText }));
          throw new Error(err.detail || `HTTP ${res.status}`);
        }

        const data = await res.json();

        // --- Summary ---
        document.getElementById('repo-label').textContent = data.repo_name;

        // Prefer the LLM-enhanced Overview prose; otherwise strip markdown
        // markers from the deterministic summary for readability.
        let displaySummary = '';
        const enhancedTrim = (data.enhanced_summary || '').trim();
        if (enhancedTrim) {
          const overviewMatch = enhancedTrim.match(
            /## Overview\s*\n([\s\S]*?)(?=\n## |\n```mermaid|$)/
          );
          if (overviewMatch) {
            displaySummary = overviewMatch[1]
              .replace(/```[\s\S]*?```/g, '')    // strip inner code fences
              .replace(/^\s*[-*]\s+/gm, '')      // strip bullet markers
              .replace(/\*\*([^*]+)\*\*/g, '$1') // unbold
              .replace(/`([^`]+)`/g, '$1')       // un-code-span
              .replace(/\n{3,}/g, '\n\n')        // collapse blank lines
              .trim();
          } else {
            displaySummary = enhancedTrim
              .replace(/^## \w.*$/gm, '')
              .trim()
              .slice(0, 400);
          }
        } else {
          displaySummary = (data.summary || '')
            .replace(/^#{1,3} .+$/gm, '')
            .replace(/\*\*([^*]+)\*\*/g, '$1')
            .replace(/`([^`]+)`/g, '$1')
            .trim();
        }
        document.getElementById('summary-text').textContent = displaySummary;
        if (enhancedTrim) show('ai-badge');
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
        // Use the LLM's Mermaid block when it is a valid flowchart (after
        // sanitising); otherwise fall back to the deterministic diagram.
        let diagramSrc = data.diagram;
        if (enhancedTrim) {
          const mermaidMatch = enhancedTrim.match(/```mermaid\s*([\s\S]*?)```/);
          if (mermaidMatch) {
            const llmDiagram = mermaidMatch[1].trim();
            if (llmDiagram && /^flowchart\s+\w+/i.test(llmDiagram)) {
              diagramSrc = sanitizeMermaid(llmDiagram);
            }
          }
        }
        await renderMermaid(diagramSrc);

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
