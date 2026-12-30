# Untitled Fiction Studio

**A quiet, local, file-first provenance writing studio — zero AI, zero network calls.**

Untitled Fiction Studio is a distraction-free environment for drafting and revising literary fiction. It stores everything as plain Markdown and JSON on your own disk, runs with zero third-party Python dependencies, and keeps a clean record of how every piece evolves over time — versions, sentence-level diffs, cut lines with their origin, and your own proofreading notes.

Because your manuscripts are just plain files on disk, you stay completely in control: draft here without noise, and if you ever want to bring a piece to your own external tools, models, agents, or editing workflows, the files are already yours.

---

## Core Principles

1. **Zero AI, zero network calls:** No API keys, no model pickers, no ghostwriting, no unsolicited advice, and no prose sent anywhere. Everything runs locally and offline.
2. **Focus on the words:** A quiet `#000000` obsidian ground with a 1-click `#f6f3eb` warm daylight paper toggle and four restrained metal accents (`silver`, `platinum`, `rose-gold`, `copper`).
3. **Provenance by default:** Snapshot versions (`v1`, `v2`, `v3`…), compare any two versions with sentence-level diffing, automatically branch into the next version when editing on top of a frozen snapshot, and keep crash-safe `.trash/` undo for deleted pieces and versions.
4. **Honest cuts & notes:** Lift selected lines into the **Cut & Seed Drawer** (`Cmd/Ctrl + Shift + X`) with version and paragraph provenance so the page stays taut without losing phrasing. Per-version proofreading notes carry forward whenever you create a new version.
5. **Plain files on disk:** Automatic local Markdown backups on every save and 1-click clean `.md` and Standard Manuscript Format (`.rtf`) exports.

---

## Studio Surfaces

- **The Desk (`desk`):** Centred distraction-free editor with obsidian/daylight themes, word count, instant `+` version snapshots, sentence-level `compare`, crash-safe `.trash/` undo, automatic backups in `backups/`, and `.md` / `.rtf` export.
- **Table / Skeleton (`table`):** Pure-code, offline structural view directly over the live editor. Dims middle sentences in each paragraph so opening and closing lines stand out, with a quiet proportion bar per paragraph and a jump ribbon for longer drafts. Editing on a frozen table snapshot automatically branches into the next version (`v2`, `v3`…) so your earlier draft stays intact.
- **Notes & History (`notes`):** Your own proofreading notes for each version (carried forward on new versions), paired with a plain word-count delta and a 1-click link into `compare`.
- **Cut & Seed Drawer (`drawer`):** Stash cut lines with their version and paragraph provenance, or jot sensory seeds for later, and re-insert any saved fragment at the cursor with one click.

---

## Quickstart

### Prerequisites
- **Python 3.10+** (standard library only — zero `pip` packages required).

### Run Locally (macOS & Linux)

```bash
git clone https://github.com/jclarkebinns-cyber/untitled-fiction-studio.git
cd untitled-fiction-studio

# Start the local studio server on http://127.0.0.1:8765
python3 -m studio_harness.server
```

Open `http://127.0.0.1:8765` in your browser. Everything works completely offline.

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

### Optional Cloud Sync (Bring Your Own Firebase)

By default the studio runs 100% offline with zero network calls. If you also want to draft from Chrome on a locked-down machine and automatically sync with your offline-first MacBook `.app` (including plane mode and conflict-safe version snapshots), you can connect **your own** Firebase / Google Cloud project so you control your data and budget — see [`CLOUD_SYNC.md`](CLOUD_SYNC.md).

---

## Keyboard Shortcuts

| Shortcut | Action |
|---|---|
| `Cmd/Ctrl + Shift + X` | Cut selected text on the Desk into the **Cut & Seed Drawer** |
| `Escape` | Close open popovers, panels, Skeleton overlay, or diff view |
| `Cmd/Ctrl + 1` | Desk (macOS desktop app) |
| `Cmd/Ctrl + 2` | Skeleton / Table (macOS desktop app) |
| `Cmd/Ctrl + 3` | Notes & History (macOS desktop app) |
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
│   ├── tracing_lenses.py  # Pure-code offline Skeleton lens (paragraph shares & open/close offsets)
│   ├── session.py         # File-first session manager: pieces, versions, notes, Drawer, backups, exports
│   ├── server.py          # Local ThreadingHTTPServer & REST API (127.0.0.1)
│   ├── macos_app.py       # Native macOS Cocoa + WKWebView launcher
│   ├── cli.py             # Offline terminal runner for Skeleton view
│   └── static/index.html  # Single-file Desk, Skeleton, Compare, Notes & Drawer UI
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
