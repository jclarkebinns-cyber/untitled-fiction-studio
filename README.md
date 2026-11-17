# Untitled Fiction Studio

**A file-first fiction drafting studio built on one rule: AI for reportage, not taste.**

Untitled Fiction Studio is a quiet local writing environment for drafting and revising literary fiction without an AI trying to ghostwrite, smooth, grade, or coach your prose. It stores everything as plain text on your own disk, runs with zero third-party Python dependencies, and keeps AI strictly off the page until you ask for a reading sheet.

When you do ask, the studio lays thin, passive **tracing-paper sheets** directly over your editable draft — showing structure, voices, time shifts, open ends, or literal continuity slips, never offering advice, scores, or replacement lines.

---

## Core Principles

1. **AI for reportage, not taste:** Every reading sheet names what is visibly on the page and stops. Code-level guardrails reject praise, grading, rewrite suggestions, advice, seminar jargon, and invented quotes.
2. **Off by default, visibly passive:** Drafting and the structural **Skeleton** sheet work completely offline with no API key. AI sheets never run automatically, never pop up uninvited, and stay hidden until you click one.
3. **Edit straight on the page:** Laying a sheet over your draft never locks you into a read-only mode. The first edit on top of a frozen table version automatically branches into the next version (`v2`, `v3`…) so your earlier draft stays intact while your cursor never moves.
4. **Honest versions & your own notes:** Compare any two versions with sentence-level diffing, keep per-version proofreading notes that carry forward into each new version, stash cut lines in the **Cut & Seed Drawer**, and ask for an optional 3–4 sentence non-judgemental write-up of what changed.
5. **100% local files, Bring Your Own Key:** Plain Markdown and JSON files on your disk, automatic backups on every save, 1-click `.md` and Standard Manuscript Format (`.rtf`) export, and direct BYOK support for Google Gemini, Anthropic Claude, OpenAI, or local Ollama.

---

## Tracing-Paper Lenses

Click **put on the table →** (or **table** in the top bar) to open the tracing-paper strip above your draft. All five sheets start off until you pick one:

| Sheet | How it runs | What it shows |
|---|---|---|
| **Skeleton** | Offline, pure code (live as you type) | Dims middle sentences in each paragraph so opening and closing lines stand out, with a quiet margin bar for each paragraph's share of the page. |
| **Voices** | On-demand AI + code checks | Softly tints stretches of person, address, and quoted speech, noting ambiguous lines lightly without calling them errors. |
| **Time** | On-demand AI + code checks | Keeps the base tense plain and softly marks brief looks back, tense shifts, and jumps ahead. |
| **Open ends** | On-demand AI + code checks | Quietly marks broken-off sentences and unanswered questions left hanging on the page. |
| **Slips** | On-demand AI + code checks | Stays silent unless two literal facts clash (names, pronouns, dates, or timeline — never metaphor), linking the two exact phrases. |

Each sheet opens with one or two calm studio-voice sentences using everyday fractions (*about a third*, *nearly half*) rather than telemetry or scores.

---

## Studio Surfaces

- **The Desk (`desk`):** Pure `#000000` obsidian ground with a 1-click `#f6f3eb` warm daylight paper toggle and four metal accents (`silver`, `platinum`, `rose-gold`, `copper`). Instant `+` version snapshots, sentence-level `compare`, crash-safe `.trash/` undo for deleted pieces and versions, automatic local backups, and `.md` / `.rtf` export.
- **Tracing Paper (`table`):** Centred light-table strip directly over the live editor, with 1-shot sheet preparation, disk caching per version, live offset tracking as you type, and automatic branching on first edit.
- **Notes (`notes`):** Your own proofreading notes for each version (carried forward when you create a new version), paired with an optional, on-demand plain write-up of what changed since the previous version.
- **Cut & Seed Drawer (`drawer`):** Lift selected sentences out of the draft (`Cmd/Ctrl + Shift + X`) with version and paragraph provenance so the page stays taut without losing phrasing, or jot sensory seeds for later. Anything in the Drawer and Notes stays completely invisible to the AI.

---

## Quickstart

### Prerequisites
- **Python 3.10+** (standard library only — zero `pip` packages required).
- **Optional BYOK API Key** for Google Gemini, Anthropic Claude, OpenAI, or a local Ollama server (`http://127.0.0.1:11434`). Drafting, versions, compare, notes, Drawer, export, and the **Skeleton** lens all work offline with no key.

### Run Locally (macOS & Linux)

```bash
git clone https://github.com/jclarkebinns-cyber/untitled-fiction-studio.git
cd untitled-fiction-studio

# Start the local studio server on http://127.0.0.1:8765
python3 -m studio_harness.server
```

Open `http://127.0.0.1:8765` in your browser. To enable the four AI tracing-paper sheets and change summaries, click **`ai key (add)`** in the bottom-right corner, pick your provider, click **`list models ↺`**, and save. Your key is stored locally in `studio-config.json` (git-ignored) and never leaves your machine except to call your chosen provider.

You can also install the CLI entrypoints in editable mode:

```bash
pip install -e .
untitled-studio --port 8765
```

### Build the Native macOS Desktop App (`.app`)

On macOS, you can build a standalone Cocoa + `WKWebView` desktop application (`dist/Untitled Fiction Studio.app`) with zero external dependencies:

```bash
bash packaging/macos/build_macos_app.sh
open "dist/Untitled Fiction Studio.app"
```

When Xcode Command Line Tools (`clang`) are present, the script compiles the native Objective-C host ([`packaging/macos/macos_native_window.m`](packaging/macos/macos_native_window.m)) directly into the bundle; otherwise [`studio_harness/macos_app.py`](studio_harness/macos_app.py) bridges to `AppKit` and `WebKit` via Python `ctypes`. On launch, the desktop app stores manuscripts in `~/Documents/StoryStudio`.

---

## Keyboard Shortcuts

| Shortcut | Action |
|---|---|
| `Cmd/Ctrl + Shift + X` | Cut selected text on the Desk into the **Cut & Seed Drawer** |
| `Escape` | Close open popovers, panels, active tracing-paper sheet, or diff view |
| `Cmd/Ctrl + 1` | Desk (macOS desktop app) |
| `Cmd/Ctrl + 2` | Tracing Paper (macOS desktop app) |
| `Cmd/Ctrl + 3` | Notes & Changes (macOS desktop app) |
| `Cmd/Ctrl + 4` | Cut & Seed Drawer (macOS desktop app) |
| `Cmd/Ctrl + S` | Save draft immediately (macOS desktop app) |
| `Cmd/Ctrl + N` | New piece (macOS desktop app) |
| `Cmd/Ctrl + Shift + N` | New version snapshot (macOS desktop app) |
| `Cmd/Ctrl + Shift + D` | Toggle Obsidian / Daylight theme (macOS desktop app) |
| `Cmd/Ctrl + Shift + M` | Cycle accent metal (macOS desktop app) |

---

## Architecture

```text
untitled-fiction-studio/
├── studio_harness/
│   ├── models.py          # Typed dataclasses for manuscript profiling and diffs
│   ├── workspace.py       # Atomic file I/O (mkstemp + fsync + replace), slug sanitisation, bootstrapper
│   ├── profiler.py        # Dialogue/ellipsis/honorific-safe sentence indexer & cross-version diff
│   ├── guardrails.py      # Deterministic quote verification, anti-grading/advice/jargon checks
│   ├── llm_providers.py   # Zero-dependency BYOK client (Gemini, Anthropic, OpenAI, Ollama) + model discovery
│   ├── tracing_lenses.py  # Offline Skeleton + Voices, Time, Open ends, Slips (single & 1-shot bundle)
│   ├── change_notes.py    # Code-made diff + optional short non-judgemental 'what changed' write-up
│   ├── session.py         # File-first session manager: pieces, versions, notes, Drawer, backups, exports, caches
│   ├── server.py          # ThreadingHTTPServer & REST API
│   ├── macos_app.py       # Native macOS Cocoa + WKWebView launcher
│   ├── cli.py             # Terminal runner for tracing-paper sheets and change summaries
│   └── static/index.html  # Single-file Desk, Light-Table, Compare, Notes & Drawer UI
├── packaging/macos/       # Native macOS .app bundle build script & Objective-C host
├── story-studio/          # Clean starter workspace (plain Markdown & JSON)
└── tests/                 # Offline unit & HTTP integration test suite
```

## Running Tests

```bash
PYTHONPATH=. python3 -m unittest discover -s tests -v
```

## Licence

MIT — see [`LICENSE`](LICENSE).
