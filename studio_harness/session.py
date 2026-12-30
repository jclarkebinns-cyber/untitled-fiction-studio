"""Session manager for Untitled Fiction Studio: pieces, versions, notes, drawer, backups, exports, and offline Skeleton view."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import threading
import time
from typing import Dict, List, Optional, Tuple

from .profiler import build_cold_profile, build_diff_profile
from .tracing_lenses import LENS_IDS, build_skeleton_lens
from .workspace import (
    atomic_write_json,
    atomic_write_text,
    format_version_label,
    normalize_version_id,
    resolve_within,
    resolve_workspace_dir,
    sanitize_piece_slug,
    slugify_title,
)


class StudioSessionManager:
    """Manages local pieces, version snapshots, writer notes, Cut & Seed Drawer, backups, exports, and Skeleton."""

    def __init__(self, workspace_dir: str | Path | None = None):
        self.workspace_dir = resolve_workspace_dir(workspace_dir)
        self.pieces_dir = self.workspace_dir / "pieces"
        self.backups_dir = self.workspace_dir / "backups"
        self.backups_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._deleted_versions_cache: Dict[str, dict] = {}
        self._deleted_piece_cache: Optional[dict] = None

    # ------------------------------------------------------------------
    # Paths & local backups
    # ------------------------------------------------------------------

    def _piece_dir(self, slug: str) -> Path:
        clean_slug = sanitize_piece_slug(slug)
        return resolve_within(self.pieces_dir, self.pieces_dir / clean_slug)

    def _mirror_local_backup(self, slug: str, version_id: str, text: str) -> dict:
        """Silently mirrors human-readable plain Markdown backups to `<workspace_dir>/backups/`."""
        self.backups_dir.mkdir(parents=True, exist_ok=True)
        clean_slug = sanitize_piece_slug(slug)
        v_norm = normalize_version_id(version_id) or "v001"
        v_lbl = format_version_label(v_norm)
        title = clean_slug.replace("-", " ").title()
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        words = len((text or "").split())
        header = f"<!-- Untitled Fiction Studio Backup | {title} ({v_lbl}) | {words} words | {ts} -->\n\n# {title}\n\n"
        body = (text or "").strip() + "\n"
        version_backup = resolve_within(self.backups_dir, self.backups_dir / f"{clean_slug}--{v_norm}.md")
        latest_backup = resolve_within(self.backups_dir, self.backups_dir / f"{clean_slug}--latest.md")
        atomic_write_text(version_backup, header + body)
        atomic_write_text(latest_backup, header + body)
        return {
            "backup_dir": str(self.backups_dir),
            "latest_file": latest_backup.name,
            "version_file": version_backup.name,
            "timestamp": ts,
        }

    def _notes_path(self, slug: str, version_id: str) -> Path:
        v_norm = normalize_version_id(version_id)
        if not v_norm:
            raise ValueError("Invalid version identifier.")
        pdir = self._piece_dir(slug)
        return resolve_within(pdir, pdir / "notes" / f"{v_norm}.md")

    def _versions_for(self, slug: str) -> List[str]:
        pdir = self._piece_dir(slug)
        versions_dir = pdir / "versions"
        versions = sorted(
            v.stem for v in versions_dir.glob("v*.md") if normalize_version_id(v.stem) == v.stem
        ) if versions_dir.exists() else []
        return versions or ["v001"]

    def _read_version_text(self, slug: str, version_id: str) -> str:
        pdir = self._piece_dir(slug)
        v_norm = normalize_version_id(version_id) or "v001"
        v_path = resolve_within(pdir, pdir / "versions" / f"{v_norm}.md")
        draft_path = resolve_within(pdir, pdir / "draft.md")
        if v_path.exists():
            return v_path.read_text(encoding="utf-8")
        if draft_path.exists():
            return draft_path.read_text(encoding="utf-8")
        return ""

    # ------------------------------------------------------------------
    # Offline structural lens (pure code, zero AI)
    # ------------------------------------------------------------------

    def run_tracing_lens(
        self,
        slug: str,
        lens_id: str = "skeleton",
        version_id: Optional[str] = None,
        text: Optional[str] = None,
    ) -> dict:
        """Computes the offline pure-code Skeleton lens over the draft."""
        with self._lock:
            if lens_id not in LENS_IDS:
                raise ValueError(f"Unknown lens '{lens_id}'. Only offline 'skeleton' is supported.")
            versions = self._versions_for(slug)
            norm_v = normalize_version_id(version_id) if version_id else None
            target_v = norm_v if (norm_v and norm_v in versions) else versions[-1]

            disk_text = self._read_version_text(slug, target_v)
            if text is not None and text.strip() != disk_text.strip():
                self.save_draft_or_snapshot(slug, text, create_snapshot=False, version_id=target_v)
                cur_text = text.strip()
            else:
                cur_text = (text if text is not None else disk_text).strip()

            if not cur_text:
                raise ValueError("Manuscript is empty. Write or paste a draft at The Desk first.")

            result = build_skeleton_lens(cur_text)
            return {
                "lens": "skeleton",
                "version_id": target_v,
                "version_label": format_version_label(target_v),
                "result": result,
            }

    # ------------------------------------------------------------------
    # Writer's own notes (one plain Markdown file per version, carried forward)
    # ------------------------------------------------------------------

    def get_version_notes(self, slug: str, versions: List[str]) -> Dict[str, str]:
        """The writer's notes for each version, keyed by both disk id ('v001') and screen label ('v1')."""
        out: Dict[str, str] = {}
        for v in versions:
            path = self._notes_path(slug, v)
            text = path.read_text(encoding="utf-8").rstrip("\n") if path.exists() else ""
            out[v] = text
            out[format_version_label(v)] = text
        return out

    def save_notes(self, slug: str, version_id: Optional[str], text: str) -> dict:
        """Saves the writer's notes for one version exactly as typed. Empty notes remove the file."""
        with self._lock:
            versions_dir = self.pieces_dir / slug / "versions"
            versions = sorted(v.stem for v in versions_dir.glob("v*.md")) if versions_dir.exists() else []
            if not versions:
                raise ValueError(f"Piece '{slug}' has no versions to keep notes against.")
            norm_v = normalize_version_id(version_id) if version_id else None
            target_v = norm_v if (norm_v and norm_v in versions) else versions[-1]
            path = self._notes_path(slug, target_v)
            body = (text or "").rstrip()
            if body:
                atomic_write_text(path, body + "\n")
            elif path.exists():
                path.unlink()
            return {
                "version_id": target_v,
                "version_label": format_version_label(target_v),
                "version_notes": self.get_version_notes(slug, versions),
            }

    def _carry_notes_forward(self, slug: str, from_version: str, to_version: str) -> None:
        """A new version starts with the notes of the version it was made from."""
        src, dst = self._notes_path(slug, from_version), self._notes_path(slug, to_version)
        if src.exists():
            atomic_write_text(dst, src.read_text(encoding="utf-8"))
        elif dst.exists():
            dst.unlink()

    # ------------------------------------------------------------------
    # Piece & version lifecycle
    # ------------------------------------------------------------------

    def _read_piece_title(self, pdir: Path) -> str:
        meta_path = pdir / "meta.json"
        if meta_path.exists():
            try:
                raw = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and str(raw.get("title", "")).strip():
                    return str(raw["title"]).strip().lower()
            except Exception:
                pass
        return pdir.name.replace("-", " ")

    def list_pieces(self) -> list[dict]:
        with self._lock:
            pieces = []
            if not self.pieces_dir.exists():
                return pieces
            for pdir in sorted(self.pieces_dir.iterdir()):
                if not pdir.is_dir() or pdir.name.startswith("."):
                    continue
                versions_dir = pdir / "versions"
                versions = sorted(v.stem for v in versions_dir.glob("v*.md")) if versions_dir.exists() else []
                if not versions and (pdir / "draft.md").exists():
                    versions = ["v001"]
                latest_v = versions[-1] if versions else "v001"
                draft_path = pdir / "draft.md"
                v_path = versions_dir / f"{latest_v}.md"
                text = v_path.read_text(encoding="utf-8") if v_path.exists() else (draft_path.read_text(encoding="utf-8") if draft_path.exists() else "")
                pieces.append(
                    {
                        "slug": pdir.name,
                        "title": self._read_piece_title(pdir),
                        "versions": versions,
                        "version_labels": [format_version_label(v) for v in versions],
                        "latest_version": latest_v,
                        "latest_version_label": format_version_label(latest_v),
                        "word_count": len(text.split()),
                    }
                )
            return pieces

    def get_piece_data(self, slug: str, version_id: Optional[str] = None) -> dict:
        with self._lock:
            pdir = self.pieces_dir / slug
            versions_dir = pdir / "versions"
            versions = self._versions_for(slug)

            norm_req = normalize_version_id(version_id) if version_id else None
            target_v = norm_req if (norm_req and norm_req in versions) else versions[-1]
            text = self._read_version_text(slug, target_v)

            ui_version_texts: Dict[str, str] = {}
            for v in versions:
                vp = versions_dir / f"{v}.md"
                v_txt = vp.read_text(encoding="utf-8") if vp.exists() else text
                v_lbl = format_version_label(v)
                ui_version_texts[v_lbl] = v_txt
                ui_version_texts[v] = v_txt

            profile = build_cold_profile(slug, target_v, text)

            prev_v = None
            prev_text = None
            if target_v in versions:
                idx = versions.index(target_v)
                if idx > 0:
                    prev_v = versions[idx - 1]
                    prev_path = versions_dir / f"{prev_v}.md"
                    if prev_path.exists():
                        prev_text = prev_path.read_text(encoding="utf-8")

            diff_prof = build_diff_profile(prev_v, prev_text, profile, text)
            seeds = self._load_seeds(pdir)

            latest_backup = self.backups_dir / f"{slug}--latest.md"
            if not latest_backup.exists() and text.strip():
                self._mirror_local_backup(slug, target_v, text)

            return {
                "slug": slug,
                "title": self._read_piece_title(pdir),
                "version_id": target_v,
                "version_label": format_version_label(target_v),
                "versions": versions,
                "version_labels": [format_version_label(v) for v in versions],
                "version_texts": ui_version_texts,
                "version_notes": self.get_version_notes(slug, versions),
                "text": text,
                "seeds": seeds,
                "backup_dir": str(self.backups_dir),
                "cold_profile": {
                    "total_words": profile.total_words,
                    "total_sentences": profile.total_sentences,
                    "total_paragraphs": profile.total_paragraphs,
                    "quoted_dialogue_pct": profile.quoted_dialogue_pct,
                    "sections": [vars(s) for s in profile.sections],
                    "paragraphs": [
                        {
                            "paragraph_id": p.paragraph_id,
                            "num": f"{idx + 1:02d}",
                            "section_index": p.section_index,
                            "word_count": p.word_count,
                            "word_share_pct": p.word_share_pct,
                            "sentences": [vars(s) for s in p.sentences],
                        }
                        for idx, p in enumerate(profile.paragraphs)
                    ],
                },
                "diff_profile": {
                    "from_version": diff_prof.from_version,
                    "to_version": diff_prof.to_version,
                    "changed_word_count": diff_prof.changed_word_count,
                    "deleted_sentences_count": diff_prof.deleted_sentences_count,
                    "is_small_change": diff_prof.is_small_change,
                    "hunks": [vars(h) for h in diff_prof.hunks],
                },
            }

    def create_piece(self, title: str, slug: Optional[str] = None, text: str = "") -> dict:
        """Creates a new piece directory (`draft.md` and `versions/v001.md`) on disk."""
        with self._lock:
            clean_title = title.strip().lower() or "untitled"
            base_slug = slugify_title(slug or clean_title)
            final_slug = base_slug
            counter = 2
            while (self.pieces_dir / final_slug).exists():
                final_slug = f"{base_slug}-{counter}"
                counter += 1

            pdir = self.pieces_dir / final_slug
            versions_dir = pdir / "versions"
            versions_dir.mkdir(parents=True, exist_ok=True)

            initial_text = (text.strip() + "\n") if text.strip() else ""
            atomic_write_text(pdir / "draft.md", initial_text)
            atomic_write_text(versions_dir / "v001.md", initial_text)
            atomic_write_json(pdir / "seeds.json", [])
            atomic_write_json(pdir / "meta.json", {"title": clean_title})
            if initial_text.strip():
                self._mirror_local_backup(final_slug, "v001", initial_text)

            return self.get_piece_data(final_slug, "v001")

    def rename_piece(self, slug: str, new_title: str) -> dict:
        """Retitles an existing piece (updating `meta.json` and renaming `pieces/<slug>` if the slug changes)."""
        with self._lock:
            clean_slug = sanitize_piece_slug(slug)
            pdir = self._piece_dir(clean_slug)
            if not pdir.exists() or not pdir.is_dir():
                raise ValueError(f"Piece '{clean_slug}' does not exist.")

            clean_title = (new_title or "").strip().lower()[:200] or "untitled"
            base_slug = slugify_title(clean_title)
            final_slug = base_slug
            if final_slug != clean_slug:
                counter = 2
                while (self.pieces_dir / final_slug).exists():
                    final_slug = f"{base_slug}-{counter}"
                    counter += 1
                new_pdir = resolve_within(self.pieces_dir, self.pieces_dir / final_slug)
                shutil.move(str(pdir), str(new_pdir))
                pdir = new_pdir

            atomic_write_json(pdir / "meta.json", {"title": clean_title})
            pdata = self.get_piece_data(final_slug)
            if pdata.get("text", "").strip():
                self._mirror_local_backup(final_slug, pdata["version_id"], pdata["text"])
            return {
                "old_slug": clean_slug,
                "new_slug": final_slug,
                "piece": pdata,
                "pieces": self.list_pieces(),
            }

    def delete_piece(self, slug: str) -> dict:
        """Moves an entire piece directory into `pieces/.trash/<slug>` for 1-click Undo."""
        with self._lock:
            clean_slug = sanitize_piece_slug(slug)
            pdir = self._piece_dir(clean_slug)
            if not pdir.exists() or not pdir.is_dir():
                raise ValueError(f"Piece '{clean_slug}' does not exist.")

            trash_root = self.pieces_dir / ".trash"
            trash_root.mkdir(parents=True, exist_ok=True)
            trash_dest = resolve_within(trash_root, trash_root / clean_slug)
            if trash_dest.exists():
                shutil.rmtree(trash_dest, ignore_errors=True)
            shutil.move(str(pdir), str(trash_dest))

            self._deleted_versions_cache.pop(clean_slug, None)
            self._deleted_piece_cache = {
                "slug": clean_slug,
                "title": clean_slug.replace("-", " "),
            }

            remaining = self.list_pieces()
            if not remaining:
                self.create_piece("untitled", text="")
                remaining = self.list_pieces()

            next_slug = remaining[0]["slug"]
            return {
                "deleted_piece": self._deleted_piece_cache,
                "next_slug": next_slug,
                "piece": self.get_piece_data(next_slug),
                "pieces": remaining,
            }

    def restore_piece(self, slug: Optional[str] = None) -> dict:
        """Restores a previously deleted piece directory from `pieces/.trash/<slug>`."""
        with self._lock:
            raw_slug = slug or (self._deleted_piece_cache["slug"] if self._deleted_piece_cache else None)
            if not raw_slug:
                raise ValueError("No deleted piece specified to restore.")
            target_slug = sanitize_piece_slug(raw_slug)

            trash_root = self.pieces_dir / ".trash"
            trash_src = resolve_within(trash_root, trash_root / target_slug)
            if not trash_src.exists():
                raise ValueError(f"Deleted piece '{target_slug}' not found in trash.")

            dest_dir = self._piece_dir(target_slug)
            if dest_dir.exists():
                shutil.rmtree(dest_dir, ignore_errors=True)
            shutil.move(str(trash_src), str(dest_dir))

            if self._deleted_piece_cache and self._deleted_piece_cache.get("slug") == target_slug:
                self._deleted_piece_cache = None

            return {
                "restored_slug": target_slug,
                "piece": self.get_piece_data(target_slug),
                "pieces": self.list_pieces(),
            }

    def save_draft_or_snapshot(
        self,
        slug: str,
        text: str,
        create_snapshot: bool = False,
        version_id: Optional[str] = None,
    ) -> dict:
        """Saves manuscript text to the specified version (or creates a new `v###` snapshot) atomically and mirrors local backup."""
        with self._lock:
            clean_slug = sanitize_piece_slug(slug)
            pdir = self._piece_dir(clean_slug)
            pdir.mkdir(parents=True, exist_ok=True)
            versions_dir = pdir / "versions"
            versions_dir.mkdir(parents=True, exist_ok=True)

            clean_body = text.strip() + "\n"
            versions = sorted(
                v.stem for v in versions_dir.glob("v*.md") if normalize_version_id(v.stem) == v.stem
            )

            if not versions:
                target_v = "v001"
                atomic_write_text(resolve_within(versions_dir, versions_dir / f"{target_v}.md"), clean_body)
                atomic_write_text(resolve_within(pdir, pdir / "draft.md"), clean_body)
            elif create_snapshot:
                last_num = max(int(v.lstrip("v")) for v in versions if v.lstrip("v").isdigit())
                target_v = f"v{last_num + 1:03d}"
                atomic_write_text(resolve_within(versions_dir, versions_dir / f"{target_v}.md"), clean_body)
                atomic_write_text(resolve_within(pdir, pdir / "draft.md"), clean_body)
                self._carry_notes_forward(clean_slug, versions[-1], target_v)
            else:
                norm_v = normalize_version_id(version_id) if version_id else None
                target_v = norm_v if (norm_v and norm_v in versions) else versions[-1]
                atomic_write_text(resolve_within(versions_dir, versions_dir / f"{target_v}.md"), clean_body)
                if target_v == versions[-1]:
                    atomic_write_text(resolve_within(pdir, pdir / "draft.md"), clean_body)

            self._mirror_local_backup(clean_slug, target_v, clean_body)
            return self.get_piece_data(clean_slug, target_v)

    def delete_version(self, slug: str, version_id: str) -> dict:
        """Deletes a version snapshot (moving it to `.trash/` for 1-click Undo) when >1 version exists."""
        with self._lock:
            clean_slug = sanitize_piece_slug(slug)
            pdir = self._piece_dir(clean_slug)
            versions_dir = pdir / "versions"
            versions = sorted(
                v.stem for v in versions_dir.glob("v*.md") if normalize_version_id(v.stem) == v.stem
            ) if versions_dir.exists() else []
            if len(versions) <= 1:
                raise ValueError("Cannot delete the only version of a piece.")

            target_v = normalize_version_id(version_id) or versions[-1]
            if target_v not in versions:
                target_v = versions[-1]

            v_path = resolve_within(versions_dir, versions_dir / f"{target_v}.md")
            deleted_text = v_path.read_text(encoding="utf-8") if v_path.exists() else ""

            trash_dir = pdir / ".trash"
            trash_dir.mkdir(parents=True, exist_ok=True)
            if v_path.exists():
                shutil.move(str(v_path), str(resolve_within(trash_dir, trash_dir / f"{target_v}.md")))

            notes_path = self._notes_path(clean_slug, target_v)
            if notes_path.exists():
                shutil.move(str(notes_path), str(resolve_within(trash_dir, trash_dir / f"{target_v}.notes.md")))

            self._deleted_versions_cache[clean_slug] = {
                "slug": clean_slug,
                "version_id": target_v,
                "version_label": format_version_label(target_v),
                "text": deleted_text,
            }

            remaining = sorted(
                v.stem for v in versions_dir.glob("v*.md") if normalize_version_id(v.stem) == v.stem
            )
            latest_remaining = remaining[-1]
            latest_text = resolve_within(versions_dir, versions_dir / f"{latest_remaining}.md").read_text(encoding="utf-8")
            atomic_write_text(resolve_within(pdir, pdir / "draft.md"), latest_text)

            old_idx = versions.index(target_v)
            fallback_v = remaining[max(0, min(old_idx - 1, len(remaining) - 1))]
            data = self.get_piece_data(clean_slug, fallback_v)
            data["deleted_version"] = self._deleted_versions_cache[clean_slug]
            return data

    def restore_version(self, slug: str, version_id: Optional[str] = None, text: Optional[str] = None) -> dict:
        """Restores a previously deleted version from `.trash/` or explicit text payload."""
        with self._lock:
            clean_slug = sanitize_piece_slug(slug)
            pdir = self._piece_dir(clean_slug)
            versions_dir = pdir / "versions"
            versions_dir.mkdir(parents=True, exist_ok=True)
            trash_dir = pdir / ".trash"

            cached = self._deleted_versions_cache.get(clean_slug)
            if version_id is not None:
                target_v = normalize_version_id(version_id)
                if not target_v:
                    raise ValueError("Invalid version identifier.")
            else:
                target_v = normalize_version_id(cached["version_id"]) if cached else None
            if not target_v:
                raise ValueError("No version specified to restore.")

            trash_md = resolve_within(trash_dir, trash_dir / f"{target_v}.md") if trash_dir.exists() else None
            dest_md = resolve_within(versions_dir, versions_dir / f"{target_v}.md")
            if trash_md is not None and trash_md.exists():
                shutil.move(str(trash_md), str(dest_md))
            elif text is not None:
                atomic_write_text(dest_md, str(text).strip() + "\n")
            elif cached and cached.get("text"):
                atomic_write_text(dest_md, cached["text"].strip() + "\n")
            else:
                raise ValueError(f"Deleted version {target_v} not found in trash.")

            if trash_dir.exists():
                trash_notes = resolve_within(trash_dir, trash_dir / f"{target_v}.notes.md")
                if trash_notes.exists():
                    dest = self._notes_path(clean_slug, target_v)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(trash_notes), str(dest))

            self._deleted_versions_cache.pop(clean_slug, None)
            versions = sorted(
                v.stem for v in versions_dir.glob("v*.md") if normalize_version_id(v.stem) == v.stem
            )
            if versions and target_v == versions[-1]:
                restored_text = dest_md.read_text(encoding="utf-8")
                atomic_write_text(resolve_within(pdir, pdir / "draft.md"), restored_text)

            return self.get_piece_data(clean_slug, target_v)

    # ------------------------------------------------------------------
    # Cut & Seed Drawer
    # ------------------------------------------------------------------

    def _load_seeds(self, pdir: Path) -> list[dict]:
        seeds_path = pdir / "seeds.json"
        if not seeds_path.exists():
            return []
        try:
            raw = json.loads(seeds_path.read_text(encoding="utf-8"))
        except Exception:
            return []
        raw_list = raw.get("seeds", []) if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
        normalized = []
        for idx, item in enumerate(raw_list):
            if not isinstance(item, dict):
                continue
            txt = (item.get("text") or item.get("fragment") or "").strip()[:5000]
            if not txt:
                continue
            tag = str(item.get("tag") or ("seed" if "fragment" in item else "cut"))[:32]
            origin = str(item.get("origin") or (f"seed · {item.get('category', 'note')}" if item.get("category") else "seed · v1"))[:120]
            normalized.append(
                {
                    "id": str(item.get("id") or f"SEED-{idx + 1:02d}")[:128],
                    "text": txt,
                    "tag": tag,
                    "origin": origin,
                    "version_id": format_version_label(item.get("version_id") or "v1"),
                }
            )
        return normalized

    def add_seed(
        self,
        slug: str,
        fragment: str,
        tag: str = "seed",
        origin: Optional[str] = None,
        version_id: Optional[str] = None,
    ) -> list[dict]:
        """Adds a Cut snippet (with paragraph/version origin) or Sensory Seed to `pieces/<slug>/seeds.json`."""
        with self._lock:
            pdir = self._piece_dir(slug)
            pdir.mkdir(parents=True, exist_ok=True)
            seeds_path = resolve_within(pdir, pdir / "seeds.json")
            seeds = self._load_seeds(pdir)
            item_id = f"item-{int(time.time() * 1000)}-{len(seeds) + 1:02d}"
            v_lbl = format_version_label(version_id) if version_id else "v1"
            entry = {
                "id": item_id[:128],
                "text": str(fragment or "").strip()[:5000],
                "tag": str(tag or "seed").strip()[:32] or "seed",
                "origin": str(origin or (f"from {v_lbl}" if version_id else "desk note")).strip()[:120],
                "version_id": v_lbl,
            }
            seeds.insert(0, entry)
            atomic_write_json(seeds_path, seeds[:500])
            return seeds[:500]

    def delete_seed(self, slug: str, seed_id: str) -> list[dict]:
        """Deletes a Cut snippet or Seed by ID (or text match) from `pieces/<slug>/seeds.json`."""
        with self._lock:
            pdir = self._piece_dir(slug)
            seeds_path = resolve_within(pdir, pdir / "seeds.json")
            seeds = self._load_seeds(pdir)
            kept = [s for s in seeds if s.get("id") != seed_id and s.get("text") != seed_id]
            atomic_write_json(seeds_path, kept)
            return kept

    # ------------------------------------------------------------------
    # Clean export (.md / Standard Manuscript Format .rtf)
    # ------------------------------------------------------------------

    def export_piece(self, slug: str, version_id: Optional[str] = None, fmt: str = "md") -> Tuple[str, str, bytes]:
        """Generates a 1-click clean export in Markdown (`.md`) or Standard Manuscript Format (`.rtf`)."""
        with self._lock:
            clean_slug = sanitize_piece_slug(slug)
            pdata = self.get_piece_data(clean_slug, version_id)
            title = pdata["title"].title()
            v_lbl = format_version_label(pdata["version_label"])
            text = (pdata["text"] or "").strip()
            words = pdata["cold_profile"]["total_words"]
            paras = [p.strip() for p in text.split("\n\n") if p.strip()]

            if fmt == "rtf":
                def _rtf_esc(s: str) -> str:
                    out = []
                    for ch in s:
                        code = ord(ch)
                        if ch == "\\":
                            out.append("\\\\")
                        elif ch == "{":
                            out.append("\\{")
                        elif ch == "}":
                            out.append("\\}")
                        elif code > 127:
                            out.append(f"\\u{code}?")
                        else:
                            out.append(ch)
                    return "".join(out)

                rtf_lines = [
                    r"{\rtf1\ansi\deff0{\fonttbl{\f0\fmodern\fcharset0 Courier New;}}",
                    r"\margl1440\margr1440\margt1440\margb1440",
                    rf"{{\pard\qr\f0\fs24 {_rtf_esc(title)} / {_rtf_esc(v_lbl)} / {words} words\par}}",
                    r"{\pard\qc\sb720\sa480\f0\fs28\b " + _rtf_esc(title.upper()) + r"\b0\par}",
                ]
                for p in paras:
                    if p in ("* * *", "***", "---"):
                        rtf_lines.append(r"{\pard\qc\sl480\slmult1\f0\fs24 #\par}")
                    else:
                        rtf_lines.append(r"{\pard\fi720\sl480\slmult1\f0\fs24 " + _rtf_esc(p) + r"\par}")
                rtf_lines.append("}")
                raw_bytes = "\n".join(rtf_lines).encode("utf-8")
                return (f"{clean_slug}-{v_lbl}-manuscript.rtf", "application/rtf", raw_bytes)

            md_content = f"# {title}\n\n{text}\n"
            return (f"{clean_slug}-{v_lbl}.md", "text/markdown; charset=utf-8", md_content.encode("utf-8"))
