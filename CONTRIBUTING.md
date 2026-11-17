# Contributing to Untitled Fiction Studio

Thank you for your interest in **Untitled Fiction Studio**.

## Core Invariants

Before opening a pull request, please ensure your changes preserve the studio's design rules:

1. **AI for Reportage, Not Taste:** Never weaken the deterministic checks in [`studio_harness/guardrails.py`](studio_harness/guardrails.py), [`studio_harness/tracing_lenses.py`](studio_harness/tracing_lenses.py), or [`studio_harness/change_notes.py`](studio_harness/change_notes.py). The studio must never rewrite prose, grade writing, or offer prescriptive advice.
2. **Clean-Room Isolation:** Reading sheets see only the draft text; change summaries see only the two versions being compared. Writer notes and the Cut & Seed Drawer must never be sent to any model.
3. **Zero External Runtime Dependencies:** The backend (`studio_harness/`) uses only the Python 3.10+ standard library. Do not add third-party PyPI runtime dependencies.
4. **Atomic File-First Persistence:** All disk writes must use `atomic_write_text()` or `atomic_write_json()` in [`studio_harness/workspace.py`](studio_harness/workspace.py).
5. **Quiet Interface Discipline (`static/index.html`):** Keep tracing-paper sheets off by default, preserve WCAG AA contrast across both Obsidian (`#000000`) and Daylight (`#f6f3eb`), and never leak raw coordinate codes (`[P1.S2]`) into user-facing text.

## Verification

Run the test suite and macOS bundle check before submitting a PR:

```bash
bash packaging/macos/build_macos_app.sh
PYTHONPATH=. python3 -m unittest discover -s tests -v
PYTHONPATH=. python3 -m studio_harness.macos_app --check-only
```

## Security & Privacy
- Never commit `studio-config.json` or any file containing an API key.
- Keep default server binding on `127.0.0.1`.
