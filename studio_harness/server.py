"""Hardened local offline & Cloud Run HTTP/REST API server for Untitled Fiction Studio."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
from typing import Optional, Tuple
from urllib.parse import parse_qs, urlparse
import webbrowser

from .cloud_sync import CloudSyncEngine, load_default_cloud_url, load_firebase_config
from .session import StudioSessionManager
from .workspace import format_version_label, resolve_workspace_dir, sanitize_piece_slug

STATIC_DIR = Path(__file__).parent / "static"
MAX_REQUEST_BODY_BYTES = 2 * 1024 * 1024  # 2 MiB hard ceiling (protects local & public Cloud Run)
_SAFE_FILENAME_RE = re.compile(r"[^a-z0-9._-]+")

LOCAL_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; "
    "font-src 'self'; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'none'; "
    "frame-ancestors 'none'; "
    "form-action 'self'"
)

CLOUD_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' https://www.gstatic.com https://apis.google.com; "
    "style-src 'self' 'unsafe-inline'; "
    "font-src 'self'; "
    "img-src 'self' data: https://*.googleusercontent.com; "
    "connect-src 'self' https://www.gstatic.com https://apis.google.com "
    "https://identitytoolkit.googleapis.com https://securetoken.googleapis.com "
    "https://firestore.googleapis.com https://*.googleapis.com https://*.firebaseapp.com "
    "http://localhost:* http://127.0.0.1:*; "
    "frame-src https://*.firebaseapp.com https://*.web.app https://accounts.google.com; "
    "object-src 'none'; "
    "base-uri 'none'; "
    "frame-ancestors 'none'; "
    "form-action 'self'"
)


class PayloadTooLargeError(ValueError):
    """Raised when an HTTP request body exceeds MAX_REQUEST_BODY_BYTES."""


def _is_cloud_env() -> bool:
    return os.environ.get("STUDIO_CLOUD_MODE") == "1" or bool(os.environ.get("K_SERVICE"))


def _safe_export_filename(name: str) -> str:
    cleaned = _SAFE_FILENAME_RE.sub("-", str(name or "untitled.md").lower()).strip(".-")
    return cleaned[:160] or "untitled.md"


def render_export_bytes(
    slug: str,
    title: str,
    version_label: str,
    text: str,
    fmt: str = "md",
) -> Tuple[str, str, bytes]:
    """Statelessly renders clean Markdown (.md) or Standard Manuscript Format (.rtf) bytes."""
    clean_slug = sanitize_piece_slug(slug)
    clean_title = (str(title or clean_slug.replace("-", " ")).strip()[:200]).title()
    v_lbl = format_version_label(version_label or "v1")
    body = str(text or "").strip()[:500000]
    words = len(body.split())
    paras = [p.strip() for p in body.split("\n\n") if p.strip()]

    if fmt.lower() == "rtf":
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
            rf"{{\pard\qr\f0\fs24 {_rtf_esc(clean_title)} / {_rtf_esc(v_lbl)} / {words} words\par}}",
            r"{\pard\qc\sb720\sa480\f0\fs28\b " + _rtf_esc(clean_title.upper()) + r"\b0\par}",
        ]
        for p in paras:
            if p in ("* * *", "***", "---"):
                rtf_lines.append(r"{\pard\qc\sl480\slmult1\f0\fs24 #\par}")
            else:
                rtf_lines.append(r"{\pard\fi720\sl480\slmult1\f0\fs24 " + _rtf_esc(p) + r"\par}")
        rtf_lines.append("}")
        raw_bytes = "\n".join(rtf_lines).encode("utf-8")
        fname = _safe_export_filename(f"{clean_slug}-{v_lbl}-manuscript.rtf")
        return (fname, "application/rtf", raw_bytes)

    md_content = f"# {clean_title}\n\n{body}\n"
    fname = _safe_export_filename(f"{clean_slug}-{v_lbl}.md")
    return (fname, "text/markdown; charset=utf-8", md_content.encode("utf-8"))


class StudioRequestHandler(BaseHTTPRequestHandler):
    manager: Optional[StudioSessionManager] = None
    cloud_mode: bool = False
    sync_engine: Optional[CloudSyncEngine] = None

    def version_string(self) -> str:
        return "UntitledFictionStudio"

    def log_message(self, format: str, *args) -> None:
        return

    # ---- Per-server state accessors ----

    def _is_cloud(self) -> bool:
        return bool(getattr(self.server, "cloud_mode", self.cloud_mode))

    def _get_manager(self) -> StudioSessionManager:
        mgr = getattr(self.server, "studio_manager", None) or self.manager
        if mgr is None:
            mgr = StudioSessionManager(resolve_workspace_dir())
            self.server.studio_manager = mgr  # type: ignore[attr-defined]
        return mgr

    def _get_sync_engine(self) -> Optional[CloudSyncEngine]:
        if hasattr(self.server, "sync_engine"):
            return getattr(self.server, "sync_engine")
        return self.sync_engine

    def _get_studio_token(self) -> str:
        return str(getattr(self.server, "studio_token", "") or "")

    def _bound_port(self) -> int:
        try:
            return int(self.server.server_address[1])
        except Exception:
            return 8765

    # ---- Localhost isolation, DNS rebinding, CSRF & Origin guards ----

    def _is_valid_local_host(self) -> bool:
        """Blocks DNS rebinding by requiring Host to match localhost/127.0.0.1 on the bound port."""
        host_hdr = (self.headers.get("Host") or "").strip().lower()
        if not host_hdr:
            return False
        port = self._bound_port()
        allowed = {
            f"127.0.0.1:{port}",
            f"localhost:{port}",
            f"[::1]:{port}",
        }
        if port == 80:
            allowed.update({"127.0.0.1", "localhost", "[::1]"})
        return host_hdr in allowed

    def _allowed_local_origins(self) -> set[str]:
        port = self._bound_port()
        return {
            f"http://127.0.0.1:{port}",
            f"http://localhost:{port}",
            f"http://[::1]:{port}",
        }

    def _verify_local_request(self, *, require_token: bool = True) -> bool:
        """Enforces Host, Origin, Sec-Fetch-Site, and per-launch X-Studio-Token on local API calls."""
        if self._is_cloud():
            return True

        if not self._is_valid_local_host():
            self._send_json({"error": "FORBIDDEN", "message": "Invalid Host header."}, status=403)
            return False

        origin = (self.headers.get("Origin") or "").strip().lower()
        if origin and origin not in self._allowed_local_origins():
            self._send_json({"error": "FORBIDDEN", "message": "Cross-origin access is blocked."}, status=403)
            return False

        sec_fetch_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if sec_fetch_site and sec_fetch_site not in ("same-origin", "none"):
            self._send_json({"error": "FORBIDDEN", "message": "Cross-site requests are blocked."}, status=403)
            return False

        if require_token:
            expected = self._get_studio_token()
            provided = (self.headers.get("X-Studio-Token") or "").strip()
            if not expected or not provided or not secrets.compare_digest(expected, provided):
                self._send_json({"error": "FORBIDDEN", "message": "Missing or invalid studio session token."}, status=403)
                return False

        return True

    def _handoff_cors_origin(self) -> Optional[str]:
        """Returns the exact Origin header ONLY when a Google handoff is pending AND Origin matches configured cloud_url."""
        if self._is_cloud():
            return None
        engine = self._get_sync_engine()
        if engine is None or not engine.is_handoff_pending():
            return None
        expected_origin = engine.allowed_handoff_origin()
        req_origin = (self.headers.get("Origin") or "").strip()
        if expected_origin and req_origin and secrets.compare_digest(expected_origin, req_origin):
            return expected_origin
        return None

    # ---- Security headers & response helpers ----

    def _send_security_headers(self, *, is_html: bool = False, allow_cross_origin_resource: bool = False) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=(), usb=()")
        if not allow_cross_origin_resource:
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        if is_html:
            if self._is_cloud():
                self.send_header("Content-Security-Policy", CLOUD_CSP)
                self.send_header("Cross-Origin-Opener-Policy", "same-origin-allow-popups")
            else:
                self.send_header("Content-Security-Policy", LOCAL_CSP)
                self.send_header("Cross-Origin-Opener-Policy", "same-origin")

    def _send_json(
        self,
        payload: dict,
        status: int = 200,
        *,
        cors_origin: Optional[str] = None,
    ) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self._send_security_headers(allow_cross_origin_resource=bool(cors_origin))
        if cors_origin:
            self.send_header("Access-Control-Allow-Origin", cors_origin)
            self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Vary", "Origin")
        self.end_headers()
        self.wfile.write(raw)

    def _read_body(self) -> dict:
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            return {}
        try:
            length = int(raw_len)
        except ValueError as exc:
            raise ValueError("Invalid Content-Length header.") from exc
        if length < 0:
            raise ValueError("Invalid Content-Length header.")
        if length == 0:
            return {}
        if length > MAX_REQUEST_BODY_BYTES:
            raise PayloadTooLargeError("Request body exceeds the 2 MiB limit.")
        raw_bytes = self.rfile.read(length)
        try:
            parsed = json.loads(raw_bytes.decode("utf-8"))
        except Exception as exc:
            raise ValueError("Request body must be valid UTF-8 JSON.") from exc
        if not isinstance(parsed, dict):
            raise ValueError("Request body must be a JSON object.")
        return parsed

    def _notify_local_change(self) -> None:
        engine = self._get_sync_engine()
        if engine is not None and not self._is_cloud():
            engine.schedule_sync()

    # ---- HTTP Verb Handlers ----

    def do_OPTIONS(self) -> None:
        path = urlparse(self.path).path
        if path == "/api/sync/auth-callback" and not self._is_cloud():
            if not self._is_valid_local_host():
                self._send_json({"error": "FORBIDDEN", "message": "Invalid Host header."}, status=403)
                return
            cors_origin = self._handoff_cors_origin()
            if not cors_origin:
                self._send_json({"error": "FORBIDDEN", "message": "Origin not authorized for handoff."}, status=403)
                return
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", cors_origin)
            self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Max-Age", "120")
            self.send_header("Vary", "Origin")
            self._send_security_headers(allow_cross_origin_resource=True)
            self.end_headers()
            return
        self._send_json({"error": "FORBIDDEN", "message": "CORS preflight not allowed."}, status=403)

    def do_HEAD(self) -> None:
        if not self._is_cloud() and not self._is_valid_local_host():
            self.send_response(403)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self._send_security_headers(is_html=True)
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)
        is_cloud = self._is_cloud()

        if not is_cloud and not self._is_valid_local_host():
            self._send_json({"error": "FORBIDDEN", "message": "Invalid Host header."}, status=403)
            return

        if path == "/api/health":
            self._send_json(
                {
                    "ok": True,
                    "app": "untitled-fiction-studio",
                    "mode": "cloud" if is_cloud else "local",
                }
            )
            return

        if path == "/api/config":
            if not is_cloud and not self._verify_local_request(require_token=True):
                return
            ws = None if is_cloud else self._get_manager().workspace_dir
            engine = self._get_sync_engine()
            cfg_dir = engine.config_dir if engine is not None else None
            fb_cfg = load_firebase_config(ws, config_dir=cfg_dir)
            self._send_json(
                {
                    "mode": "cloud" if is_cloud else "local",
                    "firebase_config": fb_cfg if is_cloud else None,
                    "sync_available": not is_cloud,
                    "sync_configured": bool(fb_cfg),
                    "cloud_url": load_default_cloud_url(ws, config_dir=cfg_dir),
                }
            )
            return

        if path == "/api/sync/status":
            if is_cloud:
                self._send_json({"mode": "cloud", "configured": True, "state": "cloud"})
                return
            if not self._verify_local_request(require_token=True):
                return
            engine = self._get_sync_engine()
            if engine is None:
                ws = self._get_manager().workspace_dir
                self._send_json(
                    {
                        "configured": bool(load_firebase_config(ws)),
                        "signed_in": False,
                        "email": "",
                        "state": "local",
                        "sync_rev": 0,
                        "cloud_url": load_default_cloud_url(ws),
                    }
                )
                return
            self._send_json(engine.get_status())
            return

        if path == "/api/bootstrap":
            if is_cloud:
                self._send_json({"workspace_dir": "cloud:firestore", "pieces": [], "piece_data": {}})
                return
            if not self._verify_local_request(require_token=True):
                return
            mgr = self._get_manager()
            pieces = mgr.list_pieces()
            full_pieces = {}
            for p in pieces:
                slug = p["slug"]
                full_pieces[slug] = mgr.get_piece_data(slug)
            self._send_json(
                {
                    "workspace_dir": str(mgr.workspace_dir),
                    "pieces": pieces,
                    "piece_data": full_pieces,
                }
            )
            return

        if path == "/api/piece":
            if is_cloud:
                self._send_json({"error": "CLOUD_MODE", "message": "Use cloud client in browser mode."}, status=400)
                return
            if not self._verify_local_request(require_token=True):
                return
            slug = sanitize_piece_slug(qs.get("slug", ["untitled"])[0])
            version = qs.get("version", [None])[0]
            self._send_json(self._get_manager().get_piece_data(slug, version))
            return

        if path == "/api/export":
            if is_cloud:
                self._send_json({"error": "CLOUD_MODE", "message": "Use POST /api/export in cloud mode."}, status=400)
                return
            if not self._verify_local_request(require_token=True):
                return
            slug = sanitize_piece_slug(qs.get("slug", ["untitled"])[0])
            version = qs.get("version", [None])[0]
            fmt = qs.get("format", ["md"])[0].lower()
            filename, content_type, raw_bytes = self._get_manager().export_piece(slug, version_id=version, fmt=fmt)
            safe_name = _safe_export_filename(filename)
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(raw_bytes)))
            self.send_header("Content-Disposition", f'attachment; filename="{safe_name}"')
            self.send_header("Cache-Control", "no-store")
            self._send_security_headers()
            self.end_headers()
            self.wfile.write(raw_bytes)
            return

        if path in ("/", "/index.html"):
            index_file = STATIC_DIR / "index.html"
            if index_file.exists():
                html_text = index_file.read_text(encoding="utf-8")
                if not is_cloud:
                    token = self._get_studio_token()
                    if token:
                        meta_tag = f'  <meta name="studio-token" content="{token}" />\n'
                        html_text = html_text.replace("<head>\n", f"<head>\n{meta_tag}", 1)
                content = html_text.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(content)))
                self.send_header("Cache-Control", "no-store")
                self._send_security_headers(is_html=True)
                self.end_headers()
                self.wfile.write(content)
                return

        if path == "/cloud_client.js":
            js_file = STATIC_DIR / "cloud_client.js"
            if js_file.is_file():
                content = js_file.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "application/javascript; charset=utf-8")
                self.send_header("Content-Length", str(len(content)))
                self.send_header("Cache-Control", "no-cache")
                self._send_security_headers()
                self.end_headers()
                self.wfile.write(content)
                return

        if path in ("/icon.png", "/favicon.ico"):
            icon_file = STATIC_DIR / "icon.png"
            if icon_file.exists():
                content = icon_file.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(content)))
                self.send_header("Cache-Control", "public, max-age=86400")
                self._send_security_headers()
                self.end_headers()
                self.wfile.write(content)
                return

        if path.startswith("/fonts/") and path.endswith(".woff2"):
            font_name = Path(path).name
            font_file = STATIC_DIR / "fonts" / font_name
            if font_file.is_file():
                content = font_file.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "font/woff2")
                self.send_header("Content-Length", str(len(content)))
                self.send_header("Cache-Control", "public, max-age=31536000, immutable")
                self._send_security_headers()
                self.end_headers()
                self.wfile.write(content)
                return

        self.send_error(404, "Not Found")

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        is_cloud = self._is_cloud()

        if not is_cloud and not self._is_valid_local_host():
            self._send_json({"error": "FORBIDDEN", "message": "Invalid Host header."}, status=403)
            return

        # Special case: OAuth browser handoff callback uses strict Origin == configured cloud_url + one-time CSRF state
        is_auth_callback = (path == "/api/sync/auth-callback") and (not is_cloud)
        handoff_cors_origin: Optional[str] = None
        if is_auth_callback:
            handoff_cors_origin = self._handoff_cors_origin()
            if not handoff_cors_origin:
                self._send_json(
                    {"error": "FORBIDDEN", "message": "Auth callback rejected (no active handoff or unauthorized origin)."},
                    status=403,
                )
                return
        elif not is_cloud:
            if not self._verify_local_request(require_token=True):
                return

        try:
            body = self._read_body()

            # Stateless export works identically in both Cloud Mode and Local Mode
            if path == "/api/export":
                slug = sanitize_piece_slug(body.get("slug", "untitled"))
                title = str(body.get("title") or slug.replace("-", " "))
                version_label = str(body.get("version_label") or body.get("version") or "v1")
                text = str(body.get("text") or "")
                fmt = str(body.get("format") or "md").lower()
                filename, content_type, raw_bytes = render_export_bytes(slug, title, version_label, text, fmt=fmt)
                safe_name = _safe_export_filename(filename)
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(raw_bytes)))
                self.send_header("Content-Disposition", f'attachment; filename="{safe_name}"')
                self.send_header("Cache-Control", "no-store")
                self._send_security_headers()
                self.end_headers()
                self.wfile.write(raw_bytes)
                return

            # Local-mode Cloud Sync endpoints (desktop app -> Firestore)
            if path.startswith("/api/sync/"):
                engine = self._get_sync_engine()
                if is_cloud or engine is None:
                    self._send_json(
                        {"error": "SYNC_UNAVAILABLE", "message": "Desktop cloud sync is not active on this server."},
                        status=400,
                    )
                    return

                if path == "/api/sync/configure":
                    if body.get("clear"):
                        self._send_json(engine.clear_firebase_config())
                        return
                    fb_cfg = body.get("firebase_config")
                    if isinstance(fb_cfg, str):
                        try:
                            fb_cfg = json.loads(fb_cfg)
                        except Exception as exc:
                            raise ValueError(f"Invalid Firebase JSON: {exc}") from exc
                    cloud_url = str(body.get("cloud_url") or "")
                    self._send_json(engine.configure_firebase(fb_cfg, cloud_url=cloud_url))
                    return

                if path == "/api/sync/begin-google-handoff":
                    # Always derive local_origin from this server's bound port and use only configured HTTPS cloud_url
                    local_origin = f"http://localhost:{self._bound_port()}"
                    res = engine.begin_google_handoff(local_origin=local_origin)
                    if body.get("open_browser", True):
                        try:
                            webbrowser.open(res["handoff_url"])
                        except Exception:
                            pass
                    self._send_json(res)
                    return

                if path == "/api/sync/auth-callback":
                    status = engine.complete_google_handoff(
                        state=str(body.get("state") or ""),
                        refresh_token=str(body.get("refreshToken") or body.get("refresh_token") or ""),
                        id_token=str(body.get("idToken") or body.get("id_token") or ""),
                        uid=str(body.get("uid") or ""),
                        email=str(body.get("email") or ""),
                    )
                    self._send_json({"ok": True, "status": status}, cors_origin=handoff_cors_origin)
                    return

                if path == "/api/sync/now":
                    self._send_json(engine.sync_now())
                    return

                if path == "/api/sync/signout":
                    self._send_json(engine.sign_out())
                    return

                self._send_json({"error": "Unknown sync endpoint"}, status=404)
                return

            if is_cloud:
                self._send_json(
                    {"error": "CLOUD_MODE", "message": "Draft mutations are persisted directly to Firestore in cloud mode."},
                    status=400,
                )
                return

            mgr = self._get_manager()

            if path in ("/api/piece", "/api/piece/create"):
                title = str(body.get("title", "untitled"))[:200]
                slug = body.get("slug")
                text = str(body.get("text", ""))[:500000]
                pdata = mgr.create_piece(title=title, slug=slug, text=text)
                self._notify_local_change()
                self._send_json({"piece": pdata, "pieces": mgr.list_pieces()})
                return

            if path in ("/api/piece/rename", "/api/rename-piece"):
                slug = sanitize_piece_slug(body.get("slug", "untitled"))
                new_title = str(body.get("title") or body.get("new_title") or "untitled")[:200]
                res = mgr.rename_piece(slug, new_title)
                self._notify_local_change()
                self._send_json(res)
                return

            if path in ("/api/piece/delete", "/api/delete-piece"):
                slug = sanitize_piece_slug(body.get("slug", "untitled"))
                res = mgr.delete_piece(slug)
                self._notify_local_change()
                self._send_json(res)
                return

            if path in ("/api/piece/restore", "/api/restore-piece"):
                slug = body.get("slug")
                res = mgr.restore_piece(sanitize_piece_slug(slug) if slug else None)
                self._notify_local_change()
                self._send_json(res)
                return

            if path == "/api/save":
                slug = sanitize_piece_slug(body.get("slug", "untitled"))
                text = str(body.get("text", ""))[:500000]
                snapshot = bool(body.get("snapshot", False))
                version = body.get("version") or body.get("version_id")
                data = mgr.save_draft_or_snapshot(
                    slug,
                    text,
                    create_snapshot=snapshot,
                    version_id=version,
                )
                self._notify_local_change()
                self._send_json(data)
                return

            if path == "/api/delete-version":
                slug = sanitize_piece_slug(body.get("slug", "untitled"))
                version = body.get("version") or body.get("version_id") or "v001"
                res = mgr.delete_version(slug, version)
                self._notify_local_change()
                self._send_json(res)
                return

            if path == "/api/restore-version":
                slug = sanitize_piece_slug(body.get("slug", "untitled"))
                version = body.get("version") or body.get("version_id")
                text = body.get("text")
                res = mgr.restore_version(slug, version_id=version, text=text)
                self._notify_local_change()
                self._send_json(res)
                return

            if path == "/api/seed":
                slug = sanitize_piece_slug(body.get("slug", "untitled"))
                text = str(body.get("text", ""))[:5000]
                tag = str(body.get("tag", "seed"))[:32]
                origin = body.get("origin")
                version = body.get("version") or body.get("version_id")
                seeds = mgr.add_seed(slug, text, tag=tag, origin=origin, version_id=version)
                self._notify_local_change()
                self._send_json({"seeds": seeds})
                return

            if path == "/api/seed-delete":
                slug = sanitize_piece_slug(body.get("slug", "untitled"))
                seed_id = str(body.get("seed_id") or body.get("id") or body.get("text") or "")[:5000]
                seeds = mgr.delete_seed(slug, seed_id)
                self._notify_local_change()
                self._send_json({"seeds": seeds})
                return

            if path == "/api/notes":
                slug = sanitize_piece_slug(body.get("slug", "untitled"))
                version = body.get("version") or body.get("version_id")
                res = mgr.save_notes(slug, version, str(body.get("text", ""))[:100000])
                self._notify_local_change()
                self._send_json(res)
                return

            if path == "/api/lens":
                slug = sanitize_piece_slug(body.get("slug", "untitled"))
                version = body.get("version") or body.get("version_id")
                lens_id = str(body.get("lens") or "skeleton").strip()
                text = body.get("text")
                self._send_json(
                    mgr.run_tracing_lens(
                        slug,
                        lens_id,
                        version_id=version,
                        text=text,
                    )
                )
                return

        except PayloadTooLargeError as exc:
            self._send_json({"error": "PAYLOAD_TOO_LARGE", "message": str(exc)}, status=413, cors_origin=handoff_cors_origin)
            return
        except ValueError as exc:
            self._send_json({"error": "BAD_REQUEST", "message": str(exc)}, status=400, cors_origin=handoff_cors_origin)
            return
        except Exception:
            self._send_json(
                {"error": "INTERNAL_ERROR", "message": "An unexpected server error occurred."},
                status=500,
                cors_origin=handoff_cors_origin,
            )
            return

        self._send_json({"error": "Unknown endpoint"}, status=404)


def create_http_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    workspace_dir: str | Path | None = None,
    cloud_mode: Optional[bool] = None,
    enable_sync: bool = True,
    config_dir: Optional[Path] = None,
) -> ThreadingHTTPServer:
    is_cloud = _is_cloud_env() if cloud_mode is None else bool(cloud_mode)
    StudioRequestHandler.cloud_mode = is_cloud

    if StudioRequestHandler.sync_engine is not None:
        try:
            StudioRequestHandler.sync_engine.stop()
        except Exception:
            pass
        StudioRequestHandler.sync_engine = None

    server = ThreadingHTTPServer((host, port), StudioRequestHandler)
    server.cloud_mode = is_cloud  # type: ignore[attr-defined]
    server.studio_token = secrets.token_urlsafe(32) if not is_cloud else ""  # type: ignore[attr-defined]
    server.studio_manager = None  # type: ignore[attr-defined]
    server.sync_engine = None  # type: ignore[attr-defined]

    if not is_cloud:
        mgr = StudioSessionManager(workspace_dir)
        StudioRequestHandler.manager = mgr
        server.studio_manager = mgr  # type: ignore[attr-defined]
        if enable_sync:
            engine = CloudSyncEngine(
                mgr,
                auto_start_background=True,
                config_dir=config_dir,
            )
            StudioRequestHandler.sync_engine = engine
            server.sync_engine = engine  # type: ignore[attr-defined]

    return server


def run_server(
    port: int = 8765,
    host: str = "127.0.0.1",
    workspace_dir: str | Path | None = None,
    cloud_mode: Optional[bool] = None,
) -> None:
    server = create_http_server(
        host=host,
        port=port,
        workspace_dir=workspace_dir,
        cloud_mode=cloud_mode,
    )
    is_cloud = bool(getattr(server, "cloud_mode", False))
    mgr = getattr(server, "studio_manager", None)
    mode_label = "cloud" if is_cloud else f"workspace: {mgr.workspace_dir if mgr else 'local'}"
    print(f"Untitled Fiction Studio running on http://{host}:{port} ({mode_label})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        engine = getattr(server, "sync_engine", None)
        if engine is not None:
            engine.stop()
        server.server_close()


def main(argv: Optional[list[str]] = None) -> int:
    import argparse

    default_cloud = _is_cloud_env()
    default_port = int(os.environ.get("PORT", "8080" if default_cloud else "8765"))
    default_host = "0.0.0.0" if default_cloud else "127.0.0.1"

    parser = argparse.ArgumentParser(description="Untitled Fiction Studio — HTTP Server")
    parser.add_argument("--port", type=int, default=default_port, help="Port to listen on")
    parser.add_argument("--host", type=str, default=default_host, help="Host address to bind")
    parser.add_argument("--workspace", type=str, default=None, help="Path to StoryStudio workspace directory")
    parser.add_argument("--cloud", action="store_true", default=default_cloud, help="Run in stateless Cloud Run browser mode")
    args = parser.parse_args(argv)
    run_server(port=args.port, host=args.host, workspace_dir=args.workspace, cloud_mode=args.cloud)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
