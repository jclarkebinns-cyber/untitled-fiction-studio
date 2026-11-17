"""HTTP & REST API server for Untitled Fiction Studio."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, urlparse

from .llm_providers import BYOKRequiredError, LLMProviderError
from .session import StudioSessionManager
from .workspace import resolve_workspace_dir, sanitize_piece_slug

STATIC_DIR = Path(__file__).parent / "static"


class StudioRequestHandler(BaseHTTPRequestHandler):
    manager: StudioSessionManager = StudioSessionManager(resolve_workspace_dir())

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
                    "workspace_dir": str(self.manager.workspace_dir),
                    "llm": self.manager.get_llm_status(),
                }
            )
            return

        if path == "/api/bootstrap":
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
                    "llm": self.manager.get_llm_status(),
                }
            )
            return

        if path == "/api/piece":
            slug = sanitize_piece_slug(qs.get("slug", ["untitled"])[0])
            version = qs.get("version", [None])[0]
            self._send_json(self.manager.get_piece_data(slug, version))
            return

        if path == "/api/lenses":
            slug = sanitize_piece_slug(qs.get("slug", ["untitled"])[0])
            version = qs.get("version", [None])[0]
            self._send_json({"lenses": self.manager.get_persisted_lenses(slug, version)})
            return

        if path == "/api/export":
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

        if path == "/api/llm-config":
            self._send_json(self.manager.get_llm_status())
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

        self.send_error(404, "Not Found")

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        body = self._read_body()

        try:
            if path in ("/api/piece", "/api/piece/create"):
                title = body.get("title", "untitled")
                slug = body.get("slug")
                text = body.get("text", "")
                pdata = self.manager.create_piece(title=title, slug=slug, text=text)
                self._send_json({"piece": pdata, "pieces": self.manager.list_pieces()})
                return

            if path in ("/api/piece/rename", "/api/rename-piece"):
                slug = sanitize_piece_slug(body.get("slug", "untitled"))
                new_title = body.get("title") or body.get("new_title") or "untitled"
                self._send_json(self.manager.rename_piece(slug, new_title))
                return

            if path in ("/api/piece/delete", "/api/delete-piece"):
                slug = sanitize_piece_slug(body.get("slug", "untitled"))
                self._send_json(self.manager.delete_piece(slug))
                return

            if path in ("/api/piece/restore", "/api/restore-piece"):
                slug = body.get("slug")
                self._send_json(self.manager.restore_piece(sanitize_piece_slug(slug) if slug else None))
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
                self._send_json(data)
                return

            if path == "/api/delete-version":
                slug = sanitize_piece_slug(body.get("slug", "untitled"))
                version = body.get("version") or body.get("version_id") or "v001"
                self._send_json(self.manager.delete_version(slug, version))
                return

            if path == "/api/restore-version":
                slug = sanitize_piece_slug(body.get("slug", "untitled"))
                version = body.get("version") or body.get("version_id")
                text = body.get("text")
                self._send_json(self.manager.restore_version(slug, version_id=version, text=text))
                return

            if path == "/api/seed":
                slug = sanitize_piece_slug(body.get("slug", "untitled"))
                text = body.get("text", "")
                tag = body.get("tag", "seed")
                origin = body.get("origin")
                version = body.get("version") or body.get("version_id")
                seeds = self.manager.add_seed(slug, text, tag=tag, origin=origin, version_id=version)
                self._send_json({"seeds": seeds})
                return

            if path == "/api/seed-delete":
                slug = sanitize_piece_slug(body.get("slug", "untitled"))
                seed_id = body.get("seed_id") or body.get("id") or body.get("text") or ""
                seeds = self.manager.delete_seed(slug, seed_id)
                self._send_json({"seeds": seeds})
                return

            if path == "/api/notes":
                slug = sanitize_piece_slug(body.get("slug", "untitled"))
                version = body.get("version") or body.get("version_id")
                self._send_json(self.manager.save_notes(slug, version, body.get("text", "")))
                return

            if path == "/api/lens":
                slug = sanitize_piece_slug(body.get("slug", "untitled"))
                version = body.get("version") or body.get("version_id")
                lens_id = str(body.get("lens") or "").strip()
                text = body.get("text")
                force_fresh = bool(body.get("force_fresh", False))
                self._send_json(
                    self.manager.run_tracing_lens(
                        slug,
                        lens_id,
                        version_id=version,
                        text=text,
                        force_fresh=force_fresh,
                    )
                )
                return

            if path == "/api/lenses/bundle":
                slug = sanitize_piece_slug(body.get("slug", "untitled"))
                version = body.get("version") or body.get("version_id")
                text = body.get("text")
                force_fresh = bool(body.get("force_fresh", False))
                self._send_json(
                    self.manager.run_tracing_bundle(
                        slug,
                        version_id=version,
                        text=text,
                        force_fresh=force_fresh,
                    )
                )
                return

            if path == "/api/changes":
                slug = sanitize_piece_slug(body.get("slug", "untitled"))
                version = body.get("version") or body.get("version_id")
                text = body.get("text")
                force_fresh = bool(body.get("force_fresh", False))
                self._send_json(
                    self.manager.get_or_run_change_note(
                        slug,
                        version_id=version,
                        text=text,
                        force_fresh=force_fresh,
                    )
                )
                return

            if path == "/api/llm-config":
                status = self.manager.update_llm_settings(
                    provider=body.get("provider"),
                    model=body.get("model"),
                    api_key=body.get("api_key"),
                    local_url=body.get("local_url"),
                    validate=bool(body.get("validate", False)),
                )
                self._send_json(status)
                return

            if path == "/api/llm-models":
                res = self.manager.list_provider_models(
                    provider=body.get("provider"),
                    api_key=body.get("api_key"),
                    local_url=body.get("local_url"),
                )
                self._send_json(res)
                return

        except BYOKRequiredError as exc:
            self._send_json(
                {
                    "error": "BYOK_REQUIRED",
                    "message": str(exc),
                    "llm": self.manager.get_llm_status(),
                },
                status=400,
            )
            return
        except LLMProviderError as exc:
            self._send_json(
                {
                    "error": "LLM_PROVIDER_ERROR",
                    "message": str(exc),
                    "llm": self.manager.get_llm_status(),
                },
                status=502,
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
) -> ThreadingHTTPServer:
    if workspace_dir is not None:
        StudioRequestHandler.manager = StudioSessionManager(workspace_dir)
    return ThreadingHTTPServer((host, port), StudioRequestHandler)


def run_server(
    port: int = 8765,
    host: str = "127.0.0.1",
    workspace_dir: str | Path | None = None,
) -> None:
    server = create_http_server(host=host, port=port, workspace_dir=workspace_dir)
    print(f"Untitled Fiction Studio running on http://{host}:{port} (workspace: {StudioRequestHandler.manager.workspace_dir})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def main(argv: Optional[list[str]] = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Untitled Fiction Studio — Local HTTP Server")
    parser.add_argument("--port", type=int, default=8765, help="Port to listen on (default: 8765)")
    parser.add_argument("--host", type=str, default="127.0.0.1", help="Host address to bind (default: 127.0.0.1)")
    parser.add_argument("--workspace", type=str, default=None, help="Path to StoryStudio workspace directory")
    args = parser.parse_args(argv)
    run_server(port=args.port, host=args.host, workspace_dir=args.workspace)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
