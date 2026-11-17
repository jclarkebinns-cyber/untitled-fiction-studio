"""What changed between two versions: code finds the changes, the model writes a short account.

The writer freezes versions as they go. Code works out exactly which sentences were cut, added or reworded,
and the screen marks them in the text. The model's only job is a soft write-up: three or four plain sentences
on what is different, with no view on whether it is better. The writer makes up their own mind.

No model is called when there is nothing worth writing up:

- first_version:  there is no earlier version to compare with.
- no_change:      the two versions are the same.
- small_change:   fewer than 15 words changed and no sentence was cut (the marks in the text say it all).

Otherwise the status is `written`. Light checks run in code on what the model returns:

1. Quotes are honest:    every quoted phrase must really be in one of the two versions.
2. No judgement:         nothing that grades the writing, advises the writer, or calls a change better or worse.
3. Short:                four sentences and 80 words at most.

A failed check triggers one corrective re-read. A sentence that still fails is removed (never rewritten) and
the removal is reported in `checks`.

This module is clean-room isolated: it sees only the two versions and the code-made diff, never writer notes or the Drawer.
"""

from __future__ import annotations
import hashlib
import re
from typing import Callable, Dict, List, Optional, Tuple

from .guardrails import (
    _ADVICE_RE,
    _GRADE_RE,
    _first_hit,
    _norm_for_match,
    _outside_quotes,
    find_in_draft,
    quoted_spans,
    split_sentences,
)
from .llm_providers import BYOKRequiredError, LLMConfig, LLMProviderError, call_llm_json
from .models import DiffProfile

KIND = "changes"
MAX_SENTENCES = 4
MAX_WORDS = 80
SMALL_CHANGE_WORDS = 15
MAX_LISTED_CHANGES = 40
MAX_EXCERPT_WORDS = 60

CHANGE_WRITER_SYSTEM_PROMPT = """You compare two versions of one writer's piece of fiction and say what is different. Nothing else.

The writer already sees every change marked in the text, so they do not need a list. They want a short, plain account of what is different between the two versions, so they can make up their own mind about it. You never judge the changes, and you never write, rewrite or suggest wording.

RULES

1. Say what changed, not what it means. Report what was added, cut, moved or reworded, and where. Do not say what a change does to the piece, what it suggests, or why the writer made it.
2. Never judge. Do not say a change is better or worse, clearer, tighter, stronger or weaker, and do not say what works. Do not advise: nothing about what should, could or might change next.
3. Whole first. Read both versions to the end before you write. Start with the biggest difference. If a passage was cut in one place and appears in another, call it moved.
4. Little is the point. Three or four sentences, 80 words at most. Changes of a word or two can be covered together in a few words, or left out.
5. Plain words. Write for someone with no training in literary criticism.
6. Point at the page. When you name a place, quote two to eight words from either version inside double quotation marks, exactly as written. Never put words in double quotation marks that are not in one of the two versions.
7. UK spelling. Call the versions by the names you are given.

Return one JSON object and nothing else, in exactly this shape:
{
  "what_changed": "..."
}"""


def is_change_note(lean: object) -> bool:
    """True for a record made by this module. Readings saved by the earlier cold reader have no `kind`."""
    return isinstance(lean, dict) and lean.get("kind") == KIND


def text_fingerprint(text: Optional[str]) -> str:
    """A short fingerprint of a version's text, ignoring spacing, so a stale write-up can be told from a current one."""
    normalised = re.sub(r"\s+", " ", (text or "")).strip()
    return hashlib.sha256(normalised.encode("utf-8")).hexdigest()[:16]


def _word_count(text: str) -> int:
    return len((text or "").split())


def _clip(text: str) -> str:
    words = (text or "").split()
    if len(words) <= MAX_EXCERPT_WORDS:
        return " ".join(words)
    return " ".join(words[:MAX_EXCERPT_WORDS]) + " [...]"


def change_counts(diff: DiffProfile) -> Dict[str, int]:
    """Plain counts, made by code, for the screen."""
    cut = sum(1 for h in diff.hunks if h.change_type == "CUT")
    added = sum(1 for h in diff.hunks if h.change_type == "ADDED")
    reworded = sum(1 for h in diff.hunks if h.change_type == "MODIFIED")
    return {
        "places": len(diff.hunks),
        "cut": cut,
        "added": added,
        "reworded": reworded,
        "changed_words": int(diff.changed_word_count),
    }


def status_without_model(prev_version: Optional[str], prev_text: Optional[str], curr_text: str, diff: DiffProfile) -> Optional[str]:
    """Returns the status when no write-up is needed, or None when the model should write one."""
    if not prev_version or prev_text is None:
        return "first_version"
    if text_fingerprint(prev_text) == text_fingerprint(curr_text) or not diff.hunks:
        return "no_change"
    if diff.changed_word_count < SMALL_CHANGE_WORDS and diff.deleted_sentences_count == 0:
        return "small_change"
    return None


def build_change_user_prompt(
    from_label: str,
    to_label: str,
    prev_text: str,
    curr_text: str,
    diff: DiffProfile,
    feedback: Optional[str] = None,
) -> str:
    """Both versions in full, then the changes code found (so the model does not have to hunt for them)."""
    lines: List[str] = []
    for hunk in diff.hunks[:MAX_LISTED_CHANGES]:
        if hunk.change_type == "CUT":
            lines.append(f"- CUT from {from_label}: {_clip(hunk.prev_excerpt)}")
        elif hunk.change_type == "ADDED":
            lines.append(f"- ADDED in {to_label}: {_clip(hunk.curr_excerpt)}")
        else:
            lines.append(f"- REWORDED: {from_label} had: {_clip(hunk.prev_excerpt)} || {to_label} has: {_clip(hunk.curr_excerpt)}")
    if len(diff.hunks) > MAX_LISTED_CHANGES:
        lines.append(f"- (and {len(diff.hunks) - MAX_LISTED_CHANGES} more further down the page)")

    prompt = (
        f"EARLIER VERSION ({from_label})\n\n{prev_text.strip()}\n\nEND OF EARLIER VERSION\n\n"
        f"LATER VERSION ({to_label})\n\n{curr_text.strip()}\n\nEND OF LATER VERSION\n\n"
        "Changes found by code, in page order (for your own use; the writer already sees these marked):\n"
        + "\n".join(lines)
        + "\n\nRead both versions through to the end, then reply as JSON."
    )
    if feedback:
        prompt += (
            "\n\nYour previous reply broke the rules in these places. Write the whole reply again and put each one right. "
            "Do not add anything new to make up for what you remove.\n" + feedback
        )
    return prompt


# A change write-up has one extra way to go wrong: calling the later version better or worse.
_JUDGEMENT_PATTERNS = [
    r"\b(?:better|worse|improved?|improves|improving|improvement|stronger|weaker|tighter|sharper|cleaner|clearer|smoother|crisper|punchier)\b",
    r"\bmore\s+(?:effective|powerful|vivid|polished|engaging|compelling|natural|elegant)(?:ly)?\b",
    r"\bless\s+(?:effective|clunky|awkward|wordy|clumsy)\b",
    r"\b(?:strengthens?|weakens?|sharpens?|tightens?|enhances?|enriches|elevates?)\b",
]
_JUDGEMENT_RE = [re.compile(p, re.IGNORECASE) for p in _JUDGEMENT_PATTERNS]


def parse_change_response(raw: Optional[dict]) -> Optional[str]:
    if not isinstance(raw, dict):
        return None
    value = raw.get("what_changed")
    if isinstance(value, list):
        value = " ".join(str(v) for v in value)
    if not isinstance(value, str):
        return None
    text = re.sub(r"\s+", " ", value).strip()
    return text or None


def _sentence_violations(sentence: str, norm_both: str) -> List[Tuple[str, str]]:
    found: List[Tuple[str, str]] = []
    for span in quoted_spans(sentence):
        if find_in_draft(span, norm_both) < 0:
            found.append(("quotes", span))
    own = _outside_quotes(sentence)
    hit = _first_hit(_ADVICE_RE, own) or _first_hit(_GRADE_RE, own) or _first_hit(_JUDGEMENT_RE, own)
    if hit is not None:
        found.append(("judgement", hit))
    return found


def check_change_note(text: str, prev_text: str, curr_text: str) -> List[dict]:
    """Runs the light checks. An empty list means the write-up is clean."""
    norm_both = _norm_for_match(prev_text) + " \n " + _norm_for_match(curr_text)
    violations: List[dict] = []
    sentences = split_sentences(text)
    for idx, sentence in enumerate(sentences):
        for kind, detail in _sentence_violations(sentence, norm_both):
            violations.append({"index": idx, "kind": kind, "detail": detail})
    if len(sentences) > MAX_SENTENCES:
        violations.append({"index": None, "kind": "length", "detail": f"{len(sentences)} sentences"})
    elif _word_count(text) > MAX_WORDS:
        violations.append({"index": None, "kind": "length", "detail": f"{_word_count(text)} words"})
    return violations


def format_feedback(violations: List[dict]) -> str:
    lines = []
    for v in violations:
        if v["kind"] == "quotes":
            lines.append(f'- The words "{v["detail"]}" are not in either version. Quote exactly, or take the quotation marks away.')
        elif v["kind"] == "judgement":
            lines.append(f'- "{v["detail"]}" judges or advises. Say only what is different.')
        elif v["kind"] == "length":
            lines.append(f"- {v['detail']} is too long; at most {MAX_SENTENCES} sentences and {MAX_WORDS} words. Say less.")
    return "\n".join(lines)


def salvage_change_note(text: str, prev_text: str, curr_text: str) -> Tuple[str, dict]:
    """Removes (never rewrites) any sentence that still breaks a check, and records what was done."""
    norm_both = _norm_for_match(prev_text) + " \n " + _norm_for_match(curr_text)
    removed = {"quotes": 0, "judgement": 0}
    kept: List[str] = []
    for sentence in split_sentences(text):
        bad = {kind for kind, _ in _sentence_violations(sentence, norm_both)}
        for kind in bad:
            removed[kind] += 1
        if not bad:
            kept.append(sentence)
    trimmed = 0
    if len(kept) > MAX_SENTENCES:
        trimmed += len(kept) - MAX_SENTENCES
        kept = kept[:MAX_SENTENCES]
    while len(kept) > 1 and _word_count(" ".join(kept)) > MAX_WORDS:
        kept = kept[:-1]
        trimmed += 1

    notes: List[str] = []
    if removed["quotes"]:
        n = removed["quotes"]
        notes.append(f"{n} sentence{'s' if n != 1 else ''} removed: the quoted words were not found in either version.")
    if removed["judgement"]:
        n = removed["judgement"]
        notes.append(f"{n} sentence{'s' if n != 1 else ''} removed: it judged the change or gave advice.")
    if trimmed:
        notes.append(f"{trimmed} sentence{'s' if trimmed != 1 else ''} trimmed to keep the write-up short.")
    checks = {
        "quotes": {"ok": removed["quotes"] == 0, "removed": removed["quotes"]},
        "judgement": {"ok": removed["judgement"] == 0, "removed": removed["judgement"]},
        "length": {"ok": trimmed == 0, "trimmed": trimmed},
        "notes": notes,
    }
    return " ".join(kept), checks


def _record(status: str, from_label: Optional[str], to_label: str, prev_text: Optional[str], curr_text: str, diff: DiffProfile) -> dict:
    return {
        "kind": KIND,
        "status": status,
        "from_version": from_label,
        "to_version": to_label,
        "what_changed": "",
        "counts": change_counts(diff),
        "fingerprints": {"from": text_fingerprint(prev_text) if prev_text is not None else None, "to": text_fingerprint(curr_text)},
        "stale": False,
        "checks": {"quotes": {"ok": True, "removed": 0}, "judgement": {"ok": True, "removed": 0}, "length": {"ok": True, "trimmed": 0}, "retried": False, "notes": []},
    }


def run_change_writer(
    from_label: Optional[str],
    to_label: str,
    prev_text: Optional[str],
    curr_text: str,
    diff: DiffProfile,
    llm_config: Optional[LLMConfig] = None,
    llm_caller: Optional[Callable[[str, str], Optional[dict]]] = None,
) -> Tuple[dict, int]:
    """Returns (record, token_estimate). Calls the model at most twice, and not at all when there is nothing to write up."""
    if not (curr_text or "").strip():
        raise ValueError("Manuscript is empty. Write or paste a draft at The Desk first.")

    quiet = status_without_model(from_label, prev_text, curr_text, diff)
    if quiet is not None:
        return _record(quiet, from_label, to_label, prev_text, curr_text, diff), 0

    def call(user_prompt: str) -> Optional[dict]:
        return call_llm_json(
            CHANGE_WRITER_SYSTEM_PROMPT,
            user_prompt,
            config=llm_config,
            custom_caller=llm_caller,
            task_tier="deep",
            raise_on_error=True,
        )

    user_prompt = build_change_user_prompt(from_label, to_label, prev_text, curr_text, diff)
    tokens = max(1, len((CHANGE_WRITER_SYSTEM_PROMPT + " " + user_prompt).split()) * 4 // 3)

    raw = call(user_prompt)
    if not raw:
        raise BYOKRequiredError(
            "Connect an API key (Gemini, Anthropic, OpenAI) or select Local Ollama in the key menu to get the write-up."
        )
    text = parse_change_response(raw)
    if text is None:
        raise LLMProviderError("The reply did not contain a write-up of what changed.")

    violations = check_change_note(text, prev_text, curr_text)
    retried = False
    if violations:
        retried = True
        retry_prompt = build_change_user_prompt(from_label, to_label, prev_text, curr_text, diff, feedback=format_feedback(violations))
        tokens += max(1, len((CHANGE_WRITER_SYSTEM_PROMPT + " " + retry_prompt).split()) * 4 // 3)
        try:
            second = parse_change_response(call(retry_prompt))
        except (LLMProviderError, BYOKRequiredError):
            second = None
        if second is not None:
            text = second

    clean, checks = salvage_change_note(text, prev_text, curr_text)
    checks["retried"] = retried
    record = _record("written", from_label, to_label, prev_text, curr_text, diff)
    record["what_changed"] = clean
    record["checks"] = checks
    return record, tokens


def status_line(record: dict) -> str:
    """One plain sentence for the statuses that have no write-up. Used as the fallback text on screen."""
    status, frm, to = record.get("status"), record.get("from_version"), record.get("to_version")
    if status == "first_version":
        return f"{to} is the first version, so there is nothing to compare it with yet."
    if status == "no_change":
        return f"Nothing has changed between {frm} and {to}."
    if status == "small_change":
        n = (record.get("counts") or {}).get("changed_words", 0)
        if n == 1:
            return f"Only 1 word changed between {frm} and {to}. It is marked in the text."
        return f"Only {n} words changed between {frm} and {to}. They are marked in the text."
    return record.get("what_changed") or "The write-up was removed by the checks. The changes are marked in the text."
