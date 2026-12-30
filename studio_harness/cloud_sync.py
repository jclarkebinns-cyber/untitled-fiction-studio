"""Zero-dependency offline-first two-way cloud sync engine for Untitled Fiction Studio.

Uses Python's standard library (`urllib.request`, `json`, `hashlib`, `threading`) to:
  1. Authenticate against Firebase Auth via Google Sign-In browser handoff with
     strict origin validation, one-time CSRF state nonce, and server-side token verification.
  2. Persist the user's local refresh token with `0600` permissions outside `~/Documents`
     (in OS App Support / XDG config, never synced to iCloud Drive).
  3. Perform conflict-safe 3-way synchronization between local Markdown/JSON files
     in `<workspace_dir>/pieces/` and Firestore (`pieces/{uid}__{slug}`):
       - Never loses offline edits (e.g., drafted on a plane).
       - If the same version was edited differently both offline and in the browser,
         preserves the remote draft in its version and creates a new version snapshot
         (e.g., `v003`) for the colliding local edit with a provenance note so both
         can be compared side-by-side.
       - Union-merges Cut & Seed Drawer items using stable IDs and deletion tombstones.
       - Synchronizes soft deletions safely via `.trash/` so Undo remains possible.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
import urllib.error
import urllib.parse
import urllib.request

from .session import StudioSessionManager
from .workspace import (
    atomic_write_json,
    atomic_write_text,
    format_version_label,
    normalize_version_id,
    resolve_within,
    sanitize_piece_slug,
    secure_app_config_dir,
)

FIREBASE_IDENTITY_TOOLKIT_BASE = "https://identitytoolkit.googleapis.com/v1"
FIREBASE_SECURETOKEN_URL = "https://securetoken.googleapis.com/v1/token"
FIRESTORE_API_BASE = "https://firestore.googleapis.com/v1"
DEFAULT_CLOUD_URL_FILE = "cloud_url.txt"
_KEY_QUERY_RE = re.compile(r"([?&]key=)[^&\s\"']+", re.IGNORECASE)


def _redact_error(msg: Any) -> str:
    """Strips query API keys and truncates error text before surfacing to UI."""
    text = _KEY_QUERY_RE.sub(r"\1[REDACTED]", str(msg or ""))
    return text[:300]


def validate_cloud_url(raw_url: str, *, allow_empty: bool = False) -> str:
    """Validates that a hosted Cloud Run URL is strictly https:// (or loopback http:// for local dev)."""
    cleaned = str(raw_url or "").strip().rstrip("/")
    if not cleaned:
        if allow_empty:
            return ""
        raise ValueError("Hosted cloud studio URL is required.")
    if any(ch in cleaned for ch in ("\r", "\n", "\t", " ")):
        raise ValueError("Cloud URL contains invalid whitespace or control characters.")
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("Cloud URL must be a plain origin without credentials, query parameters, or fragments.")
    host = (parsed.hostname or "").lower()
    if not host:
        raise ValueError("Cloud URL must include a valid hostname.")
    if parsed.scheme == "https":
        pass
    elif parsed.scheme == "http" and host in ("localhost", "127.0.0.1"):
        pass
    else:
        raise ValueError("Cloud URL must use https:// (only localhost may use http://).")
    port_part = f":{parsed.port}" if parsed.port else ""
    path_part = parsed.path.rstrip("/")
    return f"{parsed.scheme}://{host}{port_part}{path_part}"


def extract_origin(url: str) -> str:
    """Returns canonical `scheme://host[:port]` origin for a validated URL, or empty string."""
    if not url:
        return ""
    try:
        parsed = urllib.parse.urlparse(validate_cloud_url(url))
    except ValueError:
        return ""
    host = (parsed.hostname or "").lower()
    port_part = f":{parsed.port}" if parsed.port else ""
    return f"{parsed.scheme}://{host}{port_part}"


def validate_local_origin(raw_origin: str) -> str:
    """Validates that a desktop handoff callback origin is strictly http://localhost:<port> or 127.0.0.1:<port>."""
    cleaned = str(raw_origin or "").strip().rstrip("/")
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme != "http" or (parsed.hostname or "").lower() not in ("localhost", "127.0.0.1"):
        raise ValueError("Local callback origin must be http://localhost or http://127.0.0.1.")
    if not parsed.port or parsed.username or parsed.password or parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise ValueError("Invalid local callback origin.")
    return f"http://{(parsed.hostname or '').lower()}:{parsed.port}"


def _workspace_key(workspace_dir: Path) -> str:
    return hashlib.sha256(str(Path(workspace_dir).resolve()).encode("utf-8")).hexdigest()[:16]


def load_firebase_config(workspace_dir: Optional[Path] = None, config_dir: Optional[Path] = None) -> Optional[dict]:
    """Loads public Firebase Web SDK config (secure app config dir, legacy workspace config, env, or repo/bundled)."""
    here = Path(__file__).resolve().parent
    candidates: List[Path] = []
    if workspace_dir is not None:
        cfg_root = config_dir if config_dir is not None else secure_app_config_dir()
        candidates.append(cfg_root / f"cloud_config_{_workspace_key(Path(workspace_dir))}.json")
        candidates.append(Path(workspace_dir) / ".cloud_config.json")
    env_cfg = os.environ.get("STUDIO_FIREBASE_CONFIG")
    if env_cfg:
        candidates.append(Path(env_cfg).expanduser())
    candidates.extend(
        [
            here.parent / "firebase-applet-config.json",
            here / "firebase_config.json",
            Path.cwd() / "firebase-applet-config.json",
        ]
    )

    for path in candidates:
        if path.is_file():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                data = raw.get("firebase_config") if isinstance(raw, dict) and isinstance(raw.get("firebase_config"), dict) else raw
                if isinstance(data, dict) and data.get("projectId") and data.get("apiKey"):
                    return data
            except Exception:
                continue
    return None


def load_default_cloud_url(workspace_dir: Optional[Path] = None, config_dir: Optional[Path] = None) -> str:
    """Returns validated hosted Cloud Run URL if known (secure app config dir, legacy workspace, env, or bundled file)."""
    raw_candidates: List[str] = []
    if workspace_dir is not None:
        cfg_root = config_dir if config_dir is not None else secure_app_config_dir()
        for ws_cfg in (
            cfg_root / f"cloud_config_{_workspace_key(Path(workspace_dir))}.json",
            Path(workspace_dir) / ".cloud_config.json",
        ):
            if ws_cfg.is_file():
                try:
                    raw = json.loads(ws_cfg.read_text(encoding="utf-8"))
                    if isinstance(raw, dict) and isinstance(raw.get("cloud_url"), str) and raw["cloud_url"].strip():
                        raw_candidates.append(raw["cloud_url"])
                except Exception:
                    pass
    env_url = (os.environ.get("STUDIO_CLOUD_URL") or "").strip()
    if env_url:
        raw_candidates.append(env_url)
    cfg = load_firebase_config(workspace_dir=workspace_dir, config_dir=config_dir) or {}
    if isinstance(cfg.get("cloudRunUrl"), str) and cfg["cloudRunUrl"].strip():
        raw_candidates.append(cfg["cloudRunUrl"])
    here = Path(__file__).resolve().parent
    for p in (here / DEFAULT_CLOUD_URL_FILE, here.parent / DEFAULT_CLOUD_URL_FILE):
        if p.is_file():
            txt = p.read_text(encoding="utf-8").strip()
            if txt:
                raw_candidates.append(txt)

    for cand in raw_candidates:
        try:
            validated = validate_cloud_url(cand)
            if validated:
                return validated
        except ValueError:
            continue
    return ""


def _text_hash(text: str) -> str:
    """Stable SHA-256 content hash for normalized Markdown text."""
    return hashlib.sha256((text or "").strip().encode("utf-8")).hexdigest()


def _now_ms() -> int:
    return int(time.time() * 1000)


# ---------------------------------------------------------------------------
# Firestore REST Value Encoding / Decoding (pure stdlib)
# ---------------------------------------------------------------------------


def py_to_fs_value(val: Any) -> dict:
    """Converts a Python JSON-compatible value into a Firestore v1 Value object."""
    if val is None:
        return {"nullValue": None}
    if isinstance(val, bool):
        return {"booleanValue": val}
    if isinstance(val, int):
        return {"integerValue": str(val)}
    if isinstance(val, float):
        return {"doubleValue": val}
    if isinstance(val, str):
        return {"stringValue": val}
    if isinstance(val, list):
        return {"arrayValue": {"values": [py_to_fs_value(v) for v in val]}}
    if isinstance(val, dict):
        return {"mapValue": {"fields": {str(k): py_to_fs_value(v) for k, v in val.items()}}}
    return {"stringValue": str(val)}


def fs_value_to_py(val: dict) -> Any:
    """Converts a Firestore v1 Value object back to a plain Python value."""
    if not isinstance(val, dict):
        return None
    if "nullValue" in val:
        return None
    if "booleanValue" in val:
        return bool(val["booleanValue"])
    if "integerValue" in val:
        try:
            return int(val["integerValue"])
        except Exception:
            return 0
    if "doubleValue" in val:
        return float(val["doubleValue"])
    if "stringValue" in val:
        return str(val["stringValue"])
    if "timestampValue" in val:
        return str(val["timestampValue"])
    if "arrayValue" in val:
        arr = val["arrayValue"]
        return [fs_value_to_py(v) for v in (arr.get("values") or [])]
    if "mapValue" in val:
        fields = (val["mapValue"] or {}).get("fields") or {}
        return {k: fs_value_to_py(v) for k, v in fields.items()}
    return None


def fs_doc_to_py(doc: dict) -> dict:
    """Converts a Firestore v1 Document JSON into a plain Python dictionary."""
    fields = doc.get("fields") or {}
    return {k: fs_value_to_py(v) for k, v in fields.items()}


def py_to_fs_doc(data: dict) -> dict:
    """Converts a plain Python dictionary into a Firestore v1 Document body."""
    return {"fields": {str(k): py_to_fs_value(v) for k, v in data.items()}}


# ---------------------------------------------------------------------------
# Firestore REST & Firebase Auth Transport (injectable for offline unit tests)
# ---------------------------------------------------------------------------


class FirestoreRestTransport:
    """Minimal stdlib HTTPS transport for Firebase Auth (Google tokens) and Firestore v1 REST API."""

    def __init__(self, firebase_config: dict, timeout: float = 12.0):
        self.api_key = str(firebase_config["apiKey"])
        self.project_id = str(firebase_config["projectId"])
        self.database_id = str(firebase_config.get("firestoreDatabaseId") or "(default)")
        self.timeout = timeout

    def _request_json(
        self,
        url: str,
        method: str = "GET",
        payload: Optional[dict] = None,
        headers: Optional[Dict[str, str]] = None,
        form_encoded: bool = False,
    ) -> dict:
        hdrs = dict(headers or {})
        data_bytes = None
        if payload is not None:
            if form_encoded:
                data_bytes = urllib.parse.urlencode(payload).encode("utf-8")
                hdrs.setdefault("Content-Type", "application/x-www-form-urlencoded")
            else:
                data_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                hdrs.setdefault("Content-Type", "application/json; charset=utf-8")
        req = urllib.request.Request(url, data=data_bytes, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            msg = err_body
            try:
                parsed = json.loads(err_body)
                if isinstance(parsed, dict) and isinstance(parsed.get("error"), dict):
                    msg = str(parsed["error"].get("message") or msg)
            except Exception:
                pass
            raise RuntimeError(f"HTTP {exc.code}: {_redact_error(msg)}") from exc
        except urllib.error.URLError as exc:
            raise ConnectionError(f"Network unreachable: {_redact_error(exc.reason)}") from exc

    def refresh_id_token(self, refresh_token: str) -> dict:
        url = f"{FIREBASE_SECURETOKEN_URL}?key={urllib.parse.quote(self.api_key)}"
        return self._request_json(
            url,
            method="POST",
            payload={"grant_type": "refresh_token", "refresh_token": refresh_token},
            form_encoded=True,
        )

    def lookup_account(self, id_token: str) -> dict:
        url = f"{FIREBASE_IDENTITY_TOOLKIT_BASE}/accounts:lookup?key={urllib.parse.quote(self.api_key)}"
        res = self._request_json(url, method="POST", payload={"idToken": id_token})
        users = res.get("users") or []
        return users[0] if users else {}

    def _documents_root(self) -> str:
        return (
            f"{FIRESTORE_API_BASE}/projects/{urllib.parse.quote(self.project_id)}"
            f"/databases/{urllib.parse.quote(self.database_id)}/documents"
        )

    def query_user_pieces(self, id_token: str, uid: str) -> Dict[str, dict]:
        url = f"{self._documents_root()}:runQuery"
        body = {
            "structuredQuery": {
                "from": [{"collectionId": "pieces"}],
                "where": {
                    "fieldFilter": {
                        "field": {"fieldPath": "ownerId"},
                        "op": "EQUAL",
                        "value": {"stringValue": uid},
                    }
                },
            }
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {id_token}",
                "Content-Type": "application/json; charset=utf-8",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                rows = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Firestore query HTTP {exc.code}: {err_body}") from exc
        except urllib.error.URLError as exc:
            raise ConnectionError(f"Network unreachable: {exc.reason}") from exc

        pieces: Dict[str, dict] = {}
        if isinstance(rows, list):
            for row in rows:
                doc = row.get("document") if isinstance(row, dict) else None
                if not doc:
                    continue
                parsed = fs_doc_to_py(doc)
                slug = sanitize_piece_slug(parsed.get("slug"))
                if slug:
                    pieces[slug] = parsed
        return pieces

    def upsert_piece(self, id_token: str, uid: str, slug: str, piece_doc: dict) -> dict:
        doc_id = f"{uid}__{slug}"
        url = f"{self._documents_root()}/pieces/{urllib.parse.quote(doc_id, safe='')}"
        res = self._request_json(
            url,
            method="PATCH",
            payload=py_to_fs_doc(piece_doc),
            headers={"Authorization": f"Bearer {id_token}"},
        )
        return fs_doc_to_py(res) if res else piece_doc


# ---------------------------------------------------------------------------
# Pure 3-Way Conflict-Safe Piece Merge Logic
# ---------------------------------------------------------------------------


def _normalize_piece_payload(
    *,
    uid: str,
    slug: str,
    title: str,
    version_texts: Dict[str, str],
    version_notes: Dict[str, str],
    seeds: List[dict],
    deleted_seed_ids: List[str],
    deleted: bool,
    created_at: int,
    updated_at: int,
    updated_by: str,
) -> dict:
    """Enforces Firestore rules bounds and safe version IDs consistently across all uploads and downloads."""
    clean_texts_all: Dict[str, str] = {}
    for k, v in (version_texts or {}).items():
        norm_v = normalize_version_id(k)
        if not norm_v:
            continue
        clean_texts_all[norm_v] = str(v or "").strip()[:500000]
    if not clean_texts_all:
        clean_texts_all = {"v001": ""}

    # Keep the latest 100 versions consistently across versions, versionTexts, and versionNotes
    versions = sorted(clean_texts_all.keys())[-100:]
    bounded_texts = {v: clean_texts_all[v] for v in versions}
    raw_notes_norm: Dict[str, str] = {}
    for k, v in (version_notes or {}).items():
        norm_v = normalize_version_id(k)
        if not norm_v:
            continue
        txt = str(v or "").strip()[:100000]
        if txt:
            raw_notes_norm[norm_v] = txt
    bounded_notes = {v: raw_notes_norm[v] for v in versions if v in raw_notes_norm}

    clean_created = max(1, int(created_at))
    clean_updated = max(clean_created, int(updated_at))
    clean_title = (str(title or slug.replace("-", " ")).strip().lower() or "untitled")[:200]
    clean_seeds = [
        {
            "id": str(s.get("id") or f"item-{clean_updated}-{idx + 1:02d}").strip()[:128] or f"item-{clean_updated}-{idx + 1:02d}",
            "text": str(s.get("text") or "").strip()[:5000],
            "tag": str(s.get("tag") or "seed").strip()[:32] or "seed",
            "origin": str(s.get("origin") or "desk note").strip()[:120] or "desk note",
            "version_id": format_version_label(s.get("version_id") or "v1")[:16],
        }
        for idx, s in enumerate((seeds or [])[:500])
        if isinstance(s, dict)
    ]
    clean_del_seeds = sorted({str(x).strip()[:128] for x in (deleted_seed_ids or []) if str(x).strip()})[-500:]
    clean_by = updated_by if updated_by in ("web", "macos") else "macos"
    return {
        "ownerId": str(uid)[:128],
        "slug": sanitize_piece_slug(slug),
        "title": clean_title,
        "versions": versions,
        "latestVersion": versions[-1],
        "versionTexts": bounded_texts,
        "versionNotes": bounded_notes,
        "seeds": clean_seeds,
        "deletedSeedIds": clean_del_seeds,
        "deleted": bool(deleted),
        "createdAt": clean_created,
        "updatedAt": clean_updated,
        "updatedBy": clean_by,
    }


def merge_piece_states(
    slug: str,
    uid: str,
    local: Optional[dict],
    remote: Optional[dict],
    base: Optional[dict],
    now_ms: Optional[int] = None,
) -> Tuple[Optional[dict], bool, bool, List[str]]:
    """Performs a lossless 3-way merge of one piece between local disk and Firestore.

    Returns:
      (merged_piece, needs_local_write, needs_remote_write, conflict_notes)
    """
    now = now_ms if now_ms is not None else _now_ms()
    base = base or {}
    base_v_hashes: Dict[str, str] = dict(base.get("version_hashes") or {})
    base_n_hashes: Dict[str, str] = dict(base.get("note_hashes") or {})
    base_deleted = bool(base.get("deleted", False))
    base_seed_ids = set(base.get("seed_ids") or [])

    # Handle missing on one side
    if local is None and remote is None:
        return None, False, False, []

    if local is None and remote is not None:
        # Always normalize remote payload to strip any malformed/traversal version keys before touching local disk
        clean_remote = _normalize_piece_payload(
            uid=uid,
            slug=slug,
            title=str(remote.get("title") or slug.replace("-", " ")),
            version_texts=dict(remote.get("versionTexts") or {"v001": ""}),
            version_notes=dict(remote.get("versionNotes") or {}),
            seeds=list(remote.get("seeds") or []),
            deleted_seed_ids=list(remote.get("deletedSeedIds") or []),
            deleted=bool(remote.get("deleted", False)),
            created_at=int(remote.get("createdAt") or now),
            updated_at=int(remote.get("updatedAt") or now),
            updated_by=str(remote.get("updatedBy") or "web"),
        )
        if clean_remote.get("deleted"):
            # Already deleted remotely and absent locally -> nothing to pull
            return clean_remote, False, False, []
        # New piece created on another machine (e.g., Chrome) -> pull to local
        return clean_remote, True, False, []

    if remote is None and local is not None:
        if local.get("deleted"):
            return local, False, False, []
        # New piece drafted offline on MacBook -> push to cloud
        created = int(local.get("createdAt") or now)
        doc = _normalize_piece_payload(
            uid=uid,
            slug=slug,
            title=str(local.get("title") or slug.replace("-", " ")),
            version_texts=dict(local.get("versionTexts") or {"v001": ""}),
            version_notes=dict(local.get("versionNotes") or {}),
            seeds=list(local.get("seeds") or []),
            deleted_seed_ids=list(local.get("deletedSeedIds") or []),
            deleted=False,
            created_at=created,
            updated_at=max(now, created),
            updated_by="macos",
        )
        return doc, False, True, []

    assert local is not None and remote is not None

    # Soft-delete reconciliation
    local_del = bool(local.get("deleted", False))
    remote_del = bool(remote.get("deleted", False))
    local_upd = int(local.get("updatedAt") or 0)
    remote_upd = int(remote.get("updatedAt") or 0)

    if local_del != remote_del:
        if local_del and not base_deleted:
            # Locally deleted since last sync
            if remote_upd > int(base.get("updatedAt") or 0):
                # Remote was edited after our baseline -> resurrect to avoid losing remote work
                merged_deleted = False
            else:
                merged_deleted = True
        elif remote_del and not base_deleted:
            # Remotely deleted since last sync
            local_any_changed = any(
                _text_hash(txt) != base_v_hashes.get(v)
                for v, txt in (local.get("versionTexts") or {}).items()
            )
            merged_deleted = not local_any_changed
        else:
            merged_deleted = remote_del if remote_upd >= local_upd else local_del
    else:
        merged_deleted = local_del

    # Merge versions & texts with conflict-safe snapshot creation (strictly skipping invalid version keys)
    local_texts: Dict[str, str] = {}
    for k, v in (local.get("versionTexts") or {}).items():
        nv = normalize_version_id(k)
        if nv:
            local_texts[nv] = str(v or "").strip()

    remote_texts: Dict[str, str] = {}
    for k, v in (remote.get("versionTexts") or {}).items():
        nv = normalize_version_id(k)
        if nv:
            remote_texts[nv] = str(v or "").strip()

    local_notes: Dict[str, str] = {}
    for k, v in (local.get("versionNotes") or {}).items():
        nv = normalize_version_id(k)
        if nv and str(v or "").strip():
            local_notes[nv] = str(v or "").strip()

    remote_notes: Dict[str, str] = {}
    for k, v in (remote.get("versionNotes") or {}).items():
        nv = normalize_version_id(k)
        if nv and str(v or "").strip():
            remote_notes[nv] = str(v or "").strip()

    all_versions = sorted(set(local_texts.keys()) | set(remote_texts.keys()))
    if not all_versions:
        all_versions = ["v001"]
        local_texts["v001"] = ""

    merged_texts: Dict[str, str] = {}
    merged_notes: Dict[str, str] = {}
    conflicts_to_append: List[Tuple[str, str, str]] = []  # (origin_v, local_text, local_note)
    conflict_messages: List[str] = []

    for v in all_versions:
        in_l = v in local_texts
        in_r = v in remote_texts
        l_txt = local_texts.get(v, "")
        r_txt = remote_texts.get(v, "")
        b_hash = base_v_hashes.get(v)

        if in_l and not in_r:
            if b_hash is not None and _text_hash(l_txt) == b_hash:
                # Version existed at baseline, unchanged locally, deleted remotely -> honor deletion
                continue
            merged_texts[v] = l_txt
        elif in_r and not in_l:
            if b_hash is not None and _text_hash(r_txt) == b_hash:
                # Version existed at baseline, unchanged remotely, deleted locally -> honor deletion
                continue
            merged_texts[v] = r_txt
        else:
            l_hash = _text_hash(l_txt)
            r_hash = _text_hash(r_txt)
            if l_hash == r_hash:
                merged_texts[v] = l_txt
            elif b_hash is not None and l_hash == b_hash:
                # Only remote changed
                merged_texts[v] = r_txt
            elif b_hash is not None and r_hash == b_hash:
                # Only local changed
                merged_texts[v] = l_txt
            elif not r_txt and l_txt:
                merged_texts[v] = l_txt
            elif not l_txt and r_txt:
                merged_texts[v] = r_txt
            else:
                # TRUE CONFLICT: both machines edited this same version differently offline!
                # Keep remote in `v` and preserve local edit as a brand-new snapshot version.
                merged_texts[v] = r_txt
                conflicts_to_append.append((v, l_txt, local_notes.get(v, "")))

        # Merge notes for surviving version `v`
        if v in merged_texts:
            ln = local_notes.get(v, "")
            rn = remote_notes.get(v, "")
            bn_hash = base_n_hashes.get(v)
            if ln == rn:
                if ln:
                    merged_notes[v] = ln
            elif bn_hash is not None and _text_hash(ln) == bn_hash:
                if rn:
                    merged_notes[v] = rn
            elif bn_hash is not None and _text_hash(rn) == bn_hash:
                if ln:
                    merged_notes[v] = ln
            elif not ln:
                merged_notes[v] = rn
            elif not rn:
                merged_notes[v] = ln
            else:
                merged_notes[v] = f"{rn}\n\n---\n\n{ln}"

    if not merged_texts:
        merged_texts["v001"] = ""

    # Create new version snapshots for any conflicting offline edits so zero prose is lost
    existing_nums = [int(v.lstrip("v")) for v in merged_texts.keys() if v.lstrip("v").isdigit()]
    next_num = (max(existing_nums) if existing_nums else 1) + 1
    for origin_v, conflict_txt, conflict_note in conflicts_to_append:
        new_v = f"v{next_num:03d}"
        next_num += 1
        merged_texts[new_v] = conflict_txt
        note_prefix = (
            f"Synced conflict snapshot from MacBook offline edit of {format_version_label(origin_v)}. "
            f"Use compare to review against {format_version_label(origin_v)}."
        )
        merged_notes[new_v] = f"{note_prefix}\n\n{conflict_note}".strip()
        conflict_messages.append(
            f"{slug}: preserved offline edit of {format_version_label(origin_v)} as {format_version_label(new_v)}"
        )

    # Cap consistently to latest 100 versions
    kept_versions = sorted(merged_texts.keys())[-100:]
    merged_texts = {v: merged_texts[v] for v in kept_versions}
    merged_notes = {v: merged_notes[v] for v in kept_versions if v in merged_notes}

    # Merge seeds (Cut & Seed Drawer) using stable IDs + deletion tombstones
    local_seeds = [s for s in (local.get("seeds") or []) if isinstance(s, dict) and s.get("id")]
    remote_seeds = [s for s in (remote.get("seeds") or []) if isinstance(s, dict) and s.get("id")]
    local_seed_map = {s["id"]: s for s in local_seeds}
    remote_seed_map = {s["id"]: s for s in remote_seeds}

    deleted_seed_ids = set(local.get("deletedSeedIds") or []) | set(remote.get("deletedSeedIds") or [])
    for sid in base_seed_ids:
        if sid not in local_seed_map or sid not in remote_seed_map:
            deleted_seed_ids.add(sid)

    merged_seeds: List[dict] = []
    seen_sids: set[str] = set()
    for src in (remote_seeds, local_seeds):
        for s in src:
            sid = str(s["id"])
            if sid in deleted_seed_ids or sid in seen_sids:
                continue
            seen_sids.add(sid)
            merged_seeds.append(
                {
                    "id": sid,
                    "text": str(s.get("text") or "").strip(),
                    "tag": str(s.get("tag") or "seed"),
                    "origin": str(s.get("origin") or "desk note"),
                    "version_id": str(s.get("version_id") or "v1"),
                }
            )
    merged_seeds = merged_seeds[:500]
    deleted_seed_list = sorted(deleted_seed_ids)[-500:]

    # Title reconciliation (prefer changed side vs baseline, else newer timestamp)
    base_title = str(base.get("title") or "")
    l_title = str(local.get("title") or slug.replace("-", " ")).strip().lower() or "untitled"
    r_title = str(remote.get("title") or slug.replace("-", " ")).strip().lower() or "untitled"
    if l_title == r_title:
        merged_title = l_title
    elif base_title and l_title == base_title:
        merged_title = r_title
    elif base_title and r_title == base_title:
        merged_title = l_title
    else:
        merged_title = r_title if remote_upd >= local_upd else l_title

    # Always preserve existing remote document's immutable createdAt so Firestore PATCH never mutates it
    remote_created = int(remote.get("createdAt") or 0)
    local_created = int(local.get("createdAt") or 0)
    created_at = remote_created if remote_created > 0 else (local_created if local_created > 0 else now)

    def _same_piece_state(a_texts: dict, a_notes: dict, a_seeds: list, a_title: str, a_del: bool) -> bool:
        if a_title != merged_title or bool(a_del) != bool(merged_deleted):
            return False
        if set(a_texts.keys()) != set(merged_texts.keys()):
            return False
        for k, v in merged_texts.items():
            if _text_hash(a_texts.get(k, "")) != _text_hash(v):
                return False
        if set(a_notes.keys()) != set(merged_notes.keys()):
            return False
        for k, v in merged_notes.items():
            if _text_hash(a_notes.get(k, "")) != _text_hash(v):
                return False
        if [s.get("id") for s in a_seeds] != [s.get("id") for s in merged_seeds]:
            return False
        return True

    needs_local = not _same_piece_state(local_texts, local_notes, local_seeds, l_title, local_del)
    needs_remote = not _same_piece_state(remote_texts, remote_notes, remote_seeds, r_title, remote_del)

    updated_at = max(now, created_at, remote_upd) if needs_remote else max(remote_upd, created_at)
    merged_doc = _normalize_piece_payload(
        uid=uid,
        slug=slug,
        title=merged_title,
        version_texts=merged_texts,
        version_notes=merged_notes,
        seeds=merged_seeds,
        deleted_seed_ids=deleted_seed_list,
        deleted=bool(merged_deleted),
        created_at=created_at,
        updated_at=updated_at,
        updated_by="macos" if needs_remote else str(remote.get("updatedBy") or "web"),
    )
    return merged_doc, needs_local, needs_remote, conflict_messages


# ---------------------------------------------------------------------------
# CloudSyncEngine: Manages Auth, Local State Snapshots & Background Sync Loop
# ---------------------------------------------------------------------------


class CloudSyncEngine:
    """Offline-first two-way sync coordinator for a local StudioSessionManager workspace."""

    def __init__(
        self,
        manager: StudioSessionManager,
        firebase_config: Optional[dict] = None,
        transport: Optional[Any] = None,
        cloud_url: Optional[str] = None,
        auto_start_background: bool = True,
        config_dir: Optional[Path] = None,
    ):
        self.manager = manager
        self.workspace_dir = manager.workspace_dir
        self.config_dir = Path(config_dir) if config_dir is not None else secure_app_config_dir()
        self.config_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.config_dir, 0o700)
        except OSError:
            pass

        ws_key = _workspace_key(self.workspace_dir)
        # Store OAuth tokens and cloud config outside ~/Documents so iCloud Drive / workspace backups never capture them
        self.auth_file = self.config_dir / f"cloud_auth_{ws_key}.json"
        self.config_file = self.config_dir / f"cloud_config_{ws_key}.json"
        self.state_file = self.config_dir / f"sync_state_{ws_key}.json"
        self._legacy_auth_file = self.workspace_dir / ".cloud_auth.json"
        self._legacy_config_file = self.workspace_dir / ".cloud_config.json"
        self._legacy_state_file = self.workspace_dir / ".sync_state.json"

        self.firebase_config = (
            firebase_config
            if firebase_config is not None
            else load_firebase_config(self.workspace_dir, config_dir=self.config_dir)
        )
        raw_cloud = (
            cloud_url
            if cloud_url is not None
            else load_default_cloud_url(self.workspace_dir, config_dir=self.config_dir)
        )
        self.cloud_url = validate_cloud_url(raw_cloud, allow_empty=True) if raw_cloud else ""
        self.transport = transport or (
            FirestoreRestTransport(self.firebase_config) if self.firebase_config else None
        )

        self._lock = threading.RLock()
        self._sync_in_progress = False
        self._stop_event = threading.Event()
        self._debounce_timer: Optional[threading.Timer] = None
        self._pending_handoff_state: Optional[str] = None
        self._pending_handoff_created: float = 0.0
        self._auto_start_background = auto_start_background

        self._auth: Dict[str, Any] = self._load_auth()
        self._state: Dict[str, Any] = self._load_state()
        self._status: Dict[str, Any] = {
            "configured": bool(self.firebase_config),
            "project_id": str((self.firebase_config or {}).get("projectId") or ""),
            "signed_in": bool(self.firebase_config and self._auth.get("refresh_token") and self._auth.get("uid")),
            "email": self._auth.get("email") or "",
            "uid": self._auth.get("uid") or "",
            "state": "idle" if (self.firebase_config and self._auth.get("refresh_token")) else "local",
            "last_synced_at": self._state.get("last_synced_at"),
            "last_error": "",
            "conflicts": [],
            "sync_rev": 0,
            "cloud_url": self.cloud_url,
        }

        self._bg_thread: Optional[threading.Thread] = None
        if auto_start_background and self.firebase_config:
            self._start_background_thread()

    def _start_background_thread(self) -> None:
        if self._bg_thread is not None and self._bg_thread.is_alive():
            return
        self._bg_thread = threading.Thread(
            target=self._background_loop, name="StudioCloudSyncLoop", daemon=True
        )
        self._bg_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        with self._lock:
            if self._debounce_timer:
                self._debounce_timer.cancel()
                self._debounce_timer = None

    # ---- Persistence helpers ----

    def _load_auth(self) -> dict:
        if self.auth_file.is_file():
            try:
                raw = json.loads(self.auth_file.read_text(encoding="utf-8"))
                return raw if isinstance(raw, dict) else {}
            except Exception:
                return {}
        # Migrate legacy .cloud_auth.json out of ~/Documents into private config_dir and delete the legacy copy
        if self._legacy_auth_file.is_file():
            try:
                raw = json.loads(self._legacy_auth_file.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and raw:
                    self._save_auth(raw)
                try:
                    self._legacy_auth_file.unlink()
                except OSError:
                    pass
                return raw if isinstance(raw, dict) else {}
            except Exception:
                return {}
        return {}

    def _save_auth(self, payload: dict) -> None:
        atomic_write_json(self.auth_file, payload, mode=0o600)

    def _load_state(self) -> dict:
        for cand in (self.state_file, self._legacy_state_file):
            if cand.is_file():
                try:
                    raw = json.loads(cand.read_text(encoding="utf-8"))
                    if isinstance(raw, dict):
                        raw.setdefault("pieces", {})
                        return raw
                except Exception:
                    continue
        return {"pieces": {}, "last_synced_at": None}

    def _save_state(self) -> None:
        atomic_write_json(self.state_file, self._state, mode=0o600)

    # ---- Public status, BYOF configuration & Google auth handoff ----

    def get_status(self) -> dict:
        with self._lock:
            return dict(self._status)

    def is_handoff_pending(self) -> bool:
        with self._lock:
            if not self._pending_handoff_state:
                return False
            return (time.time() - self._pending_handoff_created) <= 600

    def allowed_handoff_origin(self) -> str:
        with self._lock:
            return extract_origin(self.cloud_url)

    def configure_firebase(self, firebase_config: dict, cloud_url: str = "") -> dict:
        """Saves a user-supplied Bring-Your-Own-Firebase config in private app support storage (0600)."""
        if not isinstance(firebase_config, dict):
            raise ValueError("Firebase configuration must be a JSON object.")
        api_key = str(firebase_config.get("apiKey") or "").strip()
        project_id = str(firebase_config.get("projectId") or "").strip()
        db_id = str(firebase_config.get("firestoreDatabaseId") or "untitled-fiction-studio-db").strip()
        if not api_key or not project_id:
            raise ValueError("Firebase config must include at least 'apiKey' and 'projectId'.")
        if api_key.startswith("YOUR_") or project_id.startswith("YOUR_"):
            raise ValueError("Replace placeholder values with your own Firebase Web App config.")

        clean_cfg = dict(firebase_config)
        clean_cfg["apiKey"] = api_key
        clean_cfg["projectId"] = project_id
        clean_cfg["firestoreDatabaseId"] = db_id or "(default)"
        raw_url = (cloud_url or str(clean_cfg.get("cloudRunUrl") or "")).strip()
        clean_url = validate_cloud_url(raw_url, allow_empty=True)

        payload = {"firebase_config": clean_cfg, "cloud_url": clean_url}
        atomic_write_json(self.config_file, payload, mode=0o600)

        with self._lock:
            # Reset prior auth and sync baseline if switching Firebase projects
            old_pid = str((self.firebase_config or {}).get("projectId") or "")
            if old_pid and old_pid != project_id:
                self._auth = {}
                self._state = {"pieces": {}, "last_synced_at": None}
                for fpath in (self.auth_file, self._legacy_auth_file, self.state_file, self._legacy_state_file):
                    if fpath.exists():
                        try:
                            fpath.unlink()
                        except OSError:
                            pass
            self.firebase_config = clean_cfg
            self.cloud_url = clean_url
            self.transport = FirestoreRestTransport(clean_cfg)
            self._status.update(
                {
                    "configured": True,
                    "project_id": project_id,
                    "cloud_url": clean_url,
                    "signed_in": bool(self._auth.get("refresh_token") and self._auth.get("uid")),
                    "email": self._auth.get("email") or "",
                    "uid": self._auth.get("uid") or "",
                    "state": "idle" if self._auth.get("refresh_token") else "local",
                    "last_error": "",
                }
            )
            if self._auto_start_background:
                self._start_background_thread()
            return dict(self._status)

    def clear_firebase_config(self) -> dict:
        """Removes local BYOF config and signs out, keeping local Markdown files intact."""
        self.sign_out()
        for fpath in (self.config_file, self._legacy_config_file):
            if fpath.exists():
                try:
                    fpath.unlink()
                except OSError:
                    pass
        with self._lock:
            self.firebase_config = load_firebase_config(self.workspace_dir, config_dir=self.config_dir)
            self.cloud_url = load_default_cloud_url(self.workspace_dir, config_dir=self.config_dir)
            self.transport = FirestoreRestTransport(self.firebase_config) if self.firebase_config else None
            self._status.update(
                {
                    "configured": bool(self.firebase_config),
                    "project_id": str((self.firebase_config or {}).get("projectId") or ""),
                    "cloud_url": self.cloud_url,
                    "signed_in": False,
                    "email": "",
                    "uid": "",
                    "state": "local",
                    "last_error": "",
                }
            )
            return dict(self._status)

    def begin_google_handoff(self, local_origin: str, cloud_url: Optional[str] = None) -> dict:
        """Generates a one-time CSRF nonce and validated HTTPS URL to complete Google Sign-In in the browser."""
        safe_local = validate_local_origin(local_origin)
        target_raw = (cloud_url if cloud_url is not None else self.cloud_url) or ""
        if not target_raw.strip():
            raise ValueError(
                "Hosted cloud studio URL is not configured yet. Add your Cloud Run URL in Firebase setup first."
            )
        target_cloud = validate_cloud_url(target_raw)
        nonce = secrets.token_urlsafe(24)
        with self._lock:
            self._pending_handoff_state = nonce
            self._pending_handoff_created = time.time()
        callback_url = f"{safe_local}/api/sync/auth-callback"
        query = urllib.parse.urlencode({"desktop_callback": callback_url, "state": nonce})
        return {"handoff_url": f"{target_cloud}/?{query}", "state": nonce}

    def complete_google_handoff(
        self,
        *,
        state: str,
        refresh_token: str,
        id_token: str,
        uid: str = "",
        email: str = "",
    ) -> dict:
        """Validates browser handoff CSRF state + verifies both id_token and refresh_token with Firebase Auth."""
        with self._lock:
            expected = self._pending_handoff_state
            age = time.time() - self._pending_handoff_created
            if not expected or not state or not secrets.compare_digest(expected, state) or age > 600:
                raise ValueError("Sign-in handoff expired or invalid. Please click Connect with Google again.")
            self._pending_handoff_state = None

        if not self.transport:
            raise ValueError("Cloud sync is not configured.")
        if not refresh_token or not id_token:
            raise ValueError("Missing Firebase credentials from browser handoff.")

        # Fail closed: verify id_token with Firebase Auth and never trust caller-asserted uid/email
        acct = self.transport.lookup_account(id_token)
        verified_uid = str((acct or {}).get("localId") or "").strip()
        verified_email = str((acct or {}).get("email") or "").strip()
        if not verified_uid:
            raise ValueError("Could not verify Google account credentials with Firebase.")

        # Also verify refresh_token belongs to the exact same verified account
        refreshed = self.transport.refresh_id_token(refresh_token)
        refreshed_uid = str((refreshed or {}).get("user_id") or "").strip()
        refreshed_id = str((refreshed or {}).get("id_token") or (refreshed or {}).get("idToken") or "").strip()
        refreshed_rt = str((refreshed or {}).get("refresh_token") or (refreshed or {}).get("refreshToken") or refresh_token).strip()
        expires_in = int((refreshed or {}).get("expires_in") or 3600)
        if not refreshed_id or (refreshed_uid and refreshed_uid != verified_uid):
            raise ValueError("Refresh token verification failed or account mismatch.")

        with self._lock:
            self._auth = {
                "uid": verified_uid,
                "email": verified_email,
                "refresh_token": refreshed_rt,
                "id_token": refreshed_id,
                "expires_at": time.time() + max(60, expires_in - 60),
            }
            self._save_auth(self._auth)
            self._status.update(
                {
                    "signed_in": True,
                    "email": verified_email,
                    "uid": verified_uid,
                    "state": "syncing",
                    "last_error": "",
                }
            )
        return self.sync_now()

    def sign_out(self) -> dict:
        with self._lock:
            self._auth = {}
            self._pending_handoff_state = None
            for fpath in (self.auth_file, self._legacy_auth_file):
                if fpath.exists():
                    try:
                        fpath.unlink()
                    except OSError:
                        pass
            self._status.update(
                {
                    "signed_in": False,
                    "email": "",
                    "uid": "",
                    "state": "local",
                    "last_error": "",
                    "conflicts": [],
                }
            )
            return dict(self._status)

    def schedule_sync(self, delay_sec: float = 1.5) -> None:
        """Schedules a debounced background sync after any local write."""
        with self._lock:
            if not self._auth.get("refresh_token") or not self.transport:
                return
            if self._debounce_timer:
                self._debounce_timer.cancel()
            timer = threading.Timer(delay_sec, self._safe_sync_once)
            timer.daemon = True
            self._debounce_timer = timer
            timer.start()

    def _safe_sync_once(self) -> None:
        try:
            self.sync_now()
        except Exception:
            pass

    def _background_loop(self) -> None:
        # Initial brief pause so server startup finishes cleanly
        if self._stop_event.wait(1.2):
            return
        while not self._stop_event.is_set():
            if self._auth.get("refresh_token"):
                self._safe_sync_once()
            if self._stop_event.wait(20.0):
                return

    def _ensure_valid_id_token(self) -> Tuple[str, str]:
        with self._lock:
            uid = str(self._auth.get("uid") or "")
            refresh_token = str(self._auth.get("refresh_token") or "")
            id_token = str(self._auth.get("id_token") or "")
            expires_at = float(self._auth.get("expires_at") or 0.0)

        if not uid or not refresh_token or not self.transport:
            raise ValueError("Not signed in to cloud sync.")

        if id_token and time.time() < expires_at:
            return uid, id_token

        refreshed = self.transport.refresh_id_token(refresh_token)
        new_id = str(refreshed.get("id_token") or refreshed.get("idToken") or "")
        new_refresh = str(refreshed.get("refresh_token") or refreshed.get("refreshToken") or refresh_token)
        new_uid = str(refreshed.get("user_id") or uid)
        expires_in = int(refreshed.get("expires_in") or 3600)
        if not new_id:
            raise RuntimeError("Could not refresh Firebase ID token.")

        with self._lock:
            self._auth["id_token"] = new_id
            self._auth["refresh_token"] = new_refresh
            self._auth["uid"] = new_uid
            self._auth["expires_at"] = time.time() + max(60, expires_in - 60)
            self._save_auth(self._auth)
        return new_uid, new_id

    # ---- Reading & writing local workspace pieces ----

    def _read_local_pieces(self, uid: str) -> Dict[str, dict]:
        pieces: Dict[str, dict] = {}
        pieces_dir = self.manager.pieces_dir
        if not pieces_dir.exists():
            return pieces

        with self.manager._lock:
            for pdir in sorted(pieces_dir.iterdir()):
                if not pdir.is_dir() or pdir.name.startswith("."):
                    continue
                slug = sanitize_piece_slug(pdir.name)
                versions = self.manager._versions_for(slug)
                version_texts: Dict[str, str] = {}
                latest_mtime_ms = 0
                earliest_mtime_ms = 0
                for v in versions:
                    vpath = pdir / "versions" / f"{v}.md"
                    txt = self.manager._read_version_text(slug, v).strip()
                    version_texts[v] = txt
                    if vpath.exists():
                        mt = int(vpath.stat().st_mtime * 1000)
                        latest_mtime_ms = max(latest_mtime_ms, mt)
                        earliest_mtime_ms = mt if earliest_mtime_ms == 0 else min(earliest_mtime_ms, mt)

                raw_notes = self.manager.get_version_notes(slug, versions)
                version_notes = {
                    v: (raw_notes.get(v) or "").strip()
                    for v in versions
                    if (raw_notes.get(v) or "").strip()
                }
                seeds = self.manager._load_seeds(pdir)
                title = self.manager._read_piece_title(pdir)

                base_info = (self._state.get("pieces") or {}).get(slug) or {}
                created_at = int(base_info.get("createdAt") or earliest_mtime_ms or _now_ms())
                updated_at = max(latest_mtime_ms, created_at)
                pieces[slug] = {
                    "ownerId": uid,
                    "slug": slug,
                    "title": title,
                    "versions": versions,
                    "latestVersion": versions[-1] if versions else "v001",
                    "versionTexts": version_texts,
                    "versionNotes": version_notes,
                    "seeds": seeds,
                    "deletedSeedIds": list(base_info.get("deletedSeedIds") or []),
                    "deleted": False,
                    "createdAt": created_at,
                    "updatedAt": updated_at,
                    "updatedBy": "macos",
                }

            # Represent pieces in `.trash/` that were previously synced as soft-deleted
            trash_dir = pieces_dir / ".trash"
            if trash_dir.exists():
                for tdir in sorted(trash_dir.iterdir()):
                    if not tdir.is_dir() or tdir.name.startswith("."):
                        continue
                    slug = sanitize_piece_slug(tdir.name)
                    if slug in pieces:
                        continue
                    base_info = (self._state.get("pieces") or {}).get(slug)
                    if base_info:
                        mt = int(tdir.stat().st_mtime * 1000)
                        created_at = int(base_info.get("createdAt") or mt or _now_ms())
                        pieces[slug] = {
                            "ownerId": uid,
                            "slug": slug,
                            "title": str(base_info.get("title") or slug.replace("-", " ")),
                            "versions": list(base_info.get("versions") or ["v001"]),
                            "latestVersion": str(base_info.get("latestVersion") or "v001"),
                            "versionTexts": {"v001": ""},
                            "versionNotes": {},
                            "seeds": [],
                            "deletedSeedIds": list(base_info.get("deletedSeedIds") or []),
                            "deleted": True,
                            "createdAt": created_at,
                            "updatedAt": max(mt, created_at),
                            "updatedBy": "macos",
                        }
        return pieces

    def _apply_merged_to_local(self, slug: str, merged: dict) -> None:
        """Applies a merged piece document atomically to `<workspace_dir>/pieces/<slug>`."""
        with self.manager._lock:
            clean_slug = sanitize_piece_slug(slug)
            pdir = resolve_within(self.manager.pieces_dir, self.manager.pieces_dir / clean_slug)
            trash_dir = self.manager.pieces_dir / ".trash"

            if merged.get("deleted"):
                if pdir.exists() and pdir.is_dir():
                    trash_dir.mkdir(parents=True, exist_ok=True)
                    dest = resolve_within(trash_dir, trash_dir / clean_slug)
                    if dest.exists():
                        shutil.rmtree(dest, ignore_errors=True)
                    shutil.move(str(pdir), str(dest))
                return

            # If piece was previously trashed locally and resurrected remotely, remove trash copy
            if trash_dir.exists():
                trashed = resolve_within(trash_dir, trash_dir / clean_slug)
                if trashed.exists() and not pdir.exists():
                    shutil.move(str(trashed), str(pdir))

            versions_dir = resolve_within(pdir, pdir / "versions")
            notes_dir = resolve_within(pdir, pdir / "notes")
            versions_dir.mkdir(parents=True, exist_ok=True)

            raw_version_texts: Dict[str, str] = merged.get("versionTexts") or {}
            version_texts: Dict[str, str] = {}
            for raw_v, txt in raw_version_texts.items():
                nv = normalize_version_id(raw_v)
                if nv:
                    version_texts[nv] = str(txt or "").strip()[:500000]
            versions = sorted(version_texts.keys())[-100:]
            if not versions:
                versions = ["v001"]
                version_texts = {"v001": ""}

            # Remove local versions that were deleted in merged state (move to per-piece .trash)
            existing_vs = sorted(
                v.stem for v in versions_dir.glob("v*.md") if normalize_version_id(v.stem) == v.stem
            )
            for old_v in existing_vs:
                if old_v not in version_texts:
                    v_trash = resolve_within(pdir, pdir / ".trash")
                    v_trash.mkdir(parents=True, exist_ok=True)
                    shutil.move(
                        str(resolve_within(versions_dir, versions_dir / f"{old_v}.md")),
                        str(resolve_within(v_trash, v_trash / f"{old_v}.md")),
                    )

            for v in versions:
                body = (version_texts.get(v) or "").strip()
                atomic_write_text(
                    resolve_within(versions_dir, versions_dir / f"{v}.md"),
                    (body + "\n") if body else "",
                )

            latest_v = versions[-1]
            latest_body = (version_texts.get(latest_v) or "").strip()
            atomic_write_text(resolve_within(pdir, pdir / "draft.md"), (latest_body + "\n") if latest_body else "")
            atomic_write_json(
                resolve_within(pdir, pdir / "meta.json"),
                {"title": (str(merged.get("title") or "untitled").strip().lower() or "untitled")[:200]},
            )
            atomic_write_json(resolve_within(pdir, pdir / "seeds.json"), (merged.get("seeds") or [])[:500])

            raw_notes: Dict[str, str] = merged.get("versionNotes") or {}
            version_notes: Dict[str, str] = {}
            for raw_v, ntxt in raw_notes.items():
                nv = normalize_version_id(raw_v)
                if nv and nv in version_texts and str(ntxt or "").strip():
                    version_notes[nv] = str(ntxt).strip()[:100000]

            if notes_dir.exists():
                for nf in notes_dir.glob("v*.md"):
                    if nf.stem not in version_notes:
                        try:
                            nf.unlink()
                        except OSError:
                            pass
            for v, ntxt in version_notes.items():
                atomic_write_text(resolve_within(notes_dir, notes_dir / f"{v}.md"), ntxt + "\n")

            if latest_body:
                self.manager._mirror_local_backup(clean_slug, latest_v, latest_body)

    def _record_baseline(self, slug: str, merged: dict) -> None:
        v_texts = merged.get("versionTexts") or {}
        v_notes = merged.get("versionNotes") or {}
        self._state.setdefault("pieces", {})[slug] = {
            "title": merged.get("title") or "untitled",
            "deleted": bool(merged.get("deleted", False)),
            "createdAt": int(merged.get("createdAt") or _now_ms()),
            "updatedAt": int(merged.get("updatedAt") or _now_ms()),
            "versions": list(merged.get("versions") or sorted(v_texts.keys())),
            "latestVersion": merged.get("latestVersion") or "v001",
            "version_hashes": {k: _text_hash(v) for k, v in v_texts.items()},
            "note_hashes": {k: _text_hash(v) for k, v in v_notes.items() if (v or "").strip()},
            "seed_ids": [s.get("id") for s in (merged.get("seeds") or []) if isinstance(s, dict) and s.get("id")],
            "deletedSeedIds": list(merged.get("deletedSeedIds") or []),
        }

    # ---- Main 2-way sync entry point ----

    def sync_now(self) -> dict:
        """Runs one full offline-safe two-way synchronization pass."""
        with self._lock:
            if self._sync_in_progress:
                return dict(self._status)
            if not self._auth.get("refresh_token") or not self.transport:
                self._status["state"] = "local"
                return dict(self._status)
            self._sync_in_progress = True
            self._status["state"] = "syncing"
            self._status["last_error"] = ""

        try:
            uid, id_token = self._ensure_valid_id_token()
            remote_pieces = self.transport.query_user_pieces(id_token, uid)
            local_pieces = self._read_local_pieces(uid)

            # Avoid pushing an empty starter 'untitled' placeholder if cloud already has real pieces
            if (
                set(local_pieces.keys()) == {"untitled"}
                and not (local_pieces["untitled"]["versionTexts"].get("v001") or "").strip()
                and not local_pieces["untitled"]["seeds"]
                and remote_pieces
                and "untitled" not in remote_pieces
                and "untitled" not in (self._state.get("pieces") or {})
            ):
                local_pieces = {}

            all_slugs = sorted(set(local_pieces.keys()) | set(remote_pieces.keys()))
            local_changed = False
            all_conflicts: List[str] = []

            for slug in all_slugs:
                base = (self._state.get("pieces") or {}).get(slug)
                merged, needs_local, needs_remote, conflicts = merge_piece_states(
                    slug=slug,
                    uid=uid,
                    local=local_pieces.get(slug),
                    remote=remote_pieces.get(slug),
                    base=base,
                )
                if merged is None:
                    continue
                if needs_local:
                    self._apply_merged_to_local(slug, merged)
                    local_changed = True
                if needs_remote:
                    self.transport.upsert_piece(id_token, uid, slug, merged)
                self._record_baseline(slug, merged)
                all_conflicts.extend(conflicts)

            synced_ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            with self._lock:
                self._state["last_synced_at"] = synced_ts
                self._save_state()
                if local_changed:
                    self._status["sync_rev"] = int(self._status.get("sync_rev") or 0) + 1
                self._status.update(
                    {
                        "state": "synced",
                        "last_synced_at": synced_ts,
                        "last_error": "",
                        "conflicts": all_conflicts,
                    }
                )
                return dict(self._status)
        except ConnectionError as exc:
            with self._lock:
                self._status["state"] = "offline"
                self._status["last_error"] = _redact_error(exc)
                return dict(self._status)
        except Exception as exc:
            with self._lock:
                self._status["state"] = "error"
                self._status["last_error"] = _redact_error(exc)
                return dict(self._status)
        finally:
            with self._lock:
                self._sync_in_progress = False
