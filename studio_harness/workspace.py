"""Workspace resolution, atomic file I/O, version ID normalisation, and ~/Documents/StoryStudio bootstrapper."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
from typing import Any, Optional


def atomic_write_text(path: Path, content: str, mode: Optional[int] = None) -> None:
    """Atomically writes UTF-8 text to `path` via a temp file + fsync + os.replace."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent),
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        if mode is not None:
            try:
                os.fchmod(fd, mode)
            except (AttributeError, OSError):
                pass
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        if mode is not None:
            try:
                os.chmod(tmp_path, mode)
            except OSError:
                pass
        os.replace(str(tmp_path), str(path))
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def atomic_write_json(path: Path, payload: Any, indent: int = 2, mode: Optional[int] = None) -> None:
    """Atomically serialises `payload` as formatted UTF-8 JSON to `path`."""
    raw = json.dumps(payload, indent=indent, ensure_ascii=False) + "\n"
    atomic_write_text(path, raw, mode=mode)


def resolve_within(base_dir: Path, target_path: Path) -> Path:
    """Resolves `target_path` and guarantees it remains strictly inside `base_dir` (blocks traversal & symlink escapes)."""
    base = Path(base_dir).resolve()
    candidate = Path(target_path).resolve()
    try:
        candidate.relative_to(base)
    except ValueError as exc:
        raise ValueError("Path escapes workspace boundary.") from exc
    return candidate


def secure_app_config_dir() -> Path:
    """Returns a private OS app-support directory outside ~/Documents (never synced to iCloud Drive)."""
    override = os.environ.get("STUDIO_CONFIG_DIR")
    if override:
        cfg_dir = Path(override).expanduser()
    elif sys.platform == "darwin":
        cfg_dir = Path.home() / "Library" / "Application Support" / "UntitledFictionStudio"
    else:
        xdg = os.environ.get("XDG_CONFIG_HOME")
        cfg_dir = (Path(xdg).expanduser() if xdg else Path.home() / ".config") / "untitled-fiction-studio"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(cfg_dir, 0o700)
    except OSError:
        pass
    return cfg_dir


def normalize_version_id(version_id: Optional[str]) -> Optional[str]:
    """Strictly normalises UI or disk version strings ('v1', '1', 'v001') to canonical format ('v001').

    Returns None for any input that does not match a positive numeric version (prevents path traversal).
    """
    if not version_id:
        return None
    s = str(version_id).strip().lower()
    m = re.match(r"^v?0*([1-9]\d{0,5})$", s)
    if m:
        return f"v{int(m.group(1)):03d}"
    return None


def format_version_label(version_id: Optional[str]) -> str:
    """Strictly formats canonical 'v001' into concise UI label 'v1' (defaults to 'v1' on invalid input)."""
    if not version_id:
        return "v1"
    s = str(version_id).strip().lower()
    m = re.match(r"^v?0*([1-9]\d{0,5})$", s)
    if m:
        return f"v{int(m.group(1))}"
    return "v1"


def slugify_title(title: str) -> str:
    """Converts a piece title into a clean kebab-case directory slug."""
    s = re.sub(r"[^a-z0-9]+", "-", str(title or "").strip().lower()).strip("-")
    return (s or "untitled-piece")[:90]


def sanitize_piece_slug(slug: Optional[str]) -> str:
    """Sanitises a piece slug and prevents path traversal outside `pieces/`."""
    if not slug:
        return "untitled"
    cleaned = re.sub(r"[^a-z0-9_-]+", "-", str(slug).strip().lower()).strip("-")
    return (cleaned or "untitled")[:100]


def find_seed_workspace_dir() -> Optional[Path]:
    """Locates the bundled canonical `story-studio` seed directory across dev and macOS .app layouts."""
    candidates = []
    env_seed = os.environ.get("STUDIO_SEED_DIR")
    if env_seed:
        candidates.append(Path(env_seed).expanduser())

    here = Path(__file__).resolve().parent
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "story-studio-seed")
        candidates.append(Path(meipass) / "story-studio")

    candidates.extend(
        [
            here.parent / "story-studio-seed",
            here.parent / "story-studio",
            here.parent.parent / "Resources" / "story-studio-seed",
            here.parent.parent / "Resources" / "story-studio",
            Path.cwd() / "story-studio",
        ]
    )
    for c in candidates:
        if c.exists() and (c / "pieces").exists():
            return c
    return None


def bootstrap_workspace_if_needed(target_dir: Path, seed_dir: Optional[Path] = None) -> Path:
    """Initialises `target_dir` (e.g., ~/Documents/StoryStudio) without overwriting user files."""
    target_dir = Path(target_dir).expanduser().resolve()
    seed = Path(seed_dir).expanduser().resolve() if seed_dir else find_seed_workspace_dir()

    target_dir.mkdir(parents=True, exist_ok=True)
    dest_pieces = target_dir / "pieces"
    dest_pieces.mkdir(parents=True, exist_ok=True)

    if seed and seed.exists() and seed != target_dir:
        existing_pieces = [p for p in dest_pieces.iterdir() if p.is_dir() and not p.name.startswith(".")]
        seed_pieces = seed / "pieces"
        if not existing_pieces and not (dest_pieces / ".trash").exists() and seed_pieces.exists():
            for item in seed_pieces.rglob("*"):
                rel = item.relative_to(seed_pieces)
                dest = dest_pieces / rel
                if item.is_dir():
                    dest.mkdir(parents=True, exist_ok=True)
                elif not dest.exists():
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(item, dest)

    # Ensure at least one clean 'untitled' starter piece exists if pieces directory is empty and not trashed
    existing_pieces = [p for p in dest_pieces.iterdir() if p.is_dir() and not p.name.startswith(".")]
    if not existing_pieces and not (dest_pieces / ".trash").exists():
        untitled_dir = dest_pieces / "untitled"
        (untitled_dir / "versions").mkdir(parents=True, exist_ok=True)
        atomic_write_text(untitled_dir / "draft.md", "")
        atomic_write_text(untitled_dir / "versions" / "v001.md", "")
        atomic_write_json(untitled_dir / "seeds.json", [])

    return target_dir


def resolve_workspace_dir(explicit_dir: str | Path | None = None) -> Path:
    """Resolves the active StoryStudio workspace path across CLI, server, and macOS .app environments."""
    if explicit_dir:
        return bootstrap_workspace_if_needed(Path(explicit_dir).expanduser())

    env_dir = os.environ.get("STUDIO_WORKSPACE_DIR")
    if env_dir:
        return bootstrap_workspace_if_needed(Path(env_dir).expanduser())

    is_frozen = getattr(sys, "frozen", False) or (".app/Contents/" in str(Path(__file__).resolve()))
    is_desktop = os.environ.get("STUDIO_DESKTOP_APP") == "1" or is_frozen
    if is_desktop:
        return bootstrap_workspace_if_needed(Path.home() / "Documents" / "StoryStudio")

    here_repo = Path(__file__).resolve().parent.parent / "story-studio"
    if here_repo.exists():
        return bootstrap_workspace_if_needed(here_repo)

    cwd_repo = Path.cwd() / "story-studio"
    if cwd_repo.exists():
        return bootstrap_workspace_if_needed(cwd_repo)

    return bootstrap_workspace_if_needed(Path.home() / "Documents" / "StoryStudio")
