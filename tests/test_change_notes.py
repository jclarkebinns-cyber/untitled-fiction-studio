"""Checks for versions, writer notes, and non-judgemental 'what changed' summaries.

No network and no API key: the model is a scripted stand-in.
"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import tempfile
import threading
import unittest
import urllib.request

from studio_harness.change_notes import (
    CHANGE_WRITER_SYSTEM_PROMPT,
    build_change_user_prompt,
    check_change_note,
    is_change_note,
    run_change_writer,
)
from studio_harness.profiler import build_cold_profile, build_diff_profile
from studio_harness.server import StudioRequestHandler, create_http_server
from studio_harness.session import StudioSessionManager
from studio_harness.workspace import bootstrap_workspace_if_needed

# Test fixtures only (never shipped in the workspace or the UI).
V1 = (
    "Anna carried the ladder across the yard. The gate was open and the hens were out.\n\n"
    "He had said he would mend the latch on Sunday. She set the ladder against the wall and climbs to the gutter.\n\n"
    "“You should have waited,” her mother called from the kitchen window."
)
# v2: the latch sentence moves to the end, "climbs" becomes "climbed", and one sentence is added.
V2 = (
    "Anna carried the ladder across the yard. The gate was open and the hens were out.\n\n"
    "She set the ladder against the wall and climbed to the gutter.\n\n"
    "“You should have waited,” her mother called from the kitchen window. Anna did not look down. "
    "He had said he would mend the latch on Sunday."
)
# v2 after a further big edit: the hens sentence is cut.
V2_EDITED = V2.replace(" The gate was open and the hens were out.", "")
# One word different from v1: too small to write up.
V1_ONE_WORD = V1.replace("climbs", "climbed")

GOOD = {
    "what_changed": (
        'The sentence "He had said he would mend the latch" has moved from the second paragraph to the end of v2. '
        '"climbs to the gutter" is now "climbed to the gutter". '
        'A new sentence, "Anna did not look down", follows the mother\'s line.'
    )
}
BAD = {
    "what_changed": (
        'The ending is stronger now that "Anna did not look down" is there. '
        'The narrator "watches from the roof" in v2. '
        "You could cut the hens. "
        "The latch sentence has moved to the end of v2."
    )
}


def scripted_model(*responses: dict):
    calls: list[tuple[str, str]] = []

    def _caller(system_prompt: str, user_prompt: str) -> dict:
        calls.append((system_prompt, user_prompt))
        return json.loads(json.dumps(responses[min(len(calls), len(responses)) - 1]))

    _caller.calls = calls  # type: ignore[attr-defined]
    return _caller


def diff_between(prev_text: str, curr_text: str):
    return build_diff_profile("v001", prev_text, build_cold_profile("ladder-fixture", "v002", curr_text), curr_text)


class TestChangeNotes(unittest.TestCase):
    def setUp(self) -> None:
        self.repo_root = Path(__file__).resolve().parent.parent
        self.canonical_workspace = self.repo_root / "story-studio"

    def _workspace(self) -> Path:
        tmp_dir = Path(tempfile.mkdtemp(prefix="studio_changes_"))
        self.addCleanup(shutil.rmtree, tmp_dir, ignore_errors=True)
        bootstrap_workspace_if_needed(tmp_dir, self.canonical_workspace)
        return tmp_dir

    def test_1_no_model_when_there_is_nothing_to_write_up(self) -> None:
        model = scripted_model(GOOD)
        first, _ = run_change_writer(None, "v1", None, V1, diff_between(V1, V1), llm_caller=model)
        same, _ = run_change_writer("v1", "v2", V1, V1, diff_between(V1, V1), llm_caller=model)
        small, _ = run_change_writer("v1", "v2", V1, V1_ONE_WORD, diff_between(V1, V1_ONE_WORD), llm_caller=model)
        self.assertEqual([first["status"], same["status"], small["status"]], ["first_version", "no_change", "small_change"])
        self.assertEqual(len(model.calls), 0)
        for record in (first, same, small):
            self.assertTrue(is_change_note(record))
            self.assertEqual(record["what_changed"], "")

    def test_2_a_plain_account_is_kept_as_written(self) -> None:
        model = scripted_model(GOOD)
        record, _ = run_change_writer("v1", "v2", V1, V2, diff_between(V1, V2), llm_caller=model)
        self.assertEqual(len(model.calls), 1)
        self.assertEqual(record["status"], "written")
        self.assertEqual(record["what_changed"], GOOD["what_changed"])
        self.assertEqual((record["from_version"], record["to_version"]), ("v1", "v2"))
        self.assertFalse(record["checks"]["retried"])
        self.assertEqual(record["checks"]["notes"], [])
        self.assertGreater(record["counts"]["places"], 0)

    def test_3_judgement_false_quotes_and_advice_are_caught_and_sent_back_once(self) -> None:
        kinds = {v["kind"] for v in check_change_note(BAD["what_changed"], V1, V2)}
        self.assertEqual(kinds, {"judgement", "quotes"})
        model = scripted_model(BAD, GOOD)
        record, _ = run_change_writer("v1", "v2", V1, V2, diff_between(V1, V2), llm_caller=model)
        self.assertEqual(len(model.calls), 2)
        self.assertIn("judges or advises", model.calls[1][1])
        self.assertIn("are not in either version", model.calls[1][1])
        self.assertEqual(record["what_changed"], GOOD["what_changed"])
        self.assertTrue(record["checks"]["retried"])

    def test_4_what_still_fails_is_removed_never_rewritten(self) -> None:
        model = scripted_model(BAD)
        record, _ = run_change_writer("v1", "v2", V1, V2, diff_between(V1, V2), llm_caller=model)
        self.assertEqual(len(model.calls), 2)
        self.assertEqual(record["what_changed"], "The latch sentence has moved to the end of v2.")
        self.assertFalse(record["checks"]["judgement"]["ok"])
        self.assertFalse(record["checks"]["quotes"]["ok"])
        self.assertTrue(record["checks"]["notes"])

    def test_5_quoting_cut_words_and_the_writers_own_should_is_fine(self) -> None:
        account = (
            'v2 no longer has "climbs to the gutter" in the present tense. '
            'The mother\'s line "You should have waited" is the same in both.'
        )
        self.assertEqual(check_change_note(account, V1, V2), [])

    def test_6_the_model_sees_both_versions_and_the_changes_and_nothing_else(self) -> None:
        prompt = build_change_user_prompt("v1", "v2", V1, V2, diff_between(V1, V2))
        self.assertIn("EARLIER VERSION (v1)", prompt)
        self.assertIn("LATER VERSION (v2)", prompt)
        self.assertIn("Anna did not look down.", prompt)
        self.assertIn("climbs to the gutter", prompt)
        self.assertIn("Changes found by code", prompt)
        for forbidden in ("Codex", "Praxis", "ladder-fixture", "[P1", "pointer"):
            self.assertNotIn(forbidden, CHANGE_WRITER_SYSTEM_PROMPT + prompt)
        for agreed in ("Never judge.", "Say what changed, not what it means.", "Little is the point."):
            self.assertIn(agreed, CHANGE_WRITER_SYSTEM_PROMPT)

    def test_7_change_notes_cache_staleness_and_explicit_reread(self) -> None:
        tmp_dir = self._workspace()
        model = scripted_model(GOOD)
        mgr = StudioSessionManager(tmp_dir, llm_caller=model)
        mgr.save_draft_or_snapshot("untitled", V1, create_snapshot=False, version_id="v1")

        first = mgr.get_or_run_change_note("untitled", "v001")
        self.assertEqual(first["change_note"]["status"], "first_version")
        self.assertEqual(len(model.calls), 0)

        mgr.save_draft_or_snapshot("untitled", V2, create_snapshot=True)
        second = mgr.get_or_run_change_note("untitled", "v002")
        self.assertEqual(second["change_note"]["status"], "written")
        self.assertEqual(len(model.calls), 1)

        # A brand-new studio with no model still shows the saved write-up.
        mgr2 = StudioSessionManager(tmp_dir)
        again = mgr2.get_or_run_change_note("untitled", "v002")
        self.assertEqual(again["change_note"]["what_changed"], GOOD["what_changed"])
        self.assertFalse(again["change_note"]["stale"])

        # Draft moves on: keeps old write-up, marks stale, spends 0 calls until force_fresh=True.
        mgr.save_draft_or_snapshot("untitled", V2_EDITED, create_snapshot=False, version_id="v2")
        stale = mgr.get_or_run_change_note("untitled", "v002")
        self.assertTrue(stale["change_note"]["stale"])
        self.assertEqual(len(model.calls), 1)
        ui = mgr.get_piece_data("untitled", "v2")
        self.assertTrue(ui["version_changes"]["v2"]["stale"])

        reread = mgr.get_or_run_change_note("untitled", "v002", force_fresh=True)
        self.assertFalse(reread["change_note"]["stale"])
        self.assertEqual(len(model.calls), 2)

        # Put v2 back to v1: nothing to write up, so no model call.
        mgr.save_draft_or_snapshot("untitled", V1, create_snapshot=False, version_id="v2")
        back = mgr.get_or_run_change_note("untitled", "v002")
        self.assertEqual(back["change_note"]["status"], "no_change")
        self.assertEqual(len(model.calls), 2)

    def test_8_notes_are_the_writers_and_carry_into_the_next_version(self) -> None:
        tmp_dir = self._workspace()
        model = scripted_model(GOOD)
        mgr = StudioSessionManager(tmp_dir, llm_caller=model)
        mgr.save_draft_or_snapshot("untitled", V1, create_snapshot=False, version_id="v1")
        mine = "Tense slips at the gutter.\n\nWho is 'he'? KEEP-THIS-PRIVATE"
        saved = mgr.save_notes("untitled", "v1", mine)
        self.assertEqual(saved["version_notes"]["v1"], mine)

        mgr.save_draft_or_snapshot("untitled", V2, create_snapshot=True)
        notes = mgr.get_piece_data("untitled", "v2")["version_notes"]
        self.assertEqual(notes["v2"], mine)
        self.assertEqual(notes["v001"], mine)

        mgr.save_notes("untitled", "v2", "Tense fixed.")
        notes = StudioSessionManager(tmp_dir).get_piece_data("untitled", "v2")["version_notes"]
        self.assertEqual((notes["v1"], notes["v2"]), (mine, "Tense fixed."))

        # The writer's notes and the Drawer never reach the model.
        mgr.add_seed("untitled", "A spare line about hens. DRAWER-ONLY", tag="seed")
        mgr.get_or_run_change_note("untitled", "v002", force_fresh=True)
        self.assertEqual(len(model.calls), 1)
        sent = " ".join(model.calls[0])
        self.assertNotIn("KEEP-THIS-PRIVATE", sent)
        self.assertNotIn("Tense fixed.", sent)
        self.assertNotIn("DRAWER-ONLY", sent)

        mgr.save_notes("untitled", "v2", "   ")
        self.assertEqual(mgr.get_piece_data("untitled", "v2")["version_notes"]["v2"], "")
        self.assertFalse((tmp_dir / "pieces" / "untitled" / "notes" / "v002.md").exists())

    def test_9_api_serves_change_notes_and_saves_writer_notes(self) -> None:
        tmp_dir = Path(tempfile.mkdtemp(prefix="studio_changes_api_"))
        previous_manager = StudioRequestHandler.manager
        server = create_http_server(host="127.0.0.1", port=0, workspace_dir=tmp_dir)
        StudioRequestHandler.manager.llm_caller = scripted_model(GOOD)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def post_json(path: str, payload: dict) -> dict:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}{path}",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as r:
                return json.loads(r.read().decode("utf-8"))

        try:
            post_json("/api/save", {"slug": "untitled", "text": V1, "version": "v1"})
            post_json("/api/notes", {"slug": "untitled", "version": "v1", "text": "Check the tense."})
            made = post_json("/api/save", {"slug": "untitled", "text": V2, "snapshot": True})
            self.assertEqual(made["version_label"], "v2")
            self.assertEqual(made["version_notes"]["v2"], "Check the tense.")
            read = post_json("/api/changes", {"slug": "untitled", "version": "v2", "text": V2})
            record = read["change_note"]
            self.assertEqual(record["kind"], "changes")
            self.assertEqual(record["what_changed"], GOOD["what_changed"])
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as r:
                page = r.read().decode("utf-8")
            self.assertIn("tracing paper", page)
            self.assertIn("myNotesText", page)
        finally:
            server.shutdown()
            server.server_close()
            StudioRequestHandler.manager = previous_manager
            shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
