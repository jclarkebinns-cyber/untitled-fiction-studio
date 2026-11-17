"""Session manager for Untitled Fiction Studio: pieces, versions, notes, drawer, backups, exports, tracing lenses, and change summaries."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple

from .change_notes import (
    is_change_note,
    run_change_writer,
    status_without_model,
    text_fingerprint,
)
from .llm_providers import (
    LLMConfig,
    fetch_provider_models,
    load_llm_config,
    save_llm_config,
    validate_provider_model,
)
from .profiler import build_cold_profile, build_diff_profile
from .tracing_lenses import (
    LENS_IDS,
    LLM_LENS_IDS,
    build_skeleton_lens,
    run_tracing_bundle as execute_tracing_bundle,
    run_tracing_lens as execute_tracing_lens,
)
from .workspace import (
    atomic_write_json,
    atomic_write_text,
    format_version_label,
    normalize_version_id,
    resolve_workspace_dir,
    slugify_title,
)


class StudioSessionManager:
    """Manages pieces, version snapshots, writer notes, Cut & Seed Drawer, tracing-paper lenses, and change write-ups."""

    def __init__(
        self,
        workspace_dir: str | Path | None = None,
        llm_config: Optional[LLMConfig] = None,
        llm_caller: Optional[Callable[[str, str], Optional[dict]]] = None,
    ):
        self.workspace_dir = resolve_workspace_dir(workspace_dir)
        self.pieces_dir = self.workspace_dir / "pieces"
        self.backups_dir = self.workspace_dir / "backups"
        self.backups_dir.mkdir(parents=True, exist_ok=True)
        self.llm_config = llm_config or load_llm_config(self.workspace_dir)
        self.llm_caller = llm_caller
        self._lock = threading.RLock()
        self._deleted_versions_cache: Dict[str, dict] = {}
        self._deleted_piece_cache: Optional[dict] = None

    # ------------------------------------------------------------------
    # Paths & local backups
    # ------------------------------------------------------------------

    def _mirror_local_backup(self, slug: str, version_id: str, text: str) -> dict:
        """Silently mirrors human-readable plain Markdown backups to `<workspace_dir>/backups/`."""
        self.backups_dir.mkdir(parents=True, exist_ok=True)
        v_norm = normalize_version_id(version_id) or "v001"
        v_lbl = format_version_label(v_norm)
        title = slug.replace("-", " ").title()
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        words = len((text or "").split())
        header = f"<!-- Untitled Fiction Studio Backup | {title} ({v_lbl}) | {words} words | {ts} -->\n\n# {title}\n\n"
        body = (text or "").strip() + "\n"
        version_backup = self.backups_dir / f"{slug}--{v_norm}.md"
        latest_backup = self.backups_dir / f"{slug}--latest.md"
        atomic_write_text(version_backup, header + body)
        atomic_write_text(latest_backup, header + body)
        return {
            "backup_dir": str(self.backups_dir),
            "latest_file": latest_backup.name,
            "version_file": version_backup.name,
            "timestamp": ts,
        }

    def _lenses_path(self, slug: str, version_id: str) -> Path:
        v_norm = normalize_version_id(version_id) or "v001"
        return self.pieces_dir / slug / "lenses" / f"{v_norm}.json"

    def _changes_path(self, slug: str, version_id: str) -> Path:
        v_norm = normalize_version_id(version_id) or "v001"
        return self.pieces_dir / slug / "changes" / f"{v_norm}.json"

    def _legacy_table_read_path(self, slug: str, version_id: str) -> Path:
        v_norm = normalize_version_id(version_id) or "v001"
        return self.pieces_dir / slug / "table-reads" / f"{v_norm}.json"

    def _notes_path(self, slug: str, version_id: str) -> Path:
        v_norm = normalize_version_id(version_id) or "v001"
        return self.pieces_dir / slug / "notes" / f"{v_norm}.md"

    def _versions_for(self, slug: str) -> List[str]:
        versions_dir = self.pieces_dir / slug / "versions"
        versions = sorted(v.stem for v in versions_dir.glob("v*.md")) if versions_dir.exists() else []
        return versions or ["v001"]

    def _read_version_text(self, slug: str, version_id: str) -> str:
        pdir = self.pieces_dir / slug
        v_path = pdir / "versions" / f"{version_id}.md"
        draft_path = pdir / "draft.md"
        if v_path.exists():
            return v_path.read_text(encoding="utf-8")
        if draft_path.exists():
            return draft_path.read_text(encoding="utf-8")
        return ""

    # ------------------------------------------------------------------
    # Tracing-paper lenses
    # ------------------------------------------------------------------

    def get_persisted_lenses(self, slug: str, version_id: Optional[str] = None, text: Optional[str] = None) -> Dict[str, dict]:
        """Loads persisted tracing-paper lenses for `(slug, version_id)` without calling any LLM."""
        with self._lock:
            versions = self._versions_for(slug)
            norm_v = normalize_version_id(version_id) if version_id else None
            target_v = norm_v if (norm_v and norm_v in versions) else versions[-1]
            if text is None:
                text = self._read_version_text(slug, target_v)
            fp = text_fingerprint(text)
            path = self._lenses_path(slug, target_v)
            out: Dict[str, dict] = {}
            if path.exists():
                try:
                    raw = json.loads(path.read_text(encoding="utf-8"))
                    saved = raw.get("lenses") if isinstance(raw, dict) else None
                    if isinstance(saved, dict):
                        for lid, entry in saved.items():
                            if lid in LLM_LENS_IDS and isinstance(entry, dict):
                                item = dict(entry)
                                item["stale"] = item.get("fingerprint") != fp
                                out[lid] = item
                except Exception:
                    pass
            return out

    def run_tracing_lens(
        self,
        slug: str,
        lens_id: str,
        version_id: Optional[str] = None,
        text: Optional[str] = None,
        force_fresh: bool = False,
    ) -> dict:
        """Lays one tracing-paper lens over the draft. Skeleton is pure code; others call the LLM on demand and cache."""
        with self._lock:
            if lens_id not in LENS_IDS:
                raise ValueError(f"Unknown tracing-paper lens '{lens_id}'.")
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

            persisted = self.get_persisted_lenses(slug, target_v, text=cur_text)

            if lens_id == "skeleton":
                result = build_skeleton_lens(cur_text)
                return {
                    "lens": "skeleton",
                    "version_id": target_v,
                    "version_label": format_version_label(target_v),
                    "result": result,
                    "cached": False,
                    "token_estimate": 0,
                    "all_lenses": persisted,
                }

            if not force_fresh and lens_id in persisted:
                return {
                    "lens": lens_id,
                    "version_id": target_v,
                    "version_label": format_version_label(target_v),
                    "result": persisted[lens_id],
                    "cached": True,
                    "token_estimate": 0,
                    "all_lenses": persisted,
                }

            llm_cfg = self.llm_config
            llm_fn = self.llm_caller

        # Release self._lock during the LLM network call so saves, notes, and health checks stay instant.
        result, tokens = execute_tracing_lens(
            lens_id,
            cur_text,
            llm_config=llm_cfg,
            llm_caller=llm_fn,
        )

        with self._lock:
            persisted = self.get_persisted_lenses(slug, target_v, text=cur_text)
            persisted[lens_id] = result
            atomic_write_json(
                self._lenses_path(slug, target_v),
                {
                    "piece_slug": slug,
                    "version_id": target_v,
                    "lenses": persisted,
                },
            )
            return {
                "lens": lens_id,
                "version_id": target_v,
                "version_label": format_version_label(target_v),
                "result": result,
                "cached": False,
                "token_estimate": tokens,
                "all_lenses": persisted,
            }

    def run_tracing_bundle(
        self,
        slug: str,
        version_id: Optional[str] = None,
        text: Optional[str] = None,
        force_fresh: bool = False,
    ) -> dict:
        """Prepares all five tracing-paper sheets in one bundled LLM call (plus pure-code Skeleton) and caches on disk."""
        with self._lock:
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

            skeleton = build_skeleton_lens(cur_text)
            persisted = self.get_persisted_lenses(slug, target_v, text=cur_text)
            all_fresh = all(lid in persisted and not persisted[lid].get("stale") for lid in LLM_LENS_IDS)

            if not force_fresh and all_fresh:
                combined = {"skeleton": skeleton, **persisted}
                return {
                    "version_id": target_v,
                    "version_label": format_version_label(target_v),
                    "lenses": combined,
                    "cached": True,
                    "token_estimate": 0,
                    "piece": self.get_piece_data(slug, target_v),
                }

            llm_cfg = self.llm_config
            llm_fn = self.llm_caller

        # Release self._lock during the LLM network call so the server never freezes while replying.
        bundle, tokens = execute_tracing_bundle(
            cur_text,
            llm_config=llm_cfg,
            llm_caller=llm_fn,
        )

        with self._lock:
            to_save = {lid: bundle[lid] for lid in LLM_LENS_IDS if lid in bundle}
            atomic_write_json(
                self._lenses_path(slug, target_v),
                {
                    "piece_slug": slug,
                    "version_id": target_v,
                    "lenses": to_save,
                },
            )
            return {
                "version_id": target_v,
                "version_label": format_version_label(target_v),
                "lenses": bundle,
                "cached": False,
                "token_estimate": tokens,
                "piece": self.get_piece_data(slug, target_v),
            }

    # ------------------------------------------------------------------
    # What changed (short non-judgemental write-up between versions)
    # ------------------------------------------------------------------

    @staticmethod
    def _mark_stale(record: dict, prev_label: Optional[str], prev_text: Optional[str], text: str) -> bool:
        """Marks a saved write-up as stale when either version's text has changed since it was written."""
        prints = {"from": text_fingerprint(prev_text) if prev_text is not None else None, "to": text_fingerprint(text)}
        stale = record.get("fingerprints") != prints or record.get("from_version") != prev_label
        record["stale"] = bool(stale)
        return bool(stale)

    def get_persisted_change_note(
        self,
        slug: str,
        version_id: str,
        prev_label: Optional[str] = None,
        prev_text: Optional[str] = None,
        text: Optional[str] = None,
    ) -> Optional[dict]:
        """Loads a persisted change write-up from disk without calling any LLM."""
        with self._lock:
            path = self._changes_path(slug, version_id)
            record: Optional[dict] = None
            if path.exists():
                try:
                    raw = json.loads(path.read_text(encoding="utf-8"))
                    if is_change_note(raw):
                        record = dict(raw)
                except Exception:
                    pass
            if record is None:
                # Backward-compatible read if an older workspace has a saved change note under table-reads/
                legacy = self._legacy_table_read_path(slug, version_id)
                if legacy.exists():
                    try:
                        raw = json.loads(legacy.read_text(encoding="utf-8"))
                        lean = (raw.get("mirror") or {}).get("lean") if isinstance(raw, dict) else None
                        if is_change_note(lean):
                            record = dict(lean)
                    except Exception:
                        pass
            if record is not None and text is not None:
                self._mark_stale(record, prev_label, prev_text, text)
            return record

    def get_or_run_change_note(
        self,
        slug: str,
        version_id: Optional[str] = None,
        text: Optional[str] = None,
        force_fresh: bool = False,
    ) -> dict:
        """Returns the persisted change write-up (marking stale if text moved on) or writes a fresh one on demand."""
        with self._lock:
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
                raise ValueError("Manuscript is empty. Write or paste prose on The Desk first.")

            idx = versions.index(target_v) if target_v in versions else 0
            prev_v = versions[idx - 1] if idx > 0 else None
            prev_text = self._read_version_text(slug, prev_v) if prev_v else None
            prev_label = format_version_label(prev_v) if prev_v else None
            curr_label = format_version_label(target_v)

            persisted = self.get_persisted_change_note(slug, target_v, prev_label, prev_text, cur_text)
            if not force_fresh and persisted is not None:
                if not persisted.get("stale"):
                    return {
                        "version_id": target_v,
                        "version_label": curr_label,
                        "change_note": persisted,
                        "cached": True,
                        "token_estimate": 0,
                        "piece": self.get_piece_data(slug, target_v),
                    }
                # If the text moved on, keep the existing written note and flag stale rather than spending quota silently.
                if persisted.get("status") == "written":
                    diff_check = build_diff_profile(prev_v, prev_text, build_cold_profile(slug, target_v, cur_text), cur_text)
                    if status_without_model(prev_label, prev_text, cur_text, diff_check) is None:
                        return {
                            "version_id": target_v,
                            "version_label": curr_label,
                            "change_note": persisted,
                            "cached": True,
                            "token_estimate": 0,
                            "piece": self.get_piece_data(slug, target_v),
                        }

            cold_profile = build_cold_profile(slug, target_v, cur_text)
            diff_profile = build_diff_profile(prev_v, prev_text, cold_profile, cur_text)
            llm_cfg = self.llm_config
            llm_fn = self.llm_caller

        # Release self._lock during the LLM network call so saves and notes never stall.
        record, tokens = run_change_writer(
            prev_label,
            curr_label,
            prev_text,
            cur_text,
            diff_profile,
            llm_config=llm_cfg,
            llm_caller=llm_fn,
        )

        with self._lock:
            atomic_write_json(self._changes_path(slug, target_v), record)
            return {
                "version_id": target_v,
                "version_label": curr_label,
                "change_note": record,
                "cached": False,
                "token_estimate": tokens,
                "piece": self.get_piece_data(slug, target_v),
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
            version_changes: Dict[str, dict] = {}
            version_lenses: Dict[str, dict] = {}

            prev_loop_v: Optional[str] = None
            prev_loop_txt: Optional[str] = None
            for v in versions:
                vp = versions_dir / f"{v}.md"
                v_txt = vp.read_text(encoding="utf-8") if vp.exists() else text
                v_lbl = format_version_label(v)
                ui_version_texts[v_lbl] = v_txt
                ui_version_texts[v] = v_txt

                c_note = self.get_persisted_change_note(
                    slug,
                    v,
                    prev_label=format_version_label(prev_loop_v) if prev_loop_v else None,
                    prev_text=prev_loop_txt,
                    text=v_txt,
                )
                if c_note is not None:
                    version_changes[v_lbl] = c_note
                    version_changes[v] = c_note
                prev_loop_v, prev_loop_txt = v, v_txt

                v_lens = self.get_persisted_lenses(slug, v, text=v_txt)
                version_lenses[v_lbl] = v_lens
                version_lenses[v] = v_lens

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
                "version_changes": version_changes,
                "version_lenses": version_lenses,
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
                    "skip_trajectory_auditor": diff_prof.skip_trajectory_auditor,
                    "skip_reason": diff_prof.skip_reason,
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
            pdir = self.pieces_dir / slug
            if not pdir.exists() or not pdir.is_dir():
                raise ValueError(f"Piece '{slug}' does not exist.")

            clean_title = (new_title or "").strip().lower() or "untitled"
            base_slug = slugify_title(clean_title)
            final_slug = base_slug
            if final_slug != slug:
                counter = 2
                while (self.pieces_dir / final_slug).exists():
                    final_slug = f"{base_slug}-{counter}"
                    counter += 1
                new_pdir = self.pieces_dir / final_slug
                shutil.move(str(pdir), str(new_pdir))
                pdir = new_pdir

                for sub in ("lenses", "changes"):
                    sub_dir = pdir / sub
                    if sub_dir.exists():
                        for jf in sub_dir.glob("*.json"):
                            try:
                                jdata = json.loads(jf.read_text(encoding="utf-8"))
                                if isinstance(jdata, dict) and "piece_slug" in jdata:
                                    jdata["piece_slug"] = final_slug
                                    atomic_write_json(jf, jdata)
                            except Exception:
                                pass

            atomic_write_json(pdir / "meta.json", {"title": clean_title})
            pdata = self.get_piece_data(final_slug)
            if pdata.get("text", "").strip():
                self._mirror_local_backup(final_slug, pdata["version_id"], pdata["text"])
            return {
                "old_slug": slug,
                "new_slug": final_slug,
                "piece": pdata,
                "pieces": self.list_pieces(),
            }

    def delete_piece(self, slug: str) -> dict:
        """Moves an entire piece directory into `pieces/.trash/<slug>` for 1-click Undo."""
        with self._lock:
            pdir = self.pieces_dir / slug
            if not pdir.exists() or not pdir.is_dir():
                raise ValueError(f"Piece '{slug}' does not exist.")

            trash_root = self.pieces_dir / ".trash"
            trash_root.mkdir(parents=True, exist_ok=True)
            trash_dest = trash_root / slug
            if trash_dest.exists():
                shutil.rmtree(trash_dest, ignore_errors=True)
            shutil.move(str(pdir), str(trash_dest))

            self._deleted_versions_cache.pop(slug, None)
            self._deleted_piece_cache = {
                "slug": slug,
                "title": slug.replace("-", " "),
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
            target_slug = slug or (self._deleted_piece_cache["slug"] if self._deleted_piece_cache else None)
            if not target_slug:
                raise ValueError("No deleted piece specified to restore.")

            trash_src = self.pieces_dir / ".trash" / target_slug
            if not trash_src.exists():
                raise ValueError(f"Deleted piece '{target_slug}' not found in trash.")

            dest_dir = self.pieces_dir / target_slug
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
            pdir = self.pieces_dir / slug
            pdir.mkdir(parents=True, exist_ok=True)
            versions_dir = pdir / "versions"
            versions_dir.mkdir(parents=True, exist_ok=True)

            clean_body = text.strip() + "\n"
            versions = sorted(v.stem for v in versions_dir.glob("v*.md"))

            if not versions:
                target_v = "v001"
                atomic_write_text(versions_dir / f"{target_v}.md", clean_body)
                atomic_write_text(pdir / "draft.md", clean_body)
            elif create_snapshot:
                last_num = max(int(v.lstrip("v")) for v in versions if v.lstrip("v").isdigit())
                target_v = f"v{last_num + 1:03d}"
                atomic_write_text(versions_dir / f"{target_v}.md", clean_body)
                atomic_write_text(pdir / "draft.md", clean_body)
                self._carry_notes_forward(slug, versions[-1], target_v)
            else:
                norm_v = normalize_version_id(version_id) if version_id else None
                target_v = norm_v if (norm_v and norm_v in versions) else versions[-1]
                atomic_write_text(versions_dir / f"{target_v}.md", clean_body)
                if target_v == versions[-1]:
                    atomic_write_text(pdir / "draft.md", clean_body)

            self._mirror_local_backup(slug, target_v, clean_body)
            return self.get_piece_data(slug, target_v)

    def delete_version(self, slug: str, version_id: str) -> dict:
        """Deletes a version snapshot (moving it to `.trash/` for 1-click Undo) when >1 version exists."""
        with self._lock:
            pdir = self.pieces_dir / slug
            versions_dir = pdir / "versions"
            versions = sorted(v.stem for v in versions_dir.glob("v*.md")) if versions_dir.exists() else []
            if len(versions) <= 1:
                raise ValueError("Cannot delete the only version of a piece.")

            target_v = normalize_version_id(version_id) or versions[-1]
            if target_v not in versions:
                target_v = versions[-1]

            v_path = versions_dir / f"{target_v}.md"
            deleted_text = v_path.read_text(encoding="utf-8") if v_path.exists() else ""

            trash_dir = pdir / ".trash"
            trash_dir.mkdir(parents=True, exist_ok=True)
            if v_path.exists():
                shutil.move(str(v_path), str(trash_dir / f"{target_v}.md"))

            ch_path = self._changes_path(slug, target_v)
            if ch_path.exists():
                shutil.move(str(ch_path), str(trash_dir / f"{target_v}.changes.json"))

            lens_path = self._lenses_path(slug, target_v)
            if lens_path.exists():
                shutil.move(str(lens_path), str(trash_dir / f"{target_v}.lenses.json"))

            notes_path = self._notes_path(slug, target_v)
            if notes_path.exists():
                shutil.move(str(notes_path), str(trash_dir / f"{target_v}.notes.md"))

            self._deleted_versions_cache[slug] = {
                "slug": slug,
                "version_id": target_v,
                "version_label": format_version_label(target_v),
                "text": deleted_text,
            }

            remaining = sorted(v.stem for v in versions_dir.glob("v*.md"))
            latest_remaining = remaining[-1]
            latest_text = (versions_dir / f"{latest_remaining}.md").read_text(encoding="utf-8")
            atomic_write_text(pdir / "draft.md", latest_text)

            old_idx = versions.index(target_v)
            fallback_v = remaining[max(0, min(old_idx - 1, len(remaining) - 1))]
            data = self.get_piece_data(slug, fallback_v)
            data["deleted_version"] = self._deleted_versions_cache[slug]
            return data

    def restore_version(self, slug: str, version_id: Optional[str] = None, text: Optional[str] = None) -> dict:
        """Restores a previously deleted version from `.trash/` or explicit text payload."""
        with self._lock:
            pdir = self.pieces_dir / slug
            versions_dir = pdir / "versions"
            versions_dir.mkdir(parents=True, exist_ok=True)
            trash_dir = pdir / ".trash"

            cached = self._deleted_versions_cache.get(slug)
            target_v = normalize_version_id(version_id) or (cached["version_id"] if cached else None)
            if not target_v:
                raise ValueError("No version specified to restore.")

            trash_md = trash_dir / f"{target_v}.md"
            if trash_md.exists():
                shutil.move(str(trash_md), str(versions_dir / f"{target_v}.md"))
            elif text is not None:
                atomic_write_text(versions_dir / f"{target_v}.md", text.strip() + "\n")
            elif cached and cached.get("text"):
                atomic_write_text(versions_dir / f"{target_v}.md", cached["text"].strip() + "\n")
            else:
                raise ValueError(f"Deleted version {target_v} not found in trash.")

            for suffix, dest_fn in (
                (".changes.json", self._changes_path),
                (".lenses.json", self._lenses_path),
                (".notes.md", self._notes_path),
            ):
                trash_item = trash_dir / f"{target_v}{suffix}"
                if trash_item.exists():
                    dest = dest_fn(slug, target_v)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(trash_item), str(dest))

            self._deleted_versions_cache.pop(slug, None)
            versions = sorted(v.stem for v in versions_dir.glob("v*.md"))
            if versions and target_v == versions[-1]:
                restored_text = (versions_dir / f"{target_v}.md").read_text(encoding="utf-8")
                atomic_write_text(pdir / "draft.md", restored_text)

            return self.get_piece_data(slug, target_v)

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
            txt = (item.get("text") or item.get("fragment") or "").strip()
            if not txt:
                continue
            tag = item.get("tag") or ("seed" if "fragment" in item else "cut")
            origin = item.get("origin") or (f"seed · {item.get('category', 'note')}" if item.get("category") else "seed · v1")
            normalized.append(
                {
                    "id": item.get("id") or f"SEED-{idx + 1:02d}",
                    "text": txt,
                    "tag": tag,
                    "origin": origin,
                    "version_id": item.get("version_id") or "v1",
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
            pdir = self.pieces_dir / slug
            pdir.mkdir(parents=True, exist_ok=True)
            seeds_path = pdir / "seeds.json"
            seeds = self._load_seeds(pdir)
            item_id = f"item-{int(time.time() * 1000)}-{len(seeds) + 1:02d}"
            entry = {
                "id": item_id,
                "text": fragment.strip(),
                "tag": tag,
                "origin": origin or (f"from {format_version_label(version_id)}" if version_id else "desk note"),
                "version_id": format_version_label(version_id) if version_id else "v1",
            }
            seeds.insert(0, entry)
            atomic_write_json(seeds_path, seeds)
            return seeds

    def delete_seed(self, slug: str, seed_id: str) -> list[dict]:
        """Deletes a Cut snippet or Seed by ID (or text match) from `pieces/<slug>/seeds.json`."""
        with self._lock:
            pdir = self.pieces_dir / slug
            seeds_path = pdir / "seeds.json"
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
            pdata = self.get_piece_data(slug, version_id)
            title = pdata["title"].title()
            v_lbl = pdata["version_label"]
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
                    rf"{{\pard\qr\f0\fs24 {_rtf_esc(title)} / {v_lbl} / {words} words\par}}",
                    r"{\pard\qc\sb720\sa480\f0\fs28\b " + _rtf_esc(title.upper()) + r"\b0\par}",
                ]
                for p in paras:
                    if p in ("* * *", "***", "---"):
                        rtf_lines.append(r"{\pard\qc\sl480\slmult1\f0\fs24 #\par}")
                    else:
                        rtf_lines.append(r"{\pard\fi720\sl480\slmult1\f0\fs24 " + _rtf_esc(p) + r"\par}")
                rtf_lines.append("}")
                raw_bytes = "\n".join(rtf_lines).encode("utf-8")
                return (f"{slug}-{v_lbl}-manuscript.rtf", "application/rtf", raw_bytes)

            md_content = f"# {title}\n\n{text}\n"
            return (f"{slug}-{v_lbl}.md", "text/markdown; charset=utf-8", md_content.encode("utf-8"))

    # ------------------------------------------------------------------
    # BYOK LLM settings
    # ------------------------------------------------------------------

    def get_llm_status(self) -> dict:
        return self.llm_config.to_public_dict()

    def update_llm_settings(
        self,
        provider: Optional[str] = None,
        model: Optional[str] = None,
        api_key: Optional[str] = None,
        local_url: Optional[str] = None,
        validate: bool = False,
    ) -> dict:
        with self._lock:
            new_cfg = LLMConfig(
                provider=(provider or self.llm_config.provider).strip().lower(),
                model=(model if model is not None else self.llm_config.model).strip(),
                api_key=api_key.strip() if (api_key is not None and api_key.strip()) else self.llm_config.api_key,
                local_url=(local_url or self.llm_config.local_url).strip(),
            )
            validation_info = None
            if validate:
                validation_info = validate_provider_model(new_cfg)
            self.llm_config = new_cfg
            save_llm_config(self.workspace_dir, self.llm_config)
            pub = self.llm_config.to_public_dict()
            if validation_info is not None:
                pub["validation"] = validation_info
            return pub

    def list_provider_models(
        self,
        provider: Optional[str] = None,
        api_key: Optional[str] = None,
        local_url: Optional[str] = None,
    ) -> dict:
        prov = (provider or self.llm_config.provider).strip().lower()
        key = api_key.strip() if (api_key is not None and api_key.strip()) else self.llm_config.api_key
        url = (local_url or self.llm_config.local_url).strip()
        models = fetch_provider_models(prov, api_key=key, local_url=url)
        return {
            "provider": prov,
            "models": models,
            "count": len(models),
        }
