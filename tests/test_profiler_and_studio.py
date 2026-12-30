"""Offline tests for manuscript profiling, version/piece provenance, notes, Drawer, Skeleton, backups, exports, HTTP API, and macOS app health."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from studio_harness.macos_app import main as macos_app_main
from studio_harness.profiler import build_cold_profile, build_diff_profile
from studio_harness.server import StudioRequestHandler, create_http_server
from studio_harness.session import StudioSessionManager
from studio_harness.tracing_lenses import build_skeleton_lens, human_share
from studio_harness.workspace import bootstrap_workspace_if_needed

SAMPLE_DIALOGUE = (
    '“Wait...” Dr. Vance said, holding the brass key. “Are you sure?”\n\n'
    "She did not answer at once. The corridor smelled of wet wool and lime. "
    "Mr. Hale stood at the top of the stair with his coat over one arm."
)

SAMPLE_V2 = (
    '“Wait...” Dr. Vance said, holding the brass key. “Are you sure?”\n\n'
    "She answered before the clock struck. The corridor smelled of cold rain and iron. "
    "Mr. Hale had already gone down the stair and left his coat on the rail."
)


class TestProfilerAndStudio(unittest.TestCase):
    def setUp(self) -> None:
        self.repo_root = Path(__file__).resolve().parent.parent
        self.seed = self.repo_root / "story-studio"

    def _workspace(self) -> Path:
        tmp = Path(tempfile.mkdtemp(prefix="studio_core_"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        bootstrap_workspace_if_needed(tmp, self.seed)
        return tmp

    def test_1_dialogue_ellipsis_and_honorific_safe_sentence_indexing(self) -> None:
        prof = build_cold_profile("stair", "v001", SAMPLE_DIALOGUE)
        self.assertEqual(prof.total_paragraphs, 2)
        p1_sents = [s.text for s in prof.paragraphs[0].sentences]
        p2_sents = [s.text for s in prof.paragraphs[1].sentences]
        self.assertEqual(len(p1_sents), 2)
        self.assertIn("Dr. Vance", p1_sents[0])
        self.assertEqual(len(p2_sents), 3)
        self.assertIn("Mr. Hale", p2_sents[2])
        self.assertGreater(prof.quoted_dialogue_pct, 0.0)

    def test_2_cross_draft_diff_and_small_change_flag(self) -> None:
        tiny = SAMPLE_DIALOGUE.replace("brass", "iron")
        p_tiny = build_cold_profile("stair", "v002", tiny)
        d_tiny = build_diff_profile("v001", SAMPLE_DIALOGUE, p_tiny, tiny)
        self.assertTrue(d_tiny.is_small_change)
        self.assertLess(d_tiny.changed_word_count, 15)

        p2 = build_cold_profile("stair", "v002", SAMPLE_V2)
        d_big = build_diff_profile("v001", SAMPLE_DIALOGUE, p2, SAMPLE_V2)
        self.assertFalse(d_big.is_small_change)
        self.assertGreater(len(d_big.hunks), 0)

    def test_3_piece_and_version_lifecycle_with_trash_undo(self) -> None:
        ws = self._workspace()
        mgr = StudioSessionManager(ws)

        created = mgr.create_piece("Rain on the Stair", text=SAMPLE_DIALOGUE)
        self.assertEqual(created["slug"], "rain-on-the-stair")
        self.assertEqual(created["version_label"], "v1")

        v2 = mgr.save_draft_or_snapshot("rain-on-the-stair", SAMPLE_V2, create_snapshot=True)
        self.assertEqual(v2["version_label"], "v2")
        self.assertEqual(v2["version_labels"], ["v1", "v2"])

        # Delete v2 -> moves to .trash and restores cleanly
        after_del = mgr.delete_version("rain-on-the-stair", "v2")
        self.assertEqual(after_del["version_labels"], ["v1"])
        restored = mgr.restore_version("rain-on-the-stair", "v2")
        self.assertEqual(restored["version_labels"], ["v1", "v2"])

        # Rename piece -> directory and title update cleanly
        renamed = mgr.rename_piece("rain-on-the-stair", "Cold Rain")
        self.assertEqual(renamed["new_slug"], "cold-rain")
        self.assertEqual(renamed["piece"]["title"], "cold rain")

        # Delete piece -> moves to .trash and restores cleanly
        mgr.delete_piece("cold-rain")
        self.assertNotIn("cold-rain", [p["slug"] for p in mgr.list_pieces()])
        mgr.restore_piece("cold-rain")
        self.assertIn("cold-rain", [p["slug"] for p in mgr.list_pieces()])

    def test_4_drawer_backups_and_clean_export_md_rtf(self) -> None:
        ws = self._workspace()
        mgr = StudioSessionManager(ws)
        mgr.create_piece("Lantern", text=SAMPLE_DIALOGUE)

        seeds = mgr.add_seed("lantern", "A spare image of wet wool.", tag="cut", origin="cut · P2 · v1", version_id="v1")
        self.assertEqual(len(seeds), 1)
        remaining = mgr.delete_seed("lantern", seeds[0]["id"])
        self.assertEqual(remaining, [])

        # Automatic Markdown backups exist
        self.assertTrue((ws / "backups" / "lantern--latest.md").is_file())
        self.assertTrue((ws / "backups" / "lantern--v001.md").is_file())

        # Markdown & Standard Manuscript Format RTF exports
        md_name, md_ct, md_bytes = mgr.export_piece("lantern", "v1", fmt="md")
        self.assertTrue(md_name.endswith(".md"))
        self.assertIn("text/markdown", md_ct)
        self.assertIn("Dr. Vance", md_bytes.decode("utf-8"))

        rtf_name, rtf_ct, rtf_bytes = mgr.export_piece("lantern", "v1", fmt="rtf")
        self.assertTrue(rtf_name.endswith(".rtf"))
        self.assertEqual(rtf_ct, "application/rtf")
        self.assertTrue(rtf_bytes.decode("utf-8").startswith(r"{\rtf1"))

    def test_5_notes_carry_forward_and_persist(self) -> None:
        ws = self._workspace()
        mgr = StudioSessionManager(ws)
        mgr.save_draft_or_snapshot("untitled", SAMPLE_DIALOGUE, create_snapshot=False, version_id="v1")

        saved = mgr.save_notes("untitled", "v1", "Check the stair lighting.")
        self.assertEqual(saved["version_notes"]["v1"], "Check the stair lighting.")

        mgr.save_draft_or_snapshot("untitled", SAMPLE_V2, create_snapshot=True)
        notes = mgr.get_piece_data("untitled", "v2")["version_notes"]
        self.assertEqual(notes["v1"], "Check the stair lighting.")
        self.assertEqual(notes["v2"], "Check the stair lighting.")

        mgr.save_notes("untitled", "v2", "")
        self.assertEqual(mgr.get_piece_data("untitled", "v2")["version_notes"]["v2"], "")
        self.assertEqual(mgr.get_piece_data("untitled", "v1")["version_notes"]["v1"], "Check the stair lighting.")

    def test_6_skeleton_is_pure_offline_code_and_rejects_other_lenses(self) -> None:
        ws = self._workspace()
        mgr = StudioSessionManager(ws)
        mgr.save_draft_or_snapshot("untitled", SAMPLE_DIALOGUE, create_snapshot=False, version_id="v1")

        sk = mgr.run_tracing_lens("untitled", "skeleton", version_id="v1")
        self.assertEqual(sk["lens"], "skeleton")
        self.assertEqual(sk["result"]["powered_by"], "code")
        self.assertEqual(len(sk["result"]["paragraphs"]), 2)
        self.assertNotIn("%", sk["result"]["caption"])
        self.assertEqual(human_share(0.5), "about half")

        direct = build_skeleton_lens(SAMPLE_DIALOGUE)
        self.assertIsNotNone(direct["paragraphs"][0]["open_range"])
        self.assertIsNotNone(direct["paragraphs"][0]["close_range"])

        with self.assertRaises(ValueError):
            mgr.run_tracing_lens("untitled", "voices", version_id="v1")

    def test_7_offline_http_api_removed_ai_routes_and_macos_check(self) -> None:
        ws = self._workspace()
        prev_mgr = StudioRequestHandler.manager
        server = create_http_server(host="127.0.0.1", port=0, workspace_dir=ws)
        port = server.server_address[1]
        th = threading.Thread(target=server.serve_forever, daemon=True)
        th.start()
        try:
            token = server.studio_token
            auth_hdr = {"X-Studio-Token": token}

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=5) as r:
                health = json.loads(r.read().decode("utf-8"))
            self.assertTrue(health["ok"])
            self.assertEqual(health["app"], "untitled-fiction-studio")
            self.assertNotIn("llm", health)

            req_boot = urllib.request.Request(f"http://127.0.0.1:{port}/api/bootstrap", headers=auth_hdr)
            with urllib.request.urlopen(req_boot, timeout=5) as r:
                boot = json.loads(r.read().decode("utf-8"))
            self.assertIn("pieces", boot)
            self.assertNotIn("llm", boot)

            # Offline Skeleton endpoint works cleanly
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/lens",
                data=json.dumps({"slug": "untitled", "lens": "skeleton", "text": SAMPLE_DIALOGUE}).encode("utf-8"),
                headers={"Content-Type": "application/json", **auth_hdr},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as r:
                lens_resp = json.loads(r.read().decode("utf-8"))
            self.assertEqual(lens_resp["lens"], "skeleton")

            # Removed AI endpoints return 404
            for removed_get in ("/api/llm-config", "/api/lenses"):
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(
                        urllib.request.Request(f"http://127.0.0.1:{port}{removed_get}", headers=auth_hdr),
                        timeout=5,
                    )
                self.assertEqual(ctx.exception.code, 404)

            for removed_post in ("/api/llm-config", "/api/llm-models", "/api/lenses/bundle", "/api/changes"):
                req_rm = urllib.request.Request(
                    f"http://127.0.0.1:{port}{removed_post}",
                    data=b"{}",
                    headers={"Content-Type": "application/json", **auth_hdr},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req_rm, timeout=5)
                self.assertEqual(ctx.exception.code, 404)
        finally:
            server.shutdown()
            server.server_close()
            StudioRequestHandler.manager = prev_mgr

        # Verify macOS app headless check-only mode exits 0 cleanly
        rc = macos_app_main(["--workspace", str(ws), "--check-only"])
        self.assertEqual(rc, 0)


if __name__ == "__main__":
    unittest.main()
