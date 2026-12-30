"""Security regression tests for Untitled Fiction Studio.

Covers localhost isolation (per-launch session token, DNS rebinding Host guard,
strict CORS removal, Sec-Fetch-Site blocking), CSP & security headers, path traversal
defenses, OAuth handoff origin & token verification, cloud URL scheme validation,
credential migration out of ~/Documents, export header/RTF injection, and payload limits.
"""

from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import threading
import unittest

from studio_harness.cloud_sync import (
    CloudSyncEngine,
    merge_piece_states,
    validate_cloud_url,
    validate_local_origin,
)
from studio_harness.server import MAX_REQUEST_BODY_BYTES, create_http_server, render_export_bytes
from studio_harness.session import StudioSessionManager
from studio_harness.workspace import (
    bootstrap_workspace_if_needed,
    format_version_label,
    normalize_version_id,
    resolve_within,
)
from tests.test_cloud_sync import FakeFirestoreTransport


class TestSecurityHardening(unittest.TestCase):
    def setUp(self) -> None:
        self.repo_root = Path(__file__).resolve().parent.parent
        self.seed = self.repo_root / "story-studio"

    def _workspace(self) -> Path:
        tmp = Path(tempfile.mkdtemp(prefix="studio_sec_ws_"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        bootstrap_workspace_if_needed(tmp, self.seed)
        return tmp

    def _config_dir(self) -> Path:
        tmp = Path(tempfile.mkdtemp(prefix="studio_sec_cfg_"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        return tmp

    def _start_local_server(self):
        ws = self._workspace()
        cfg = self._config_dir()
        srv = create_http_server(host="127.0.0.1", port=0, workspace_dir=ws, config_dir=cfg, enable_sync=True)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        if srv.sync_engine is not None:
            self.addCleanup(srv.sync_engine.stop)
        return srv, port, ws, cfg

    def _raw_http(self, port: int, method: str, path: str, *, headers: dict | None = None, body: bytes | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            data = resp.read()
            return resp.status, dict(resp.getheaders()), data
        finally:
            conn.close()

    def test_1_local_server_blocks_missing_token_cross_origin_and_dns_rebinding(self) -> None:
        srv, port, _ws, _cfg = self._start_local_server()
        token = srv.studio_token
        self.assertGreaterEqual(len(token), 32)

        # 1. Index HTML injects studio-token meta tag and strict security headers (no wildcard CORS)
        status, hdrs, raw_html = self._raw_http(port, "GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(f'<meta name="studio-token" content="{token}" />', raw_html.decode("utf-8"))
        self.assertNotIn("Access-Control-Allow-Origin", hdrs)
        self.assertEqual(hdrs.get("X-Frame-Options"), "DENY")
        self.assertEqual(hdrs.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(hdrs.get("Referrer-Policy"), "no-referrer")
        self.assertIn("connect-src 'self'", hdrs.get("Content-Security-Policy", ""))
        self.assertNotIn("Python", hdrs.get("Server", ""))

        # 2. Missing X-Studio-Token -> 403 Forbidden (cannot read drafts!)
        status, hdrs, _ = self._raw_http(port, "GET", "/api/bootstrap")
        self.assertEqual(status, 403)
        self.assertNotIn("Access-Control-Allow-Origin", hdrs)

        # 3. Cross-origin fetch from malicious website -> 403 even with token
        status, hdrs, _ = self._raw_http(
            port,
            "GET",
            "/api/bootstrap",
            headers={"X-Studio-Token": token, "Origin": "https://evil.example"},
        )
        self.assertEqual(status, 403)
        self.assertNotIn("Access-Control-Allow-Origin", hdrs)

        # 4. Sec-Fetch-Site: cross-site -> 403
        status, _, _ = self._raw_http(
            port,
            "GET",
            "/api/bootstrap",
            headers={"X-Studio-Token": token, "Sec-Fetch-Site": "cross-site"},
        )
        self.assertEqual(status, 403)

        # 5. DNS rebinding (Host: evil.example:8765) -> 403 on ALL endpoints including /api/health
        status, _, _ = self._raw_http(
            port,
            "GET",
            "/api/health",
            headers={"Host": f"evil.example:{port}"},
        )
        self.assertEqual(status, 403)

        # 6. /api/health does not disclose local filesystem workspace_dir
        status, _, raw_health = self._raw_http(port, "GET", "/api/health")
        self.assertEqual(status, 200)
        health = json.loads(raw_health.decode("utf-8"))
        self.assertNotIn("workspace_dir", health)
        self.assertEqual(health["app"], "untitled-fiction-studio")

        # 7. Removed password signin route returns 404 even with valid token
        status, _, _ = self._raw_http(
            port,
            "POST",
            "/api/sync/signin",
            headers={"X-Studio-Token": token, "Content-Type": "application/json"},
            body=b'{"email":"a@b.com","password":"pw"}',
        )
        self.assertEqual(status, 404)

    def test_2_path_traversal_blocked_in_version_normalization_restore_and_remote_sync(self) -> None:
        ws = self._workspace()
        cfg = self._config_dir()
        mgr = StudioSessionManager(ws)

        # Strict version normalization rejects traversal & invalid strings
        self.assertIsNone(normalize_version_id("../../etc/passwd"))
        self.assertIsNone(normalize_version_id("../evil"))
        self.assertIsNone(normalize_version_id("v0"))
        self.assertIsNone(normalize_version_id("v1;rm"))
        self.assertEqual(normalize_version_id("v2"), "v002")
        self.assertEqual(format_version_label('v1"\r\nX-Injected: 1'), "v1")

        # resolve_within blocks parent escape
        with self.assertRaises(ValueError):
            resolve_within(ws / "pieces", ws / "pieces" / ".." / "escape.md")

        # restore_version rejects path traversal attempts
        escape_marker = ws / "escaped.md"
        with self.assertRaises(ValueError):
            mgr.restore_version("untitled", version_id="../../../escaped", text="pwned")
        self.assertFalse(escape_marker.exists())

        # Remote Firestore doc with malicious traversal keys in versionTexts/versionNotes
        malicious_remote = {
            "ownerId": "user-test-123",
            "slug": "harbor",
            "title": "harbor",
            "versions": ["v001", "../../../escaped"],
            "latestVersion": "v001",
            "versionTexts": {
                "v001": "Safe manuscript text.",
                "../../../escaped": "SHOULD NEVER BE WRITTEN",
            },
            "versionNotes": {
                "../../../escaped_note": "SHOULD NEVER BE WRITTEN",
            },
            "seeds": [],
            "deletedSeedIds": [],
            "deleted": False,
            "createdAt": 1700000000000,
            "updatedAt": 1700000001000,
            "updatedBy": "web",
        }
        merged, needs_local, _, _ = merge_piece_states("harbor", "user-test-123", local=None, remote=malicious_remote, base=None)
        self.assertTrue(needs_local)
        self.assertIsNotNone(merged)
        assert merged is not None
        self.assertEqual(merged["versions"], ["v001"])
        self.assertNotIn("../../../escaped", merged["versionTexts"])

        engine = CloudSyncEngine(
            mgr,
            firebase_config={"apiKey": "k", "projectId": "p", "firestoreDatabaseId": "db"},
            transport=FakeFirestoreTransport(),
            cloud_url="https://studio.example.run.app",
            auto_start_background=False,
            config_dir=cfg,
        )
        # Even calling _apply_merged_to_local directly with raw malicious keys must not write outside pieces/
        engine._apply_merged_to_local("harbor", malicious_remote)
        self.assertFalse((ws / "escaped.md").exists())
        self.assertFalse((ws / "escaped_note.md").exists())
        self.assertFalse((ws / "pieces" / "escaped.md").exists())

    def test_3_cloud_url_validation_and_handoff_cors_and_token_verification(self) -> None:
        # Reject dangerous schemes, userinfo, query strings, and non-HTTPS hosts
        for bad_url in (
            "file:///Applications/Calculator.app",
            "javascript:alert(1)",
            "smb://evil.example/share",
            "http://evil.example",
            "https://user:pass@studio.example.run.app",
            "https://studio.example.run.app?evil=1",
            "https://studio.example.run.app\r\nX-Hdr: 1",
        ):
            with self.assertRaises(ValueError, msg=f"Should reject {bad_url}"):
                validate_cloud_url(bad_url)

        self.assertEqual(validate_cloud_url("https://my-studio.cloud.run/"), "https://my-studio.cloud.run")
        self.assertEqual(validate_local_origin("http://localhost:8765"), "http://localhost:8765")
        with self.assertRaises(ValueError):
            validate_local_origin("https://evil.example:8765")

        # Verify handoff CORS on /api/sync/auth-callback is closed unless handoff is pending AND Origin matches exact cloud_url
        srv, port, ws, cfg = self._start_local_server()
        token = srv.studio_token
        engine = srv.sync_engine
        assert engine is not None
        transport = FakeFirestoreTransport()
        engine.configure_firebase(
            {"apiKey": "k", "projectId": "p", "firestoreDatabaseId": "db"},
            cloud_url="https://trusted-studio.cloud.run",
        )
        engine.transport = transport

        # No pending handoff -> auth-callback rejected even from trusted origin
        status, hdrs, _ = self._raw_http(
            port,
            "POST",
            "/api/sync/auth-callback",
            headers={"Origin": "https://trusted-studio.cloud.run", "Content-Type": "application/json"},
            body=b'{"state":"x","idToken":"id","refreshToken":"rt"}',
        )
        self.assertEqual(status, 403)
        self.assertNotIn("Access-Control-Allow-Origin", hdrs)

        # Start legitimate handoff (server ignores any injected cloud_url/local_origin in body)
        status, _, raw_start = self._raw_http(
            port,
            "POST",
            "/api/sync/begin-google-handoff",
            headers={"X-Studio-Token": token, "Content-Type": "application/json"},
            body=json.dumps({
                "open_browser": False,
                "cloud_url": "file:///Applications/Calculator.app",
                "local_origin": "https://evil.example",
            }).encode("utf-8"),
        )
        self.assertEqual(status, 200)
        started = json.loads(raw_start.decode("utf-8"))
        self.assertTrue(started["handoff_url"].startswith("https://trusted-studio.cloud.run/?"))
        self.assertIn(f"localhost%3A{port}", started["handoff_url"])

        # Untrusted origin -> rejected
        status, hdrs, _ = self._raw_http(
            port,
            "OPTIONS",
            "/api/sync/auth-callback",
            headers={"Origin": "https://evil.example"},
        )
        self.assertEqual(status, 403)
        self.assertNotIn("Access-Control-Allow-Origin", hdrs)

        # Exact configured cloud_url origin -> OPTIONS allowed with exact origin (never *)
        status, hdrs, _ = self._raw_http(
            port,
            "OPTIONS",
            "/api/sync/auth-callback",
            headers={"Origin": "https://trusted-studio.cloud.run"},
        )
        self.assertEqual(status, 204)
        self.assertEqual(hdrs.get("Access-Control-Allow-Origin"), "https://trusted-studio.cloud.run")

        # Fail-closed token checks in complete_google_handoff:
        # 1) Mismatched refresh_token UID rejected
        transport.refresh_uid_override = "attacker-uid-999"
        with self.assertRaises(ValueError):
            engine.complete_google_handoff(state=started["state"], refresh_token="rt-bad", id_token="id-ok")

        # 2) Empty lookup_account response rejected
        transport.refresh_uid_override = None
        transport.lookup_empty = True
        started2 = engine.begin_google_handoff(f"http://localhost:{port}")
        with self.assertRaises(ValueError):
            engine.complete_google_handoff(state=started2["state"], refresh_token="rt-ok", id_token="id-bad", uid="spoofed")

    def test_4_legacy_auth_migrated_out_of_workspace_with_0600_perms(self) -> None:
        ws = self._workspace()
        cfg = self._config_dir()
        legacy = ws / ".cloud_auth.json"
        legacy.write_text(json.dumps({"uid": "u1", "email": "w@example.com", "refresh_token": "rt-secret"}), encoding="utf-8")

        mgr = StudioSessionManager(ws)
        engine = CloudSyncEngine(
            mgr,
            firebase_config={"apiKey": "k", "projectId": "p", "firestoreDatabaseId": "db"},
            transport=FakeFirestoreTransport(),
            auto_start_background=False,
            config_dir=cfg,
        )
        # Legacy file in workspace must be deleted and migrated to private config_dir with 0600
        self.assertFalse(legacy.exists())
        self.assertTrue(engine.auth_file.is_file())
        self.assertEqual(stat.S_IMODE(os.stat(engine.auth_file).st_mode), 0o600)
        self.assertTrue(engine.get_status()["signed_in"])

    def test_5_export_blocks_header_and_rtf_injection_and_payload_limits(self) -> None:
        fname, _ct, raw_rtf = render_export_bytes(
            slug="harbor",
            title="Harbor",
            version_label='v1\\object{\\*\\objdata deadbeef}"\r\nSet-Cookie: evil=1',
            text="Quiet sea.",
            fmt="rtf",
        )
        self.assertEqual(fname, "harbor-v1-manuscript.rtf")
        rtf_text = raw_rtf.decode("utf-8")
        self.assertNotIn("objdata", rtf_text)
        self.assertNotIn("Set-Cookie", rtf_text)

        # Oversized request body returns 413 Payload Too Large
        srv, port, _ws, _cfg = self._start_local_server()
        status, _, _ = self._raw_http(
            port,
            "POST",
            "/api/save",
            headers={
                "X-Studio-Token": srv.studio_token,
                "Content-Type": "application/json",
                "Content-Length": str(MAX_REQUEST_BODY_BYTES + 10),
            },
            body=b"",
        )
        self.assertEqual(status, 413)

    def test_6_macos_build_script_strips_personal_configs_and_builds_clean_seed(self) -> None:
        # Run build_macos_app.sh and verify dist bundle has zero personal secrets/configs/drafts
        res = subprocess.run(
            ["bash", "packaging/macos/build_macos_app.sh"],
            cwd=str(self.repo_root),
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(res.returncode, 0)
        resources = self.repo_root / "dist" / "Untitled Fiction Studio.app" / "Contents" / "Resources"
        self.assertFalse((resources / "studio_harness" / "firebase_config.json").exists())
        self.assertFalse((resources / "studio_harness" / "cloud_url.txt").exists())
        seed_dir = resources / "story-studio-seed"
        self.assertFalse((seed_dir / ".cloud_auth.json").exists())
        self.assertFalse((seed_dir / ".cloud_config.json").exists())
        self.assertFalse((seed_dir / ".sync_state.json").exists())
        self.assertFalse((seed_dir / "backups").exists())
        self.assertEqual((seed_dir / "pieces" / "untitled" / "draft.md").read_text(encoding="utf-8"), "")


if __name__ == "__main__":
    unittest.main()
