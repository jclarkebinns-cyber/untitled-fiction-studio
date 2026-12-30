"""Tests for offline-first two-way cloud sync, 3-way conflict snapshot preservation, and Cloud Run server mode."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import tempfile
import threading
import unittest
import urllib.request

from studio_harness.cloud_sync import (
    CloudSyncEngine,
    fs_doc_to_py,
    merge_piece_states,
    py_to_fs_doc,
)
from studio_harness.server import create_http_server
from studio_harness.session import StudioSessionManager
from studio_harness.workspace import bootstrap_workspace_if_needed


class FakeFirestoreTransport:
    """In-memory stand-in for Firebase Auth & Firestore REST API for deterministic offline tests."""

    def __init__(self) -> None:
        self.remote_pieces: dict[str, dict] = {}
        self.offline: bool = False
        self.uid = "user-test-123"
        self.email = "writer@example.com"

    def sign_in_with_password(self, email: str, password: str) -> dict:
        if self.offline:
            raise ConnectionError("Airplane mode")
        return {
            "localId": self.uid,
            "email": email,
            "idToken": "id-tok-1",
            "refreshToken": "ref-tok-1",
            "expiresIn": "3600",
        }

    def sign_up_with_password(self, email: str, password: str) -> dict:
        return self.sign_in_with_password(email, password)

    def refresh_id_token(self, refresh_token: str) -> dict:
        if self.offline:
            raise ConnectionError("Airplane mode")
        return {
            "id_token": "id-tok-refreshed",
            "refresh_token": refresh_token,
            "user_id": self.uid,
            "expires_in": "3600",
        }

    def lookup_account(self, id_token: str) -> dict:
        return {"localId": self.uid, "email": self.email}

    def query_user_pieces(self, id_token: str, uid: str) -> dict[str, dict]:
        if self.offline:
            raise ConnectionError("Airplane mode")
        return {k: json.loads(json.dumps(v)) for k, v in self.remote_pieces.items() if v.get("ownerId") == uid}

    def upsert_piece(self, id_token: str, uid: str, slug: str, piece_doc: dict) -> dict:
        if self.offline:
            raise ConnectionError("Airplane mode")
        # Round-trip through Firestore value encoding to verify fidelity
        encoded = py_to_fs_doc(piece_doc)
        decoded = fs_doc_to_py(encoded)
        self.remote_pieces[slug] = decoded
        return decoded


class TestCloudSyncAndServer(unittest.TestCase):
    def setUp(self) -> None:
        self.repo_root = Path(__file__).resolve().parent.parent
        self.seed = self.repo_root / "story-studio"

    def _workspace(self) -> Path:
        tmp = Path(tempfile.mkdtemp(prefix="studio_sync_"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        bootstrap_workspace_if_needed(tmp, self.seed)
        return tmp

    def test_1_firestore_value_roundtrip(self) -> None:
        doc = {
            "ownerId": "uid1",
            "slug": "rain",
            "title": "rain",
            "versions": ["v001", "v002"],
            "latestVersion": "v002",
            "versionTexts": {"v001": "First line.", "v002": "Second line."},
            "versionNotes": {"v002": "Tighter ending."},
            "seeds": [{"id": "s1", "text": "wet slate", "tag": "seed", "origin": "desk note", "version_id": "v1"}],
            "deletedSeedIds": ["s0"],
            "deleted": False,
            "createdAt": 1700000000000,
            "updatedAt": 1700000005000,
            "updatedBy": "macos",
        }
        rt = fs_doc_to_py(py_to_fs_doc(doc))
        self.assertEqual(rt, doc)

    def test_2_offline_plane_draft_syncs_and_preserves_conflicts_as_new_version(self) -> None:
        ws = self._workspace()
        mgr = StudioSessionManager(ws)
        mgr.create_piece("Harbor", text="Original opening at the pier.")

        transport = FakeFirestoreTransport()
        engine = CloudSyncEngine(
            mgr,
            firebase_config={"apiKey": "k", "projectId": "p", "firestoreDatabaseId": "db"},
            transport=transport,
            cloud_url="https://studio.example.run.app",
            auto_start_background=False,
        )

        # 1. Sign in -> pushes Harbor to cloud
        st = engine.sign_in_email_password("writer@example.com", "secret123")
        self.assertTrue(st["signed_in"])
        self.assertEqual(st["state"], "synced")
        self.assertIn("harbor", transport.remote_pieces)
        self.assertEqual(transport.remote_pieces["harbor"]["versionTexts"]["v001"], "Original opening at the pier.")

        # 2. User gets on a plane (offline) and edits v001 locally
        transport.offline = True
        mgr.save_draft_or_snapshot("harbor", "Plane edit: mist rolled over the pier.", version_id="v001")
        st_off = engine.sync_now()
        self.assertEqual(st_off["state"], "offline")

        # 3. Meanwhile, work Chrome edited the SAME v001 remotely
        transport.remote_pieces["harbor"]["versionTexts"]["v001"] = "Work Chrome edit: harbor bells rang at dusk."
        transport.remote_pieces["harbor"]["updatedAt"] += 10_000
        transport.remote_pieces["harbor"]["updatedBy"] = "web"

        # 4. Plane lands -> Wi-Fi returns -> two-way sync preserves BOTH drafts without overwriting!
        transport.offline = False
        st_landed = engine.sync_now()
        self.assertEqual(st_landed["state"], "synced")
        self.assertEqual(len(st_landed["conflicts"]), 1)

        local_piece = mgr.get_piece_data("harbor")
        self.assertEqual(local_piece["version_labels"], ["v1", "v2"])
        self.assertEqual(local_piece["version_texts"]["v1"].strip(), "Work Chrome edit: harbor bells rang at dusk.")
        self.assertEqual(local_piece["version_texts"]["v2"].strip(), "Plane edit: mist rolled over the pier.")
        self.assertIn("Synced conflict snapshot", local_piece["version_notes"]["v2"])
        # Cloud also receives the preserved v002 snapshot
        self.assertEqual(transport.remote_pieces["harbor"]["versions"], ["v001", "v002"])
        self.assertEqual(
            transport.remote_pieces["harbor"]["versionTexts"]["v002"],
            "Plane edit: mist rolled over the pier.",
        )

    def test_3_seed_union_and_tombstone_deletion(self) -> None:
        ws = self._workspace()
        mgr = StudioSessionManager(ws)
        mgr.create_piece("Salt", text="A cold morning.")
        seeds = mgr.add_seed("salt", "smell of kelp", tag="seed", version_id="v1")
        sid1 = seeds[0]["id"]

        transport = FakeFirestoreTransport()
        engine = CloudSyncEngine(
            mgr,
            firebase_config={"apiKey": "k", "projectId": "p", "firestoreDatabaseId": "db"},
            transport=transport,
            auto_start_background=False,
        )
        engine.sign_in_email_password("writer@example.com", "secret123")

        # Add a new seed remotely AND delete the original seed locally
        transport.remote_pieces["salt"]["seeds"].insert(
            0,
            {"id": "remote-seed-99", "text": "brass compass", "tag": "cut", "origin": "from v1", "version_id": "v1"},
        )
        mgr.delete_seed("salt", sid1)

        engine.sync_now()
        final_seeds = mgr.get_piece_data("salt")["seeds"]
        final_ids = [s["id"] for s in final_seeds]
        self.assertNotIn(sid1, final_ids)
        self.assertIn("remote-seed-99", final_ids)

    def test_4_google_handoff_csrf_validation(self) -> None:
        ws = self._workspace()
        mgr = StudioSessionManager(ws)
        transport = FakeFirestoreTransport()
        engine = CloudSyncEngine(
            mgr,
            firebase_config={"apiKey": "k", "projectId": "p", "firestoreDatabaseId": "db"},
            transport=transport,
            cloud_url="https://studio.example.run.app",
            auto_start_background=False,
        )
        started = engine.begin_google_handoff("http://localhost:8765")
        self.assertIn("desktop_callback=", started["handoff_url"])
        self.assertIn(started["state"], started["handoff_url"])

        with self.assertRaises(ValueError):
            engine.complete_google_handoff(
                state="wrong-nonce",
                refresh_token="ref-1",
                id_token="id-1",
                uid="u1",
                email="writer@example.com",
            )

        res = engine.complete_google_handoff(
            state=started["state"],
            refresh_token="ref-1",
            id_token="id-1",
            uid="user-test-123",
            email="writer@example.com",
        )
        self.assertTrue(res["signed_in"])
        self.assertEqual(res["state"], "synced")

    def test_5_cloud_mode_server_config_and_stateless_export(self) -> None:
        import os

        tmp_cfg_dir = Path(tempfile.mkdtemp(prefix="studio_fbcfg_"))
        self.addCleanup(shutil.rmtree, tmp_cfg_dir, ignore_errors=True)
        cfg_file = tmp_cfg_dir / "firebase-applet-config.json"
        cfg_file.write_text(
            json.dumps(
                {
                    "apiKey": "test-api-key",
                    "projectId": "test-project-123",
                    "firestoreDatabaseId": "untitled-fiction-studio-db",
                }
            ),
            encoding="utf-8",
        )
        old_env = os.environ.get("STUDIO_FIREBASE_CONFIG")
        os.environ["STUDIO_FIREBASE_CONFIG"] = str(cfg_file)
        self.addCleanup(
            lambda: os.environ.pop("STUDIO_FIREBASE_CONFIG", None)
            if old_env is None
            else os.environ.__setitem__("STUDIO_FIREBASE_CONFIG", old_env)
        )

        srv = create_http_server(host="127.0.0.1", port=0, cloud_mode=True)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config", timeout=3) as resp:
            cfg = json.loads(resp.read().decode("utf-8"))
        self.assertEqual(cfg["mode"], "cloud")
        self.assertIsInstance(cfg["firebase_config"], dict)
        self.assertEqual(cfg["firebase_config"]["projectId"], "test-project-123")

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/cloud_client.js", timeout=3) as resp:
            js_src = resp.read().decode("utf-8")
        self.assertIn("createCloudStudioClient", js_src)

        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/export",
            data=json.dumps(
                {
                    "slug": "harbor",
                    "title": "harbor",
                    "version_label": "v2",
                    "text": "The bells rang.",
                    "format": "rtf",
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=3) as resp:
            rtf_bytes = resp.read().decode("utf-8")
        self.assertTrue(rtf_bytes.startswith(r"{\rtf1"))
        self.assertIn("The bells rang.", rtf_bytes)

    def test_6_bring_your_own_firebase_runtime_configure(self) -> None:
        ws = self._workspace()
        mgr = StudioSessionManager(ws)
        engine = CloudSyncEngine(
            mgr,
            firebase_config={},
            cloud_url="",
            auto_start_background=False,
        )
        self.assertFalse(engine.get_status()["configured"])

        # Rejects placeholder values from example template
        with self.assertRaises(ValueError):
            engine.configure_firebase({"apiKey": "YOUR_FIREBASE_WEB_API_KEY", "projectId": "YOUR_PROJECT_ID"})

        st = engine.configure_firebase(
            {
                "apiKey": "real-user-key",
                "projectId": "my-own-firebase-99",
                "firestoreDatabaseId": "untitled-fiction-studio-db",
            },
            cloud_url="https://my-studio.cloud.run",
        )
        self.assertTrue(st["configured"])
        self.assertEqual(st["project_id"], "my-own-firebase-99")
        self.assertEqual(st["cloud_url"], "https://my-studio.cloud.run")
        self.assertTrue((ws / ".cloud_config.json").is_file())


if __name__ == "__main__":
    unittest.main()
