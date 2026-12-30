"""Local offline & Cloud Run HTTP/REST API server for Untitled Fiction Studio."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from typing import Optional, Tuple
from urllib.parse import parse_qs, urlparse
import webbrowser

from .cloud_sync import CloudSyncEngine, load_default_cloud_url, load_firebase_config
from .session import StudioSessionManager
from .workspace import format_version_label, resolve_workspace_dir, sanitize_piece_slug

STATIC_DIR = Path(__file__).parent / "static"


def _is_cloud_env() -> bool:
    return os.environ.get("STUDIO_CLOUD_MODE") == "1" or bool(os.environ.get("K_SERVICE"))


def render_export_bytes(
    slug: str,
    title: str,
    version_label: str,
    text: str,
    fmt: str = "md",
) -> Tuple[str, str, bytes]:
    """Statelessly renders clean Markdown (.md) or Standard Manuscript Format (.rtf) bytes."""
    clean_slug = sanitize_piece_slug(slug)
    clean_title = (title or clean_slug.replace("-", " ")).strip().title()
    v_lbl = format_version_label(version_label or "v1")
    body = (text or "").strip()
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
            rf"{{\pard\qr\f0\fs24 {_rtf_esc(clean_title)} / {v_lbl} / {words} words\par}}",
            r"{\pard\qc\sb720\sa480\f0\fs28\b " + _rtf_esc(clean_title.upper()) + r"\b0\par}",
        ]
        for p in paras:
            if p in ("* * *", "***", "---"):
                rtf_lines.append(r"{\pard\qc\sl480\slmult1\f0\fs24 #\par}")
            else:
                rtf_lines.append(r"{\pard\fi720\sl480\slmult1\f0\fs24 " + _rtf_esc(p) + r"\par}")
        rtf_lines.append("}")
        raw_bytes = "\n".join(rtf_lines).encode("utf-8")
        return (f"{clean_slug}-{v_lbl}-manuscript.rtf", "application/rtf", raw_bytes)

    md_content = f"# {clean_title}\n\n{body}\n"
    return (f"{clean_slug}-{v_lbl}.md", "text/markdown; charset=utf-8", md_content.encode("utf-8"))


class StudioRequestHandler(BaseHTTPRequestHandler):
    manager: StudioSessionManager = StudioSessionManager(resolve_workspace_dir())
    cloud_mode: bool = False
    sync_engine: Optional[CloudSyncEngine] = None

    def log_message(self, format: str, *args) -> None:
        return

    def _send_json(self, payload: dict, status: int = 200) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()
        self.wfile.write(raw)

    def _read_body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8")
        try:
            return json.loads(raw)
        except Exception:
            return {}

    def _notify_local_change(self) -> None:
        engine = self.sync_engine
        if engine is not None and not self.cloud_mode:
            engine.schedule_sync()

    def do_OPTIONS(self) -> None:
        self._send_json({"ok": True})

    def do_HEAD(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path == "/api/health":
            self._send_json(
                {
                    "ok": True,
                    "mode": "cloud" if self.cloud_mode else "local",
                    "workspace_dir": "cloud:firestore" if self.cloud_mode else str(self.manager.workspace_dir),
                }
            )
            return

        if path == "/api/config":
            ws = None if self.cloud_mode else self.manager.workspace_dir
            fb_cfg = load_firebase_config(ws)
            self._send_json(
                {
                    "mode": "cloud" if self.cloud_mode else "local",
                    "firebase_config": fb_cfg if self.cloud_mode else None,
                    "sync_available": not self.cloud_mode,
                    "sync_configured": bool(fb_cfg),
                    "cloud_url": load_default_cloud_url(ws),
                }
            )
            return

        if path == "/api/sync/status":
            if self.cloud_mode:
                self._send_json({"mode": "cloud", "configured": True, "state": "cloud"})
                return
            if self.sync_engine is None:
                ws = self.manager.workspace_dir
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
            self._send_json(self.sync_engine.get_status())
            return

        if path == "/api/bootstrap":
            if self.cloud_mode:
                self._send_json({"workspace_dir": "cloud:firestore", "pieces": [], "piece_data": {}})
                return
            pieces = self.manager.list_pieces()
            full_pieces = {}
            for p in pieces:
                slug = p["slug"]
                full_pieces[slug] = self.manager.get_piece_data(slug)
            self._send_json(
                {
                    "workspace_dir": str(self.manager.workspace_dir),
                    "pieces": pieces,
                    "piece_data": full_pieces,
                }
            )
            return

        if path == "/api/piece":
            if self.cloud_mode:
                self._send_json({"error": "CLOUD_MODE", "message": "Use cloud client in browser mode."}, status=400)
                return
            slug = sanitize_piece_slug(qs.get("slug", ["untitled"])[0])
            version = qs.get("version", [None])[0]
            self._send_json(self.manager.get_piece_data(slug, version))
            return

        if path == "/api/export":
            if self.cloud_mode:
                self._send_json({"error": "CLOUD_MODE", "message": "Use POST /api/export in cloud mode."}, status=400)
                return
            slug = sanitize_piece_slug(qs.get("slug", ["untitled"])[0])
            version = qs.get("version", [None])[0]
            fmt = qs.get("format", ["md"])[0].lower()
            filename, content_type, raw_bytes = self.manager.export_piece(slug, version_id=version, fmt=fmt)
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(raw_bytes)))
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw_bytes)
            return

        if path in ("/", "/index.html"):
            index_file = STATIC_DIR / "index.html"
            if index_file.exists():
                content = index_file.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(content)))
                self.send_header("Cache-Control", "no-cache")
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
                self.end_headers()
                self.wfile.write(content)
                return

        self.send_error(404, "Not Found")

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        body = self._read_body()

        try:
            # Stateless export works identically in both Cloud Mode and Local Mode
            if path == "/api/export":
                slug = sanitize_piece_slug(body.get("slug", "untitled"))
                title = str(body.get("title") or slug.replace("-", " "))
                version_label = str(body.get("version_label") or body.get("version") or "v1")
                text = str(body.get("text") or "")
                fmt = str(body.get("format") or "md").lower()
                filename, content_type, raw_bytes = render_export_bytes(slug, title, version_label, text, fmt=fmt)
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(raw_bytes)))
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(raw_bytes)
                return

            # Local-mode Cloud Sync endpoints (desktop app -> Firestore)
            if path.startswith("/api/sync/"):
                if self.cloud_mode or self.sync_engine is None:
                    self._send_json(
                        {"error": "SYNC_UNAVAILABLE", "message": "Desktop cloud sync is not active on this server."},
                        status=400,
                    )
                    return

                if path == "/api/sync/configure":
                    if body.get("clear"):
                        self._send_json(self.sync_engine.clear_firebase_config())
                        return
                    fb_cfg = body.get("firebase_config")
                    if isinstance(fb_cfg, str):
                        try:
                            fb_cfg = json.loads(fb_cfg)
                        except Exception as exc:
                            raise ValueError(f"Invalid Firebase JSON: {exc}") from exc
                    cloud_url = str(body.get("cloud_url") or "")
                    self._send_json(self.sync_engine.configure_firebase(fb_cfg, cloud_url=cloud_url))
                    return

                if path == "/api/sync/signin":
                    email = str(body.get("email") or "")
                    password = str(body.get("password") or "")
                    create_account = bool(body.get("create_account", False))
                    status = self.sync_engine.sign_in_email_password(email, password, create_account=create_account)
                    self._send_json(status)
                    return

                if path == "/api/sync/begin-google-handoff":
                    host_hdr = self.headers.get("Host") or "localhost:8765"
                    local_origin = str(body.get("local_origin") or f"http://{host_hdr}")
                    cloud_url = body.get("cloud_url")
                    res = self.sync_engine.begin_google_handoff(local_origin=local_origin, cloud_url=cloud_url)
                    if body.get("open_browser", True):
                        try:
                            webbrowser.open(res["handoff_url"])
                        except Exception:
                            pass
                    self._send_json(res)
                    return

                if path == "/api/sync/auth-callback":
                    status = self.sync_engine.complete_google_handoff(
                        state=str(body.get("state") or ""),
                        refresh_token=str(body.get("refreshToken") or body.get("refresh_token") or ""),
                        id_token=str(body.get("idToken") or body.get("id_token") or ""),
                        uid=str(body.get("uid") or ""),
                        email=str(body.get("email") or ""),
                    )
                    self._send_json({"ok": True, "status": status})
                    return

                if path == "/api/sync/now":
                    self._send_json(self.sync_engine.sync_now())
                    return

                if path == "/api/sync/signout":
                    self._send_json(self.sync_engine.sign_out())
                    return

                self._send_json({"error": "Unknown sync endpoint"}, status=404)
                return

            if self.cloud_mode:
                self._send_json(
                    {"error": "CLOUD_MODE", "message": "Draft mutations are persisted directly to Firestore in cloud mode."},
                    status=400,
                )
                return

            if path in ("/api/piece", "/api/piece/create"):
                title = body.get("title", "untitled")
                slug = body.get("slug")
                text = body.get("text", "")
                pdata = self.manager.create_piece(title=title, slug=slug, text=text)
                self._notify_local_change()
                self._send_json({"piece": pdata, "pieces": self.manager.list_pieces()})
                return

            if path in ("/api/piece/rename", "/api/rename-piece"):
                slug = sanitize_piece_slug(body.get("slug", "untitled"))
                new_title = body.get("title") or body.get("new_title") or "untitled"
                res = self.manager.rename_piece(slug, new_title)
                self._notify_local_change()
                self._send_json(res)
                return

            if path in ("/api/piece/delete", "/api/delete-piece"):
                slug = sanitize_piece_slug(body.get("slug", "untitled"))
                res = self.manager.delete_piece(slug)
                self._notify_local_change()
                self._send_json(res)
                return

            if path in ("/api/piece/restore", "/api/restore-piece"):
                slug = body.get("slug")
                res = self.manager.restore_piece(sanitize_piece_slug(slug) if slug else None)
                self._notify_local_change()
                self._send_json(res)
                return

            if path == "/api/save":
                slug = sanitize_piece_slug(body.get("slug", "untitled"))
                text = body.get("text", "")
                snapshot = bool(body.get("snapshot", False))
                version = body.get("version") or body.get("version_id")
                data = self.manager.save_draft_or_snapshot(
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
                res = self.manager.delete_version(slug, version)
                self._notify_local_change()
                self._send_json(res)
                return

            if path == "/api/restore-version":
                slug = sanitize_piece_slug(body.get("slug", "untitled"))
                version = body.get("version") or body.get("version_id")
                text = body.get("text")
                res = self.manager.restore_version(slug, version_id=version, text=text)
                self._notify_local_change()
                self._send_json(res)
                return

            if path == "/api/seed":
                slug = sanitize_piece_slug(body.get("slug", "untitled"))
                text = body.get("text", "")
                tag = body.get("tag", "seed")
                origin = body.get("origin")
                version = body.get("version") or body.get("version_id")
                seeds = self.manager.add_seed(slug, text, tag=tag, origin=origin, version_id=version)
                self._notify_local_change()
                self._send_json({"seeds": seeds})
                return

            if path == "/api/seed-delete":
                slug = sanitize_piece_slug(body.get("slug", "untitled"))
                seed_id = body.get("seed_id") or body.get("id") or body.get("text") or ""
                seeds = self.manager.delete_seed(slug, seed_id)
                self._notify_local_change()
                self._send_json({"seeds": seeds})
                return

            if path == "/api/notes":
                slug = sanitize_piece_slug(body.get("slug", "untitled"))
                version = body.get("version") or body.get("version_id")
                res = self.manager.save_notes(slug, version, body.get("text", ""))
                self._notify_local_change()
                self._send_json(res)
                return

            if path == "/api/lens":
                slug = sanitize_piece_slug(body.get("slug", "untitled"))
                version = body.get("version") or body.get("version_id")
                lens_id = str(body.get("lens") or "skeleton").strip()
                text = body.get("text")
                self._send_json(
                    self.manager.run_tracing_lens(
                        slug,
                        lens_id,
                        version_id=version,
                        text=text,
                    )
                )
                return

        except ValueError as exc:
            self._send_json({"error": "BAD_REQUEST", "message": str(exc)}, status=400)
            return
        except Exception as exc:
            self._send_json({"error": "INTERNAL_ERROR", "message": str(exc)}, status=500)
            return

        self._send_json({"error": "Unknown endpoint"}, status=404)


def create_http_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    workspace_dir: str | Path | None = None,
    cloud_mode: Optional[bool] = None,
    enable_sync: bool = True,
) -> ThreadingHTTPServer:
    is_cloud = _is_cloud_env() if cloud_mode is None else bool(cloud_mode)
    StudioRequestHandler.cloud_mode = is_cloud

    if StudioRequestHandler.sync_engine is not None:
        try:
            StudioRequestHandler.sync_engine.stop()
        except Exception:
            pass
        StudioRequestHandler.sync_engine = None

    if not is_cloud:
        if workspace_dir is not None:
            StudioRequestHandler.manager = StudioSessionManager(workspace_dir)
        if enable_sync:
            StudioRequestHandler.sync_engine = CloudSyncEngine(
                StudioRequestHandler.manager,
                auto_start_background=True,
            )

    return ThreadingHTTPServer((host, port), StudioRequestHandler)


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
    mode_label = "cloud" if StudioRequestHandler.cloud_mode else f"workspace: {StudioRequestHandler.manager.workspace_dir}"
    print(f"Untitled Fiction Studio running on http://{host}:{port} ({mode_label})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if StudioRequestHandler.sync_engine is not None:
            StudioRequestHandler.sync_engine.stop()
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

