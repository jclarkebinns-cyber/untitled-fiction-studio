"""Tests for the five off-by-default tracing-paper lenses (Skeleton, Voices, Time, Open ends, Slips).

Zero network and zero API key spend: all LLM lenses use scripted stand-in responses.
"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import tempfile
import threading
import unittest
import urllib.request

from studio_harness.session import StudioSessionManager
from studio_harness.server import StudioRequestHandler, create_http_server
from studio_harness.tracing_lenses import (
    LENS_IDS,
    TRACING_LENS_SYSTEM_PROMPT,
    build_lens_user_prompt,
    build_skeleton_lens,
    check_lens_output,
    locate_quote,
    resolve_range,
    run_tracing_bundle,
    run_tracing_lens,
)
from studio_harness.workspace import bootstrap_workspace_if_needed

TERMS_DRAFT = (
    "You look in the mirror and see yourself. You are small, squat, made of clay and unable to move. "
    "Your static nature is all too common. You recall a time when you were different, made of skin, flesh, "
    "blood, hair, nails and teeth. Now you are stone and static.\n\n"
    "You are made, by no volition of your own. You lament brighter times, a time when you could feel the rush "
    "of the keyboard under your fingers, the ability to call your friend - now you are static, fixed, rooted. "
    "An ever-growing and slowing mass of material, pasted and moulded without your approval. At least you have a mirror.\n\n"
    "It could only end this way, unremarkable and generic. A replica of a human without the complexity and nuances "
    "of humanity. Flat. Indistinguishable. Inhuman.\n\n"
    "You think about a time when you revelled in your solitary confines, as your face bathed in the artificial blue "
    "light of a mass-produced phone, aggressively ripped from the earth to harvest your very essence, but merely "
    "creating a shadowy version. Immovable, passive, dangerous.\n\n"
    "What you wouldn't give to feel the breeze on your skin and the wind in your hair. Oh so cliché, but you see, "
    "I am a golem. I traded my being for an authorised, crudely moulded version of myself. I didn't know what was "
    "at stake. I shared, I swiped, I liked, I indulged. Every waking moment I was seduced by the blue glow; I craved "
    "its attention and it always delivered. Touch, tap, feel - gratified. So... tantalising. Its thirst for me was "
    "endless, finding new and exciting ways to flatter and entice. The memories still confuse me. Was I in… It is too "
    "scary to even imagine."
)

SLIP_DRAFT = (
    "Little Walter slept in his pram beside the orchard wall while the kettle boiled.\n\n"
    "“Can't you give her to Nanny?” Thomas asked without looking up from the ledger."
)


def scripted_model(*responses: dict):
    calls: list[tuple[str, str]] = []

    def _caller(system_prompt: str, user_prompt: str) -> dict:
        calls.append((system_prompt, user_prompt))
        return json.loads(json.dumps(responses[min(len(calls), len(responses)) - 1]))

    _caller.calls = calls  # type: ignore[attr-defined]
    return _caller


GOOD_VOICES = {
    "caption": (
        'The piece addresses "you" across the first two-thirds, pauses for one brief unaddressed paragraph, '
        'and shifts to "I" at "but you see, I am a golem". Nobody is named or quoted.'
    ),
    "spans": [
        {
            "start_quote": "You look in the mirror and see yourself.",
            "end_quote": "At least you have a mirror.",
            "role": "you",
        },
        {
            "start_quote": "It could only end this way",
            "end_quote": "Inhuman.",
            "role": "unaddressed",
        },
        {
            "start_quote": "You think about a time when you revelled",
            "end_quote": "the wind in your hair.",
            "role": "you",
        },
        {
            "start_quote": "I am a golem.",
            "end_quote": "too scary to even imagine.",
            "role": "I",
        },
    ],
    "two_ways": [
        {
            "quote": "but you see, I am a golem.",
            "note": "Reads either as turning to a reader or addressing the earlier figure.",
        }
    ],
}

GOOD_TIME = {
    "caption": (
        'Told in the present, with three brief looks back before a past-tense stretch near the end from '
        '"I traded my being" to "flatter and entice". The close returns to the present, apart from "Was I in…".'
    ),
    "base_tense": "present",
    "spans": [
        {"start_quote": "a time when you were different", "end_quote": "a time when you were different", "role": "look_back"},
        {"start_quote": "a time when you could feel", "end_quote": "a time when you could feel", "role": "look_back"},
        {"start_quote": "a time when you revelled", "end_quote": "as your face bathed", "role": "look_back"},
        {"start_quote": "I traded my being", "end_quote": "flatter and entice.", "role": "shift"},
        {"start_quote": "Was I in…", "end_quote": "Was I in…", "role": "shift"},
    ],
    "two_ways": [
        {
            "quote": "It could only end this way, unremarkable and generic.",
            "note": "Reads either as past tense or as outside time.",
        }
    ],
}

GOOD_OPEN_ENDS = {
    "caption": 'One sentence breaks off unfinished: "Was I in…". No question marks appear anywhere in the piece.',
    "spans": [{"start_quote": "Was I in…", "end_quote": "Was I in…", "role": "breaks_off"}],
}

GOOD_SLIPS_CLEAN = {
    "caption": "No literal clashes stand out in names, pronouns, or timeline.",
    "clashes": [],
}

GOOD_SLIPS_HIT = {
    "caption": 'The baby is introduced as "Little Walter" and "his", and later called "her" at "Can\'t you give her to Nanny?".',
    "clashes": [
        {
            "quote_a": "Little Walter slept in his pram",
            "quote_b": "Can't you give her to Nanny?",
            "note": 'Introduced as "Little Walter" and "his", then referred to as "her".',
        }
    ],
}


class TestTracingLenses(unittest.TestCase):
    def setUp(self) -> None:
        self.repo_root = Path(__file__).resolve().parent.parent
        self.canonical_workspace = self.repo_root / "story-studio"

    def _workspace(self) -> Path:
        tmp_dir = Path(tempfile.mkdtemp(prefix="studio_lenses_"))
        self.addCleanup(shutil.rmtree, tmp_dir, ignore_errors=True)
        bootstrap_workspace_if_needed(tmp_dir, self.canonical_workspace)
        return tmp_dir

    def test_1_skeleton_is_code_only_and_exact_on_terms(self) -> None:
        skel = build_skeleton_lens(TERMS_DRAFT)
        self.assertEqual(skel["lens"], "skeleton")
        self.assertEqual(skel["powered_by"], "code")
        self.assertEqual(len(skel["paragraphs"]), 5)
        self.assertNotIn("%", skel["caption"])
        self.assertIn("Five paragraphs", skel["caption"])
        self.assertIn("more than a third", skel["caption"])
        # Verify exact raw opening and closing slices for P1 and P5 (ellipsis-safe).
        p1 = skel["paragraphs"][0]
        p5 = skel["paragraphs"][4]
        self.assertEqual(
            TERMS_DRAFT[p1["open_range"]["start"] : p1["open_range"]["end"]],
            "You look in the mirror and see yourself.",
        )
        self.assertEqual(
            TERMS_DRAFT[p1["close_range"]["start"] : p1["close_range"]["end"]],
            "Now you are stone and static.",
        )
        self.assertEqual(
            TERMS_DRAFT[p5["open_range"]["start"] : p5["open_range"]["end"]],
            "What you wouldn't give to feel the breeze on your skin and the wind in your hair.",
        )
        self.assertEqual(
            TERMS_DRAFT[p5["close_range"]["start"] : p5["close_range"]["end"]],
            "It is too scary to even imagine.",
        )

    def test_2_contiguous_start_end_ranges_resolve_across_paragraphs(self) -> None:
        r = resolve_range(
            TERMS_DRAFT,
            "You look in the mirror and see yourself.",
            "At least you have a mirror.",
        )
        self.assertIsNotNone(r)
        s0, e1 = r
        sliced = TERMS_DRAFT[s0:e1]
        self.assertTrue(sliced.startswith("You look in the mirror"))
        self.assertTrue(sliced.endswith("At least you have a mirror."))
        self.assertIn("Now you are stone and static.", sliced)
        self.assertIn("You are made, by no volition of your own.", sliced)

        # Smart quotes and ASCII ellipsis normalise cleanly back to exact raw offsets.
        smart = locate_quote(SLIP_DRAFT, '"Can\'t you give her to Nanny?"')
        self.assertIsNotNone(smart)
        self.assertEqual(SLIP_DRAFT[smart[0] : smart[1]], "“Can't you give her to Nanny?”")

        ell = locate_quote(TERMS_DRAFT, "Was I in...")
        self.assertIsNotNone(ell)
        self.assertEqual(TERMS_DRAFT[ell[0] : ell[1]], "Was I in…")

    def test_3_clean_llm_lenses_pass_on_first_call_and_resolve_offsets(self) -> None:
        for lens_id, reply in [
            ("voices", GOOD_VOICES),
            ("time", GOOD_TIME),
            ("open_ends", GOOD_OPEN_ENDS),
            ("slips", GOOD_SLIPS_CLEAN),
        ]:
            model = scripted_model(reply)
            res, tokens = run_tracing_lens(lens_id, TERMS_DRAFT, llm_caller=model)
            self.assertEqual(len(model.calls), 1, f"{lens_id} should pass on first try")
            self.assertGreater(tokens, 0)
            self.assertFalse(res["checks"]["retried"])
            self.assertEqual(res["checks"]["notes"], [])
            for sp in res["spans"]:
                self.assertLess(sp["start"], sp["end"])
                self.assertTrue(TERMS_DRAFT[sp["start"] : sp["end"]].startswith(sp["start_quote"][:10]))

    def test_4_voice_rules_and_quote_checks_catch_violations_and_retry_once(self) -> None:
        bad_voices = {
            "caption": (
                'I noticed 68% of the piece uses "you", which is haunting and effective. '
                'You chose to quote "not in the text at all".'
            ),
            "spans": [{"start_quote": "invented phrase", "end_quote": "never written", "role": "you"}],
            "two_ways": [{"quote": "but you see, I am a golem.", "note": "Consider whether this feels powerful."}],
        }
        kinds = {v["kind"] for v in check_lens_output("voices", bad_voices, TERMS_DRAFT)}
        self.assertTrue({"telemetry", "fake_human", "tutor_voice", "quotes", "span_quote"}.issubset(kinds))

        model = scripted_model(bad_voices, GOOD_VOICES)
        res, _ = run_tracing_lens("voices", TERMS_DRAFT, llm_caller=model)
        self.assertEqual(len(model.calls), 2)
        self.assertTrue(res["checks"]["retried"])
        self.assertEqual(res["caption"], GOOD_VOICES["caption"])
        self.assertEqual(len(res["spans"]), 4)

    def test_5_salvage_drops_persistent_violations_and_keeps_quoted_cliche(self) -> None:
        # Quoting "Oh so cliché" from the draft must NOT trip the taste filter.
        quoted_ok = {
            "caption": 'The shift arrives right after "Oh so cliché, but you see".',
            "spans": [{"start_quote": "I am a golem.", "end_quote": "I am a golem.", "role": "I"}],
            "two_ways": [],
        }
        self.assertEqual(check_lens_output("voices", quoted_ok, TERMS_DRAFT), [])

        # Persistent violation after retry drops bad sentence & bad span cleanly (never rewrites).
        bad_twice = {
            "caption": 'This is haunting and powerful. Nobody is named or quoted.',
            "spans": [
                {"start_quote": "not real", "end_quote": "not real", "role": "you"},
                {"start_quote": "I am a golem.", "end_quote": "I am a golem.", "role": "I"},
            ],
            "two_ways": [],
        }
        model = scripted_model(bad_twice)
        res, _ = run_tracing_lens("voices", TERMS_DRAFT, llm_caller=model)
        self.assertEqual(len(model.calls), 2)
        self.assertEqual(res["caption"], "Nobody is named or quoted.")
        self.assertEqual(len(res["spans"]), 1)
        self.assertEqual(res["checks"]["dropped_spans"], 1)
        self.assertFalse(res["checks"]["voice_ok"])

    def test_6_slips_resolves_literal_clash_pairs(self) -> None:
        model = scripted_model(GOOD_SLIPS_HIT)
        res, _ = run_tracing_lens("slips", SLIP_DRAFT, llm_caller=model)
        self.assertEqual(len(res["clashes"]), 1)
        cl = res["clashes"][0]
        self.assertEqual(SLIP_DRAFT[cl["start_a"] : cl["end_a"]], "Little Walter slept in his pram")
        self.assertEqual(SLIP_DRAFT[cl["start_b"] : cl["end_b"]], "Can't you give her to Nanny?")

    def test_7_prompts_are_clean_room_isolated(self) -> None:
        for lens_id in ("voices", "time", "open_ends", "slips"):
            prompt = build_lens_user_prompt(lens_id, TERMS_DRAFT)
            combined = TRACING_LENS_SYSTEM_PROMPT + prompt
            for forbidden in ("Codex", "Praxis", "Terms and Conditions", "[P1", "pointer"):
                self.assertNotIn(forbidden, combined)

    def test_8_session_cache_staleness_and_http_api(self) -> None:
        ws = self._workspace()
        model = scripted_model(GOOD_VOICES)
        mgr = StudioSessionManager(ws, llm_caller=model)
        mgr.create_piece("terms and conditions", slug="terms", text=TERMS_DRAFT)

        # Skeleton uses 0 LLM calls.
        sk = mgr.run_tracing_lens("terms", "skeleton", version_id="v1")
        self.assertEqual(len(model.calls), 0)
        self.assertEqual(len(sk["result"]["paragraphs"]), 5)

        # Voices calls model once, then serves from disk cache on repeat click.
        v_first = mgr.run_tracing_lens("terms", "voices", version_id="v1")
        self.assertEqual(len(model.calls), 1)
        self.assertFalse(v_first["cached"])
        v_second = mgr.run_tracing_lens("terms", "voices", version_id="v1")
        self.assertEqual(len(model.calls), 1)
        self.assertTrue(v_second["cached"])
        self.assertFalse(v_second["result"]["stale"])

        # Editing the draft marks the cached lens stale without spending quota automatically.
        mgr.save_draft_or_snapshot("terms", TERMS_DRAFT + " Another line.", create_snapshot=False, version_id="v1")
        v_stale = mgr.run_tracing_lens("terms", "voices", version_id="v1")
        self.assertEqual(len(model.calls), 1)
        self.assertTrue(v_stale["result"]["stale"])

        # Explicit force_fresh calls the model again.
        v_fresh = mgr.run_tracing_lens("terms", "voices", version_id="v1", force_fresh=True)
        self.assertEqual(len(model.calls), 2)
        self.assertFalse(v_fresh["result"]["stale"])

        # HTTP endpoint round-trip on an ephemeral port.
        old_mgr = StudioRequestHandler.manager
        StudioRequestHandler.manager = mgr
        server = create_http_server(host="127.0.0.1", port=0)
        port = server.server_address[1]
        th = threading.Thread(target=server.serve_forever, daemon=True)
        th.start()
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/lens",
                data=json.dumps({"slug": "terms", "version": "v1", "lens": "skeleton"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(data["lens"], "skeleton")
            self.assertEqual(data["token_estimate"], 0)
            self.assertEqual(len(data["result"]["paragraphs"]), 5)

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/lenses?slug=terms&version=v1", timeout=5) as resp:
                cached_resp = json.loads(resp.read().decode("utf-8"))
            self.assertIn("voices", cached_resp["lenses"])
        finally:
            server.shutdown()
            server.server_close()
            StudioRequestHandler.manager = old_mgr

    def test_9_one_shot_bundle_prepares_all_five_lenses_in_one_call_and_caches(self) -> None:
        ws = self._workspace()
        bundle_reply = {
            "voices": GOOD_VOICES,
            "time": GOOD_TIME,
            "open_ends": GOOD_OPEN_ENDS,
            "slips": GOOD_SLIPS_CLEAN,
        }
        model = scripted_model(bundle_reply)
        mgr = StudioSessionManager(ws, llm_caller=model)
        mgr.create_piece("terms and conditions", slug="terms", text=TERMS_DRAFT)

        res1 = mgr.run_tracing_bundle("terms", version_id="v1")
        self.assertEqual(len(model.calls), 1)
        self.assertFalse(res1["cached"])
        self.assertEqual(set(res1["lenses"].keys()), set(LENS_IDS))
        self.assertEqual(len(res1["lenses"]["skeleton"]["paragraphs"]), 5)
        self.assertEqual(len(res1["lenses"]["voices"]["spans"]), 4)
        self.assertEqual(len(res1["lenses"]["time"]["spans"]), 5)

        # Second call hits disk cache with 0 LLM calls.
        res2 = mgr.run_tracing_bundle("terms", version_id="v1")
        self.assertEqual(len(model.calls), 1)
        self.assertTrue(res2["cached"])

        # HTTP /api/lenses/bundle endpoint check.
        old_mgr = StudioRequestHandler.manager
        StudioRequestHandler.manager = mgr
        server = create_http_server(host="127.0.0.1", port=0)
        port = server.server_address[1]
        th = threading.Thread(target=server.serve_forever, daemon=True)
        th.start()
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/lenses/bundle",
                data=json.dumps({"slug": "terms", "version": "v1"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(data["cached"])
            self.assertEqual(set(data["lenses"].keys()), set(LENS_IDS))
        finally:
            server.shutdown()
            server.server_close()
            StudioRequestHandler.manager = old_mgr


if __name__ == "__main__":
    unittest.main()
