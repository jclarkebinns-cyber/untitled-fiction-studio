"""Tracing-paper lenses: five off-by-default sheets laid straight over a draft.

AI for reportage, not taste.

Five lenses sit quietly at The Table, all off until the writer clicks one:
- skeleton   (code only, zero AI): dims middle sentences of each paragraph, keeping opening and closing
             sentences bright, with a quiet margin bar for each paragraph's share of the page.
- voices     (on-demand LLM + code checks): gentle metal washes over contiguous {start_quote, end_quote}
             stretches of person/address/quoted speech, plus soft two-ways hover notes.
- time       (on-demand LLM + code checks): base tense stays plain; brief looks back, tense shifts, and
             jumps ahead take gentle washes, plus soft two-ways hover notes.
- open_ends  (on-demand LLM + code checks): softly marks broken-off sentences and unanswered questions.
- slips      (on-demand LLM + code checks): quiet unless two literal facts clash (names, pronouns, dates,
             or timeline — never metaphor); softly links the two exact phrases on the page.

Every lens follows the four studio-voice rules:
1. Human proportions, not telemetry (everyday fractions, never % or raw tallies).
2. Speak about the page, not about the writer or yourself (no tutor voice, no fake-human pretence).
3. Name the shape, then stop (1-2 sentences, at most 50 words, zero advice or taste judgements).
4. Hold ambiguity lightly (plain two-ways hover notes, never errors).

This module is clean-room isolated: it sees only the draft text (and mechanical paragraph counts for
everyday fractions). It never sees the title, writer notes, the Drawer, or other versions.
"""

from __future__ import annotations

import re
from typing import Callable, Dict, List, Optional, Tuple

from .change_notes import _JUDGEMENT_RE, text_fingerprint
from .guardrails import (
    _ADVICE_RE,
    _GRADE_RE,
    _SEMINAR_RE,
    _first_hit,
    _outside_quotes,
    quoted_spans,
    split_sentences,
)
from .llm_providers import BYOKRequiredError, LLMConfig, LLMProviderError, call_llm_json
from .profiler import build_cold_profile, count_words

LENS_IDS = ("skeleton", "voices", "time", "open_ends", "slips")
LLM_LENS_IDS = ("voices", "time", "open_ends", "slips")

LENS_LABELS: Dict[str, str] = {
    "skeleton": "Skeleton",
    "voices": "Voices",
    "time": "Time",
    "open_ends": "Open ends",
    "slips": "Slips",
}

MAX_CAPTION_SENTENCES = 2
MAX_CAPTION_WORDS = 50
MAX_TWO_WAY_WORDS = 22
MAX_CLASH_NOTE_WORDS = 28

VALID_ROLES: Dict[str, Tuple[str, ...]] = {
    "voices": ("you", "I", "third", "quoted", "unaddressed"),
    "time": ("look_back", "shift", "jump_ahead"),
    "open_ends": ("breaks_off", "unanswered_question"),
}

_NUM_WORDS = {
    1: "One",
    2: "Two",
    3: "Three",
    4: "Four",
    5: "Five",
    6: "Six",
    7: "Seven",
    8: "Eight",
    9: "Nine",
    10: "Ten",
    11: "Eleven",
    12: "Twelve",
}

_ORD_WORDS = {
    1: "first",
    2: "second",
    3: "third",
    4: "fourth",
    5: "fifth",
    6: "sixth",
    7: "seventh",
    8: "eighth",
    9: "ninth",
    10: "tenth",
}

# ---------------------------------------------------------------------------
# Everyday human proportions (Rule 1: never % or raw telemetry)
# ---------------------------------------------------------------------------


def human_share(frac: float) -> str:
    if frac < 0.08:
        return "a small fraction"
    if frac < 0.12:
        return "less than a tenth"
    if frac < 0.15:
        return "about an eighth"
    if frac < 0.19:
        return "about a sixth"
    if frac < 0.23:
        return "about a fifth"
    if frac < 0.28:
        return "about a quarter"
    if frac < 0.36:
        return "about a third"
    if frac < 0.45:
        return "more than a third"
    if frac < 0.55:
        return "about half"
    if frac < 0.70:
        return "more than half"
    if frac < 0.85:
        return "most"
    return "nearly all"


def _ord_label(idx: int, total: int) -> str:
    if total > 2 and idx == total - 1:
        return "final"
    return _ORD_WORDS.get(idx + 1, f"paragraph {idx + 1}")


def _word_count(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9\u00c0-\u024f]+(?:['’\-][A-Za-z0-9\u00c0-\u024f]+)*", text or ""))


# ---------------------------------------------------------------------------
# Lens 1: Skeleton (pure code, zero AI)
# ---------------------------------------------------------------------------


def build_skeleton_lens(raw_text: str) -> dict:
    """Deterministic code-only Skeleton lens: paragraph shares + opening/closing sentence offsets."""
    text = raw_text or ""
    if not text.strip():
        raise ValueError("Manuscript is empty. Write or paste a draft at The Desk first.")

    profile = build_cold_profile("draft", "v001", text)
    paras = profile.paragraphs
    total_words = max(1, sum(p.word_count for p in paras))

    para_items: List[dict] = []
    shares: List[float] = []
    for idx, p in enumerate(paras, start=1):
        share = p.word_count / total_words
        shares.append(share)
        open_range = None
        close_range = None
        if p.sentences:
            s0 = p.sentences[0]
            open_range = {"start": s0.start_char, "end": s0.end_char}
            if len(p.sentences) > 1:
                s_last = p.sentences[-1]
                close_range = {"start": s_last.start_char, "end": s_last.end_char}
        para_items.append(
            {
                "paragraph_id": p.paragraph_id,
                "num": f"{idx:02d}",
                "start": p.start_char,
                "end": p.end_char,
                "share": round(share, 4),
                "share_label": human_share(share),
                "sentence_count": len(p.sentences),
                "open_range": open_range,
                "close_range": close_range,
            }
        )

    n = len(paras)
    n_label = _NUM_WORDS.get(n, str(n))
    if n == 0:
        caption = "No paragraphs found in this draft yet."
    elif n == 1:
        if len(paras[0].sentences) <= 1:
            caption = "One paragraph of a single sentence."
        else:
            caption = "One paragraph. Only its opening and closing line are lit below."
    elif n == 2:
        ratio = max(shares) / max(0.001, min(shares))
        if ratio < 1.35:
            caption = "Two paragraphs of roughly even length. Only the opening and closing line of each paragraph are lit below."
        else:
            max_i = 0 if shares[0] >= shares[1] else 1
            max_ord = "first" if max_i == 0 else "second"
            caption = (
                f"Two paragraphs; the {max_ord} holds {human_share(shares[max_i])} of the piece. "
                "Only the opening and closing line of each paragraph are lit below."
            )
    else:
        max_i = max(range(n), key=lambda i: shares[i])
        min_i = min(range(n), key=lambda i: shares[i])
        spread = shares[max_i] / max(0.001, shares[min_i])
        if spread < 1.35:
            caption = f"{n_label} paragraphs of roughly even length. Only the opening and closing line of each paragraph are lit below."
        else:
            min_ord = _ord_label(min_i, n)
            max_ord = _ord_label(max_i, n)
            min_clause = f"The {min_ord} is brief" if shares[min_i] < 0.14 else f"The {min_ord} is the shortest"
            max_clause = (
                f"the {max_ord} holds {human_share(shares[max_i])} of the piece"
                if max_ord.startswith("paragraph ")
                else f"the {max_ord} paragraph holds {human_share(shares[max_i])} of the piece"
            )
            caption = (
                f"{n_label} paragraphs. {min_clause}; {max_clause}. "
                "Only the opening and closing line of each paragraph are lit below."
            )

    return {
        "lens": "skeleton",
        "label": LENS_LABELS["skeleton"],
        "powered_by": "code",
        "caption": caption,
        "paragraphs": para_items,
        "spans": [],
        "two_ways": [],
        "clashes": [],
        "fingerprint": text_fingerprint(text),
        "stale": False,
        "checks": {
            "quotes_ok": True,
            "voice_ok": True,
            "length_ok": True,
            "retried": False,
            "dropped_spans": 0,
            "dropped_two_ways": 0,
            "dropped_clashes": 0,
            "notes": [],
        },
    }


# ---------------------------------------------------------------------------
# Exact-offset quote & {start_quote, end_quote} range resolution
# ---------------------------------------------------------------------------

_SMART_MAP = {
    "\u201c": '"',
    "\u201d": '"',
    "\u2018": "'",
    "\u2019": "'",
    "\u2014": "-",
    "\u2013": "-",
}


def _build_norm_index(raw_text: str) -> Tuple[str, List[int], List[int]]:
    """Normalises smart quotes, dashes, and whitespace while keeping exact raw char offsets."""
    chars: List[str] = []
    starts: List[int] = []
    ends: List[int] = []
    i = 0
    n = len(raw_text)
    while i < n:
        ch = raw_text[i]
        if ch.isspace():
            ws_start = i
            while i < n and raw_text[i].isspace():
                i += 1
            if chars:  # avoid leading space
                chars.append(" ")
                starts.append(ws_start)
                ends.append(i)
            continue
        if ch == "." and raw_text[i : i + 3] == "...":
            chars.append("…")
            starts.append(i)
            ends.append(i + 3)
            i += 3
            continue
        mapped = _SMART_MAP.get(ch, ch)
        chars.append(mapped)
        starts.append(i)
        ends.append(i + 1)
        i += 1
    if chars and chars[-1] == " ":
        chars.pop()
        starts.pop()
        ends.pop()
    return "".join(chars), starts, ends


def _norm_quote_str(quote: str) -> str:
    q = (quote or "").strip()
    for src, dst in _SMART_MAP.items():
        q = q.replace(src, dst)
    q = q.replace("...", "…")
    q = re.sub(r"\s+", " ", q)
    return q


def locate_quote(
    raw_text: str,
    quote: str,
    start_at: int = 0,
    _norm_cache: Optional[Tuple[str, List[int], List[int]]] = None,
) -> Optional[Tuple[int, int]]:
    """Returns exact (start_char, end_char) of `quote` in `raw_text`, or None if not verbatim."""
    q = (quote or "").strip()
    if not q or not raw_text:
        return None

    # 1. Exact raw substring match (from start_at, then fallback from 0).
    pos = raw_text.find(q, max(0, start_at))
    if pos < 0 and start_at > 0:
        pos = raw_text.find(q, 0)
    if pos >= 0:
        return pos, pos + len(q)

    # 2. Normalised quote/dash/whitespace/ellipsis match mapped back to raw offsets.
    norm_text, raw_starts, raw_ends = _norm_cache or _build_norm_index(raw_text)
    norm_q = _norm_quote_str(q)
    if not norm_q:
        return None

    norm_from = 0
    if start_at > 0 and raw_starts:
        for idx, rs in enumerate(raw_starts):
            if rs >= start_at:
                norm_from = idx
                break
        else:
            norm_from = len(norm_text)

    npos = norm_text.find(norm_q, norm_from)
    if npos < 0 and norm_from > 0:
        npos = norm_text.find(norm_q, 0)
    if npos < 0:
        # Case-insensitive fallback (still exact words & punctuation).
        low_text = norm_text.lower()
        low_q = norm_q.lower()
        npos = low_text.find(low_q, norm_from)
        if npos < 0 and norm_from > 0:
            npos = low_text.find(low_q, 0)
    if npos < 0:
        return None

    end_idx = npos + len(norm_q) - 1
    if end_idx >= len(raw_ends):
        return None
    return raw_starts[npos], raw_ends[end_idx]


def resolve_range(
    raw_text: str,
    start_quote: str,
    end_quote: Optional[str],
    cursor: int = 0,
    _norm_cache: Optional[Tuple[str, List[int], List[int]]] = None,
) -> Optional[Tuple[int, int]]:
    """Resolves a contiguous {start_quote, end_quote} stretch to exact raw (start, end) offsets."""
    cache = _norm_cache or _build_norm_index(raw_text)
    sq = (start_quote or "").strip()
    eq = (end_quote or "").strip()
    if not sq:
        return None

    start_hit = locate_quote(raw_text, sq, start_at=cursor, _norm_cache=cache)
    if start_hit is None:
        return None
    s0, s1 = start_hit
    if not eq or _norm_quote_str(eq).lower() == _norm_quote_str(sq).lower():
        return s0, s1

    end_hit = locate_quote(raw_text, eq, start_at=s0, _norm_cache=cache)
    if end_hit is None:
        return None
    e0, e1 = end_hit
    if e1 < s1 or e0 < s0:
        # Try finding end_quote strictly after s0 if fallback jumped earlier.
        strict_pos = raw_text.find(eq, s0)
        if strict_pos >= s0:
            return s0, strict_pos + len(eq)
        norm_text, raw_starts, raw_ends = cache
        norm_eq = _norm_quote_str(eq).lower()
        norm_from = next((i for i, rs in enumerate(raw_starts) if rs >= s0), len(norm_text))
        npos = norm_text.lower().find(norm_eq, norm_from)
        if npos < 0:
            return None
        e1_strict = raw_ends[npos + len(norm_eq) - 1]
        if e1_strict < s1:
            return None
        return s0, e1_strict
    return s0, e1


# ---------------------------------------------------------------------------
# Deterministic four-voice-rule & quote validator
# ---------------------------------------------------------------------------

_TELEMETRY_PATTERNS = [
    r"%",
    r"\b\d+(?:\.\d+)?\s*(?:percent|per\s+cent)\b",
    r"\b\d+\s+(?:you|i|he|she|we|they|words?|sentences?|paragraphs?|occurrences?|instances?|times|shifts?|questions?|clashes?)\b",
    r"\b\d+\s*[·/]\s*\d+\b",
]

_TUTOR_VOICE_PATTERNS = [
    r"\byou\s+(?:chose|choose|could|should|might|may\s+want|need|ought|must|have\s+used|used|wrote|made|left|shifted|switched)\b",
    r"\byour\s+(?:draft|piece|story|writing|prose|reader|choice|choices|sentence|paragraph|opening|ending)\b",
    r"\bconsider\s+(?:whether|how|if|\w+ing)\b",
]

_FAKE_HUMAN_PATTERNS = [
    r"\bi\s+(?:noticed|felt|feel|took|think|thought|found|came\s+away|sense|sensed|saw|see|wonder|believe|liked|loved|spotted|caught)\b",
    r"\bmy\s+(?:reading|impression|sense|take)\b",
]

_TASTE_PATTERNS = [
    r"\b(?:effective|effectively|ineffective|powerful|powerfully|drags|dragging|clich[eé]d?|haunting|engaging|compelling|emotional|emotionally|vivid|vividly|evocative|vulnerable|lyrical|poetic|resonant|masterful|clunky|awkward|overwritten|underwritten|flatly|strong|stronger|weak|weaker|works\s+well|good\s+effect|great\s+effect)\b",
    r"\bpacing\s+(?:issue|problem|drag|slow)\w*\b",
]

_TELEMETRY_RE = [re.compile(p, re.IGNORECASE) for p in _TELEMETRY_PATTERNS]
_TUTOR_RE = [re.compile(p, re.IGNORECASE) for p in _TUTOR_VOICE_PATTERNS]
_FAKE_HUMAN_RE = [re.compile(p, re.IGNORECASE) for p in _FAKE_HUMAN_PATTERNS]
_TASTE_RE = [re.compile(p, re.IGNORECASE) for p in _TASTE_PATTERNS]


def _voice_violations(sentence: str) -> List[Tuple[str, str]]:
    """Checks one sentence (outside quotes) against all four studio-voice rules."""
    own = _outside_quotes(sentence)
    hits: List[Tuple[str, str]] = []
    hit = _first_hit(_TELEMETRY_RE, own)
    if hit:
        hits.append(("telemetry", hit))
    hit = _first_hit(_TUTOR_RE, own)
    if hit:
        hits.append(("tutor_voice", hit))
    hit = _first_hit(_FAKE_HUMAN_RE, own)
    if hit:
        hits.append(("fake_human", hit))
    hit = (
        _first_hit(_ADVICE_RE, own)
        or _first_hit(_GRADE_RE, own)
        or _first_hit(_JUDGEMENT_RE, own)
        or _first_hit(_TASTE_RE, own)
    )
    if hit:
        hits.append(("taste_or_advice", hit))
    hit = _first_hit(_SEMINAR_RE, own)
    if hit:
        hits.append(("jargon", hit))
    return hits


def _voice_violation(sentence: str) -> Optional[Tuple[str, str]]:
    hits = _voice_violations(sentence)
    return hits[0] if hits else None


def _normalise_role(lens_id: str, raw_role: object) -> Optional[str]:
    allowed = VALID_ROLES.get(lens_id, ())
    if not allowed:
        return None
    r = str(raw_role or "").strip()
    if r in allowed:
        return r
    low = r.lower().replace("-", "_").replace(" ", "_")
    for a in allowed:
        if a.lower() == low:
            return a
    # Safe canonical aliases
    if lens_id == "voices":
        if low in ("first", "first_person", "1st", "speaker", "me"):
            return "I"
        if low in ("second", "second_person", "2nd"):
            return "you"
        if low in ("third_person", "3rd", "he", "she", "they", "we"):
            return "third"
        if low in ("speech", "dialogue", "quote", "direct_speech"):
            return "quoted"
        if low in ("none", "impersonal", "neutral", "plain"):
            return "unaddressed"
    if lens_id == "time":
        if low in ("lookback", "flashback", "brief_past", "past_look_back"):
            return "look_back"
        if low in ("tense_shift", "past_stretch", "stretch", "past", "present"):
            return "shift"
        if low in ("jump_forward", "flashforward", "future"):
            return "jump_ahead"
    if lens_id == "open_ends":
        if low in ("broken_off", "unfinished", "fragment", "cutoff", "trails_off"):
            return "breaks_off"
        if low in ("question", "open_question"):
            return "unanswered_question"
    return None


def parse_lens_response(lens_id: str, raw: Optional[dict]) -> Optional[dict]:
    """Parses raw JSON for one LLM lens into a normalised intermediate dict."""
    if not isinstance(raw, dict):
        return None
    # Allow either top-level fields OR nested under raw[lens_id]
    payload = raw.get(lens_id) if isinstance(raw.get(lens_id), dict) else raw
    caption_raw = payload.get("caption")
    if not isinstance(caption_raw, str):
        return None
    caption = re.sub(r"\s+", " ", caption_raw).strip()
    if not caption:
        return None

    out: dict = {
        "caption": caption,
        "spans": [],
        "two_ways": [],
        "clashes": [],
    }
    if lens_id == "time":
        bt = str(payload.get("base_tense") or "present").strip().lower()
        out["base_tense"] = bt if bt in ("present", "past", "mixed") else "present"

    if lens_id in ("voices", "time", "open_ends"):
        raw_spans = payload.get("spans")
        if isinstance(raw_spans, list):
            for item in raw_spans:
                if not isinstance(item, dict):
                    continue
                sq = str(item.get("start_quote") or item.get("quote") or "").strip()
                eq = str(item.get("end_quote") or sq).strip()
                role = _normalise_role(lens_id, item.get("role"))
                if sq and role:
                    out["spans"].append({"start_quote": sq, "end_quote": eq, "role": role})

    if lens_id in ("voices", "time"):
        raw_tw = payload.get("two_ways")
        if isinstance(raw_tw, list):
            for item in raw_tw:
                if not isinstance(item, dict):
                    continue
                q = str(item.get("quote") or item.get("start_quote") or "").strip()
                note = re.sub(r"\s+", " ", str(item.get("note") or "")).strip()
                if q and note:
                    out["two_ways"].append({"quote": q, "note": note})

    if lens_id == "slips":
        raw_clashes = payload.get("clashes")
        if isinstance(raw_clashes, list):
            for item in raw_clashes:
                if not isinstance(item, dict):
                    continue
                qa = str(item.get("quote_a") or "").strip()
                qb = str(item.get("quote_b") or "").strip()
                note = re.sub(r"\s+", " ", str(item.get("note") or "")).strip()
                if qa and qb:
                    out["clashes"].append({"quote_a": qa, "quote_b": qb, "note": note})

    return out


def check_lens_output(lens_id: str, parsed: dict, raw_text: str) -> List[dict]:
    """Deterministic check of caption, spans, two_ways, and clashes against draft + 4 voice rules."""
    violations: List[dict] = []
    cache = _build_norm_index(raw_text)

    caption = parsed.get("caption", "")
    sents = split_sentences(caption)
    if len(sents) > MAX_CAPTION_SENTENCES:
        violations.append({"where": "caption", "kind": "length", "detail": f"{len(sents)} sentences"})
    elif _word_count(caption) > MAX_CAPTION_WORDS:
        violations.append({"where": "caption", "kind": "length", "detail": f"{_word_count(caption)} words"})

    for sent in sents:
        for q in quoted_spans(sent):
            if locate_quote(raw_text, q, _norm_cache=cache) is None:
                violations.append({"where": "caption", "kind": "quotes", "detail": q})
        for vkind, vdetail in _voice_violations(sent):
            violations.append({"where": "caption", "kind": vkind, "detail": vdetail})

    cursor = 0
    for idx, sp in enumerate(parsed.get("spans") or []):
        hit = resolve_range(raw_text, sp["start_quote"], sp["end_quote"], cursor=cursor, _norm_cache=cache)
        if hit is None:
            violations.append(
                {
                    "where": f"spans[{idx}]",
                    "kind": "span_quote",
                    "detail": f'{sp["start_quote"]} .. {sp["end_quote"]}',
                }
            )
        else:
            cursor = hit[1]

    for idx, tw in enumerate(parsed.get("two_ways") or []):
        if locate_quote(raw_text, tw["quote"], _norm_cache=cache) is None:
            violations.append({"where": f"two_ways[{idx}]", "kind": "quotes", "detail": tw["quote"]})
        for vkind, vdetail in _voice_violations(tw["note"]):
            violations.append({"where": f"two_ways[{idx}].note", "kind": vkind, "detail": vdetail})
        if _word_count(tw["note"]) > MAX_TWO_WAY_WORDS:
            violations.append(
                {
                    "where": f"two_ways[{idx}].note",
                    "kind": "note_length",
                    "detail": f'{_word_count(tw["note"])} words',
                }
            )

    for idx, cl in enumerate(parsed.get("clashes") or []):
        ha = locate_quote(raw_text, cl["quote_a"], _norm_cache=cache)
        hb = locate_quote(raw_text, cl["quote_b"], _norm_cache=cache)
        if ha is None:
            violations.append({"where": f"clashes[{idx}].quote_a", "kind": "quotes", "detail": cl["quote_a"]})
        if hb is None:
            violations.append({"where": f"clashes[{idx}].quote_b", "kind": "quotes", "detail": cl["quote_b"]})
        if cl.get("note"):
            for vkind, vdetail in _voice_violations(cl["note"]):
                violations.append({"where": f"clashes[{idx}].note", "kind": vkind, "detail": vdetail})
            if _word_count(cl["note"]) > MAX_CLASH_NOTE_WORDS:
                violations.append(
                    {
                        "where": f"clashes[{idx}].note",
                        "kind": "note_length",
                        "detail": f'{_word_count(cl["note"])} words',
                    }
                )

    return violations


def format_lens_feedback(violations: List[dict]) -> str:
    lines: List[str] = []
    for v in violations:
        kind = v["kind"]
        detail = v["detail"]
        where = v["where"]
        if kind == "quotes":
            lines.append(f'- In {where}, "{detail}" does not appear verbatim in the draft. Copy the exact words from the draft.')
        elif kind == "span_quote":
            lines.append(f'- In {where}, the start/end range ({detail}) could not be matched in order in the draft. Use exact verbatim phrases from the draft with end_quote at or after start_quote.')
        elif kind == "telemetry":
            lines.append(f'- In {where}, "{detail}" uses raw telemetry or a percentage. Use everyday fractions ("about a quarter", "more than a third") instead.')
        elif kind == "tutor_voice":
            lines.append(f'- In {where}, "{detail}" speaks to the writer. Speak about the page instead ("The piece...", "Told in...").')
        elif kind == "fake_human":
            lines.append(f'- In {where}, "{detail}" pretends to be a human reader ("I noticed/felt..."). Speak plainly about the page.')
        elif kind == "taste_or_advice":
            lines.append(f'- In {where}, "{detail}" judges the prose or gives advice. Name only what is on the page, then stop.')
        elif kind == "jargon":
            lines.append(f'- In {where}, "{detail}" is literary-seminar jargon. Use plain everyday English.')
        elif kind == "length":
            lines.append(f"- Caption is too long ({detail}); keep it to 1 or 2 sentences and at most {MAX_CAPTION_WORDS} words.")
        elif kind == "note_length":
            lines.append(f"- Note in {where} is too long ({detail}); keep hover notes to one crisp line.")
    return "\n".join(lines)


def salvage_and_resolve_lens(lens_id: str, parsed: dict, raw_text: str) -> dict:
    """Resolves every verified span to raw {start, end} offsets and drops (never rewrites) failing items."""
    cache = _build_norm_index(raw_text)

    # 1. Caption salvage: drop offending sentences, trim to MAX_CAPTION_SENTENCES / MAX_CAPTION_WORDS.
    kept_sents: List[str] = []
    removed_quote_sents = 0
    removed_voice_sents = 0
    for sent in split_sentences(parsed.get("caption", "")):
        bad_q = any(locate_quote(raw_text, q, _norm_cache=cache) is None for q in quoted_spans(sent))
        bad_v = _voice_violation(sent) is not None
        if bad_q:
            removed_quote_sents += 1
        if bad_v:
            removed_voice_sents += 1
        if not bad_q and not bad_v:
            kept_sents.append(sent)

    trimmed = 0
    if len(kept_sents) > MAX_CAPTION_SENTENCES:
        trimmed += len(kept_sents) - MAX_CAPTION_SENTENCES
        kept_sents = kept_sents[:MAX_CAPTION_SENTENCES]
    while len(kept_sents) > 1 and _word_count(" ".join(kept_sents)) > MAX_CAPTION_WORDS:
        kept_sents = kept_sents[:-1]
        trimmed += 1

    caption = " ".join(kept_sents).strip()
    if not caption:
        if lens_id == "slips":
            caption = "No literal clashes stand out in names, pronouns, or timeline."
        elif lens_id == "open_ends":
            caption = "Every sentence closes. Nothing is left open."

    # 2. Resolve contiguous {start_quote, end_quote} spans.
    resolved_spans: List[dict] = []
    dropped_spans = 0
    cursor = 0
    for sp in parsed.get("spans") or []:
        hit = resolve_range(raw_text, sp["start_quote"], sp["end_quote"], cursor=cursor, _norm_cache=cache)
        if hit is None:
            dropped_spans += 1
            continue
        start_c, end_c = hit
        cursor = end_c
        resolved_spans.append(
            {
                "start_quote": sp["start_quote"],
                "end_quote": sp["end_quote"],
                "role": sp["role"],
                "start": start_c,
                "end": end_c,
            }
        )

    # 3. Resolve two_ways.
    resolved_two_ways: List[dict] = []
    dropped_two_ways = 0
    for tw in parsed.get("two_ways") or []:
        hit = locate_quote(raw_text, tw["quote"], _norm_cache=cache)
        if hit is None or _voice_violation(tw["note"]) is not None:
            dropped_two_ways += 1
            continue
        resolved_two_ways.append(
            {
                "quote": tw["quote"],
                "note": tw["note"],
                "start": hit[0],
                "end": hit[1],
            }
        )

    # 4. Resolve clashes (Slips).
    resolved_clashes: List[dict] = []
    dropped_clashes = 0
    for cl in parsed.get("clashes") or []:
        ha = locate_quote(raw_text, cl["quote_a"], _norm_cache=cache)
        hb = locate_quote(raw_text, cl["quote_b"], start_at=(ha[1] if ha else 0), _norm_cache=cache)
        note_ok = not cl.get("note") or _voice_violation(cl["note"]) is None
        if ha is None or hb is None or not note_ok:
            dropped_clashes += 1
            continue
        resolved_clashes.append(
            {
                "quote_a": cl["quote_a"],
                "quote_b": cl["quote_b"],
                "start_a": ha[0],
                "end_a": ha[1],
                "start_b": hb[0],
                "end_b": hb[1],
                "note": cl.get("note", ""),
            }
        )

    notes: List[str] = []
    if removed_quote_sents:
        notes.append(f"{removed_quote_sents} caption sentence{'s' if removed_quote_sents != 1 else ''} removed: quote not found verbatim.")
    if removed_voice_sents:
        notes.append(f"{removed_voice_sents} caption sentence{'s' if removed_voice_sents != 1 else ''} removed: broke studio voice rules.")
    if trimmed:
        notes.append("Caption trimmed to stay brief.")
    if dropped_spans:
        notes.append(f"{dropped_spans} unverified span{'s' if dropped_spans != 1 else ''} left unlit.")
    if dropped_two_ways:
        notes.append(f"{dropped_two_ways} unverified two-way note{'s' if dropped_two_ways != 1 else ''} omitted.")
    if dropped_clashes:
        notes.append(f"{dropped_clashes} unverified slip pair{'s' if dropped_clashes != 1 else ''} omitted.")

    result = {
        "lens": lens_id,
        "label": LENS_LABELS[lens_id],
        "powered_by": "llm",
        "caption": caption,
        "spans": resolved_spans,
        "two_ways": resolved_two_ways,
        "clashes": resolved_clashes,
        "fingerprint": text_fingerprint(raw_text),
        "stale": False,
        "checks": {
            "quotes_ok": removed_quote_sents == 0 and dropped_spans == 0 and dropped_two_ways == 0 and dropped_clashes == 0,
            "voice_ok": removed_voice_sents == 0,
            "length_ok": trimmed == 0,
            "retried": False,
            "dropped_spans": dropped_spans,
            "dropped_two_ways": dropped_two_ways,
            "dropped_clashes": dropped_clashes,
            "notes": notes,
        },
    }
    if lens_id == "time":
        result["base_tense"] = parsed.get("base_tense", "present")
    return result


# ---------------------------------------------------------------------------
# Clean-room LLM prompts (per lens, on demand, {start_quote, end_quote} ranges)
# ---------------------------------------------------------------------------

TRACING_LENS_SYSTEM_PROMPT = """You are a quiet reportage reader for one fiction writer.

Your job is to fill in one tracing-paper lens for a single draft. You have no title and no background, only the text below. You never judge the writing, never say what the piece means or what its heart is, never guess a character's motives, and never write, rewrite, or suggest wording.

FOUR STUDIO-VOICE RULES (apply to every caption and note):
1. Human proportions, not telemetry. Use everyday fractions ("more than a third", "about a quarter", "just over two-thirds", "brief"), never percentages (like "38%") and never raw tally counts (like "25 you" or "49 words").
2. Speak about the page, not about the writer or yourself. Write "The piece addresses...", "Told in the present...", "One sentence breaks off...". Never write "You chose...", "Consider whether...", "I noticed...", or "I felt...".
3. Name the shape, then stop. One or two unhurried sentences per caption (at most 50 words). Zero advice, zero praise, zero grading words (never "effective", "powerful", "drags", "cliché", "haunting", "engaging", "compelling", "emotional", "vivid", "strong", "weak", or "works"). Zero literary jargon.
4. Hold ambiguity lightly. Where a phrase or sentence genuinely reads two ways, put it in `two_ways` with one plain 6-to-18-word note stating both readings (for example: "Reads either as past or as outside time.").

CONTIGUOUS RANGE & QUOTING RULES:
- Every `start_quote`, `end_quote`, `quote`, `quote_a`, `quote_b`, and any words inside double quotes in a caption MUST appear verbatim in the draft (exact spelling, case, and punctuation).
- To highlight a contiguous stretch across one or more sentences, set `start_quote` to 2 to 10 exact words at the START of that stretch and `end_quote` to 2 to 10 exact words at the END of that stretch (the studio tints everything continuously from `start_quote` through `end_quote`).
- For a single short phrase or sentence, set `end_quote` equal to `start_quote`.
- Use UK English spelling.
- Return ONLY one valid JSON object matching the requested schema."""


_LENS_INSTRUCTIONS: Dict[str, str] = {
    "voices": """LENS: Voices
Report who speaks, who is addressed, where grammatical person shifts (`you` / `I` / `third` / `quoted` speech / `unaddressed` stretches with none), whether anyone is named, and whether anyone is quoted in direct speech.

- `spans`: contiguous stretches in page order covering each voice/person stretch. Use `role` from `"you"`, `"I"`, `"third"`, `"quoted"`, `"unaddressed"`. For multi-sentence stretches in one voice, give one span with `start_quote` at the start of the stretch and `end_quote` at the end of the stretch so the whole stretch tints continuously. Leave `unaddressed` stretches out or mark them `"unaddressed"` (they stay plain on the page).
- `two_ways`: any pronoun or address whose target genuinely reads two ways (empty list if none).

Return ONLY valid JSON:
{
  "caption": "...",
  "spans": [{"start_quote": "...", "end_quote": "...", "role": "you|I|third|quoted|unaddressed"}],
  "two_ways": [{"quote": "...", "note": "..."}]
}""",
    "time": """LENS: Time
Report the base tense of the telling, any brief looks back or jumps ahead, any longer stretch in another tense (with its everyday share of the piece), and where the piece returns.

- `base_tense`: `"present"`, `"past"`, or `"mixed"`.
- `spans`: ONLY the stretches or phrases that step away from the base tense — base-tense prose stays plain. Use `role`:
  - `"look_back"`: a brief look back to earlier time (e.g. a phrase or clause).
  - `"shift"`: a longer stretch or clear shift into another tense (use `start_quote` at the start and `end_quote` at the end so the whole stretch tints continuously).
  - `"jump_ahead"`: a look forward in time.
- `two_ways`: any sentence or phrase whose tense genuinely reads two ways (empty list if none).

Return ONLY valid JSON:
{
  "caption": "...",
  "base_tense": "present|past|mixed",
  "spans": [{"start_quote": "...", "end_quote": "...", "role": "look_back|shift|jump_ahead"}],
  "two_ways": [{"quote": "...", "note": "..."}]
}""",
    "open_ends": """LENS: Open ends
Report any sentence that breaks off unfinished, and any question that receives no answer after it (also note whether question marks appear).
If every sentence closes and nothing is left open, set `caption` to `"Every sentence closes. Nothing is left open."` and `spans` to `[]`.

- `spans`: exact broken-off sentences or unanswered questions, with `role` set to `"breaks_off"` or `"unanswered_question"`. Set `start_quote` and `end_quote` to the exact sentence/fragment (equal if short).

Return ONLY valid JSON:
{
  "caption": "...",
  "spans": [{"start_quote": "...", "end_quote": "...", "role": "breaks_off|unanswered_question"}]
}""",
    "slips": """LENS: Slips
Report ONLY literal factual clashes stated on the page — a character's name, pronoun/gender, age, object, or literal timeline directly contradicting an earlier literal statement.
NEVER treat metaphor, figurative transformation (such as clay turning to stone), irony, or deliberate ambiguity as a slip.
If no literal clash stands out, set `caption` to `"No literal clashes stand out in names, pronouns, or timeline."` and `clashes` to `[]`.

- `clashes`: each pair has `quote_a` (the first literal phrase), `quote_b` (the clashing literal phrase), and a crisp `note` naming the two phrases neutrally without advice or judgement.

Return ONLY valid JSON:
{
  "caption": "...",
  "clashes": [{"quote_a": "...", "quote_b": "...", "note": "..."}]
}""",
}


def _mechanical_proportions_block(raw_text: str) -> str:
    """Plain paragraph proportions so the LLM can use accurate everyday fractions without guessing."""
    profile = build_cold_profile("draft", "v001", raw_text)
    total = max(1, profile.total_words)
    n = len(profile.paragraphs)
    parts = [f"Total length: {total} words across {n} paragraph{'s' if n != 1 else ''}."]
    for idx, p in enumerate(profile.paragraphs, start=1):
        share = p.word_count / total
        parts.append(f"Paragraph {idx}: {p.word_count} words ({human_share(share)} of the piece).")
    parts.append("Use these only to choose accurate everyday fractions in your caption; never print numbers of words or percentages.")
    return "\n".join(parts)


def build_lens_user_prompt(lens_id: str, raw_text: str, feedback: Optional[str] = None) -> str:
    if lens_id not in _LENS_INSTRUCTIONS:
        raise ValueError(f"Unknown LLM lens: {lens_id}")
    prompt = (
        _LENS_INSTRUCTIONS[lens_id]
        + "\n\nMECHANICAL PROPORTIONS (for your own reference only — never print raw numbers or %)\n"
        + _mechanical_proportions_block(raw_text)
        + "\n\nTHE DRAFT\n\n"
        + raw_text.strip()
        + "\n\nEND OF DRAFT\n\nRead it through to the end, then reply as JSON."
    )
    if feedback:
        prompt += (
            "\n\nYour previous reply broke the rules in these places. Write the whole JSON again and put each one right. "
            "Do not invent anything new.\n" + feedback
        )
    return prompt


def run_tracing_lens(
    lens_id: str,
    raw_text: str,
    llm_config: Optional[LLMConfig] = None,
    llm_caller: Optional[Callable[[str, str], Optional[dict]]] = None,
) -> Tuple[dict, int]:
    """Runs one tracing-paper lens. Skeleton is pure code; the other four call the LLM on demand with checks."""
    if lens_id not in LENS_IDS:
        raise ValueError(f"Unknown tracing-paper lens '{lens_id}'. Expected one of: {', '.join(LENS_IDS)}.")
    if not (raw_text or "").strip():
        raise ValueError("Manuscript is empty. Write or paste a draft at The Desk first.")

    if lens_id == "skeleton":
        return build_skeleton_lens(raw_text), 0

    def call(user_prompt: str) -> Optional[dict]:
        return call_llm_json(
            TRACING_LENS_SYSTEM_PROMPT,
            user_prompt,
            config=llm_config,
            custom_caller=llm_caller,
            task_tier="fast",
            raise_on_error=True,
        )

    user_prompt = build_lens_user_prompt(lens_id, raw_text)
    tokens = max(1, count_words(TRACING_LENS_SYSTEM_PROMPT + " " + user_prompt) * 4 // 3)

    raw = call(user_prompt)
    if not raw:
        raise BYOKRequiredError(
            "Connect an API key (Gemini, Anthropic, OpenAI) or select Local Ollama in the key menu to lay this lens."
        )
    parsed = parse_lens_response(lens_id, raw)
    if parsed is None:
        raise LLMProviderError(f"The reply for the {LENS_LABELS[lens_id]} lens did not match the expected format.")

    violations = check_lens_output(lens_id, parsed, raw_text)
    retried = False
    if violations:
        retried = True
        retry_prompt = build_lens_user_prompt(lens_id, raw_text, feedback=format_lens_feedback(violations))
        tokens += max(1, count_words(TRACING_LENS_SYSTEM_PROMPT + " " + retry_prompt) * 4 // 3)
        try:
            second_raw = call(retry_prompt)
            second_parsed = parse_lens_response(lens_id, second_raw)
        except (LLMProviderError, BYOKRequiredError):
            second_parsed = None
        if second_parsed is not None:
            parsed = second_parsed

    result = salvage_and_resolve_lens(lens_id, parsed, raw_text)
    result["checks"]["retried"] = retried
    return result, tokens


# ---------------------------------------------------------------------------
# 1-shot bundled pass: prepare all four LLM tracing sheets in a single call
# ---------------------------------------------------------------------------

TRACING_BUNDLE_SYSTEM_PROMPT = """You are a quiet reportage reader for one fiction writer.

Your job is to fill in four fixed tracing-paper lenses (`voices`, `time`, `open_ends`, `slips`) for a single draft in ONE JSON object. You have no title and no background, only the text below. You never judge the writing, never say what the piece means or what its heart is, never guess a character's motives, and never write, rewrite, or suggest wording.

FOUR STUDIO-VOICE RULES (apply to every caption and note):
1. Human proportions, not telemetry. Use everyday fractions ("more than a third", "about a quarter", "just over two-thirds", "brief"), never percentages (like "38%") and never raw tally counts (like "25 you" or "49 words").
2. Speak about the page, not about the writer or yourself. Write "The piece addresses...", "Told in the present...", "One sentence breaks off...". Never write "You chose...", "Consider whether...", "I noticed...", or "I felt...".
3. Name the shape, then stop. One or two unhurried sentences per caption (at most 50 words). Zero advice, zero praise, zero grading words (never "effective", "powerful", "drags", "cliché", "haunting", "engaging", "compelling", "emotional", "vivid", "strong", "weak", or "works"). Zero literary jargon.
4. Hold ambiguity lightly. Where a phrase or sentence genuinely reads two ways, put it in `two_ways` with one plain 6-to-18-word note stating both readings (for example: "Reads either as past or as outside time.").

CONTIGUOUS RANGE & QUOTING RULES:
- Every `start_quote`, `end_quote`, `quote`, `quote_a`, `quote_b`, and any words inside double quotes in a caption MUST appear verbatim in the draft (exact spelling, case, and punctuation).
- To highlight a contiguous stretch across one or more sentences, set `start_quote` to 2 to 10 exact words at the START of that stretch and `end_quote` to 2 to 10 exact words at the END of that stretch (the studio tints everything continuously from `start_quote` through `end_quote`).
- For a single short phrase or sentence, set `end_quote` equal to `start_quote`.
- Use UK English spelling.
- Return ONLY one valid JSON object with top-level keys `voices`, `time`, `open_ends`, and `slips`."""


def build_bundle_user_prompt(raw_text: str, feedback: Optional[str] = None) -> str:
    prompt = (
        "Fill in all four tracing-paper lenses:\n\n"
        "1. voices: report who speaks, who is addressed, where person shifts (`you`, `I`, `third`, `quoted`, `unaddressed`), "
        "whether anyone is named, and whether anyone is quoted in direct speech. Give contiguous `{start_quote, end_quote, role}` "
        "stretches in page order and any genuine `two_ways`.\n"
        "2. time: report the `base_tense` (`present`, `past`, or `mixed`), brief looks back (`look_back`), longer tense shifts (`shift`), "
        "or jumps ahead (`jump_ahead`) as `{start_quote, end_quote, role}` stretches (base tense stays plain), plus any genuine `two_ways`.\n"
        "3. open_ends: report any broken-off sentence (`breaks_off`) or unanswered question (`unanswered_question`) and note whether question marks appear. "
        'If every sentence closes, set caption to "Every sentence closes. Nothing is left open." and spans to [].\n'
        "4. slips: report ONLY literal factual clashes stated on the page (names, pronouns, ages, objects, timeline — NEVER metaphor or figurative change). "
        'If none stand out, set caption to "No literal clashes stand out in names, pronouns, or timeline." and clashes to [].\n\n'
        "Return ONLY valid JSON matching this exact shape:\n"
        "{\n"
        '  "voices": {\n'
        '    "caption": "...",\n'
        '    "spans": [{"start_quote": "...", "end_quote": "...", "role": "you|I|third|quoted|unaddressed"}],\n'
        '    "two_ways": [{"quote": "...", "note": "..."}]\n'
        "  },\n"
        '  "time": {\n'
        '    "caption": "...",\n'
        '    "base_tense": "present|past|mixed",\n'
        '    "spans": [{"start_quote": "...", "end_quote": "...", "role": "look_back|shift|jump_ahead"}],\n'
        '    "two_ways": [{"quote": "...", "note": "..."}]\n'
        "  },\n"
        '  "open_ends": {\n'
        '    "caption": "...",\n'
        '    "spans": [{"start_quote": "...", "end_quote": "...", "role": "breaks_off|unanswered_question"}]\n'
        "  },\n"
        '  "slips": {\n'
        '    "caption": "...",\n'
        '    "clashes": [{"quote_a": "...", "quote_b": "...", "note": "..."}]\n'
        "  }\n"
        "}\n\n"
        "MECHANICAL PROPORTIONS (for your own reference only — never print raw numbers or %)\n"
        + _mechanical_proportions_block(raw_text)
        + "\n\nTHE DRAFT\n\n"
        + raw_text.strip()
        + "\n\nEND OF DRAFT\n\nRead it through to the end, then reply as JSON."
    )
    if feedback:
        prompt += (
            "\n\nYour previous reply broke the rules in these places. Write the whole JSON again and put each one right. "
            "Do not invent anything new.\n" + feedback
        )
    return prompt


def _fallback_empty_parsed(lens_id: str) -> dict:
    if lens_id == "slips":
        return {"caption": "No literal clashes stand out in names, pronouns, or timeline.", "spans": [], "two_ways": [], "clashes": []}
    if lens_id == "open_ends":
        return {"caption": "Every sentence closes. Nothing is left open.", "spans": [], "two_ways": [], "clashes": []}
    out = {"caption": "", "spans": [], "two_ways": [], "clashes": []}
    if lens_id == "time":
        out["base_tense"] = "present"
    return out


def run_tracing_bundle(
    raw_text: str,
    llm_config: Optional[LLMConfig] = None,
    llm_caller: Optional[Callable[[str, str], Optional[dict]]] = None,
) -> Tuple[Dict[str, dict], int]:
    """Prepares all five tracing-paper lenses in ONE LLM call (plus pure-code Skeleton), with 1 corrective retry."""
    if not (raw_text or "").strip():
        raise ValueError("Manuscript is empty. Write or paste a draft at The Desk first.")

    skeleton = build_skeleton_lens(raw_text)

    def call(user_prompt: str) -> Optional[dict]:
        return call_llm_json(
            TRACING_BUNDLE_SYSTEM_PROMPT,
            user_prompt,
            config=llm_config,
            custom_caller=llm_caller,
            task_tier="fast",
            raise_on_error=True,
        )

    user_prompt = build_bundle_user_prompt(raw_text)
    tokens = max(1, count_words(TRACING_BUNDLE_SYSTEM_PROMPT + " " + user_prompt) * 4 // 3)

    raw = call(user_prompt)
    if not raw:
        raise BYOKRequiredError(
            "Connect an API key (Gemini, Anthropic, OpenAI) or select Local Ollama in the key menu to prepare the tracing-paper sheets."
        )

    parsed_map: Dict[str, dict] = {}
    feedback_parts: List[str] = []
    for lid in LLM_LENS_IDS:
        sub = raw.get(lid) if isinstance(raw, dict) else None
        p = parse_lens_response(lid, sub) if isinstance(sub, dict) else None
        if p is None:
            feedback_parts.append(f"- Missing or malformed `{lid}` object in JSON.")
        else:
            parsed_map[lid] = p
            viols = check_lens_output(lid, p, raw_text)
            if viols:
                feedback_parts.append(f"[{lid}]\n" + format_lens_feedback(viols))

    retried = False
    if feedback_parts:
        retried = True
        retry_prompt = build_bundle_user_prompt(raw_text, feedback="\n".join(feedback_parts))
        tokens += max(1, count_words(TRACING_BUNDLE_SYSTEM_PROMPT + " " + retry_prompt) * 4 // 3)
        try:
            second_raw = call(retry_prompt)
        except (LLMProviderError, BYOKRequiredError):
            second_raw = None
        if isinstance(second_raw, dict):
            for lid in LLM_LENS_IDS:
                sub = second_raw.get(lid)
                p2 = parse_lens_response(lid, sub) if isinstance(sub, dict) else None
                if p2 is not None:
                    parsed_map[lid] = p2

    out: Dict[str, dict] = {"skeleton": skeleton}
    for lid in LLM_LENS_IDS:
        p = parsed_map.get(lid) or _fallback_empty_parsed(lid)
        res = salvage_and_resolve_lens(lid, p, raw_text)
        res["checks"]["retried"] = retried
        out[lid] = res
    return out, tokens
