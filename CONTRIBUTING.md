# Contributing to Untitled Fiction Studio

Thank you for your interest in **Untitled Fiction Studio**.

## Core Invariants

Before opening a pull request, please ensure your changes preserve the studio's design rules:

1. **Zero AI, Zero Network Calls:** Do not add LLM integrations, API key prompts, or outbound network calls. Manuscripts stay on the writer's disk as plain Markdown and JSON so writers can bring them to whichever external tools they choose.
2. **Zero External Runtime Dependencies:** The backend (`studio_harness/`) uses only the Python 3.10+ standard library. Do not add third-party PyPI runtime dependencies.
3. **Atomic File-First Persistence:** All disk writes must use `atomic_write_text()` or `atomic_write_json()` in [`studio_harness/workspace.py`](studio_harness/workspace.py).
4. **Quiet Interface Discipline (`static/index.html`):** Keep overlays off by default, preserve WCAG AA contrast across both Obsidian (`#000000`) and Daylight (`#f6f3eb`), and never leak raw coordinate codes (`[P1.S2]`) into user-facing text.

## Verification

Run the test suite and macOS bundle check before submitting a PR:

```bash
bash packaging/macos/build_macos_app.sh
PYTHONPATH=. python3 -m unittest discover -s tests -v
PYTHONPATH=. python3 -m studio_harness.macos_app --check-only
```

## Security & Privacy
- Keep default server binding on `127.0.0.1`.
- Never commit local manuscript backups or `.trash/` folders.
