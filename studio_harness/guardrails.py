"""Deterministic guardrails shared by tracing-paper lenses and change summaries.

AI for reportage, not taste:
1. Quotes are honest  — every quoted phrase must exist verbatim in the draft.
2. No grading/advice  — catches phrases that praise, grade, advise, or use seminar jargon
                        outside the writer's own quoted words.
3. Quote-safe splits  — splits reader captions/accounts into sentences without breaking
                        on punctuation inside quotation marks.
"""

from __future__ import annotations

import re
from typing import List, Optional

from .profiler import split_sentences_with_offsets

# ---------------------------------------------------------------------------
# Quote matching (honest quotes)
# ---------------------------------------------------------------------------

_QUOTE_CHARS = "\"'“”‘’`"
_DOUBLE_SPAN_RE = re.compile(r'"([^"\n]{1,400})"')
_SINGLE_SPAN_RE = re.compile(r"(?<![A-Za-z0-9])'([^'\n]{2,400})'(?![A-Za-z])")


def _straighten(text: str) -> str:
    return (text or "").replace("“", '"').replace("”", '"').replace("‘", "'").replace("’", "'")


def _norm_for_match(text: str) -> str:
    """Compares quotes with the draft by letters and spacing, ignoring quote marks, dash style and case."""
    out = _straighten(text)
    for ch in _QUOTE_CHARS:
        out = out.replace(ch, "")
    out = out.replace("—", "-").replace("–", "-")
    out = re.sub(r"-{2,}", "-", out)
    out = re.sub(r"\s+", " ", out)
    return out.strip().lower()


def find_in_draft(quote: str, norm_draft: str) -> int:
    """Returns where `quote` first appears in the normalised draft, or -1 if absent."""
    fragments = [f for f in re.split(r"\.\.\.|…", quote or "") if f.strip()]
    if not fragments:
        return -1
    first_pos = -1
    for frag in fragments:
        candidate = _norm_for_match(frag)
        pos = norm_draft.find(candidate) if candidate else -1
        if pos < 0:
            trimmed = candidate.strip(" .,;:!?-")
            pos = norm_draft.find(trimmed) if len(trimmed) >= 2 else -1
        if pos < 0:
            return -1
        if first_pos < 0:
            first_pos = pos
    return first_pos


def quoted_spans(text: str) -> List[str]:
    """Every phrase inside quotation marks."""
    straight = _straighten(text)
    spans = [m.group(1) for m in _DOUBLE_SPAN_RE.finditer(straight)]
    without_double = _DOUBLE_SPAN_RE.sub(" ", straight)
    spans += [m.group(1) for m in _SINGLE_SPAN_RE.finditer(without_double)]
    return [s.strip() for s in spans if s.strip()]


def _outside_quotes(text: str) -> str:
    """The reader's own words only: the writer's quoted words are never checked against banned lists."""
    straight = _straighten(text)
    straight = _DOUBLE_SPAN_RE.sub(" ", straight)
    return _SINGLE_SPAN_RE.sub(" ", straight)


# ---------------------------------------------------------------------------
# Anti-grading, anti-advice, and anti-seminar-jargon patterns
# ---------------------------------------------------------------------------

_WRITING = r"(?:draft|piece|story|scene|passage|paragraph|sentence|line|opening|ending|page|text|writing|prose|chapter|section|dialogue|description|writer|author)"
_MODAL = r"(?:should|shouldn't|could|ought\s+to|must|might|may|needs?\s+to|needs?)"
_MODAL_STRICT = r"(?:should|shouldn't|ought\s+to|needs?\s+to|needs?)"
_EDITED = r"(?:cut|trimmed|shortened|tightened|moved|removed|dropped|expanded|added|clarified|reworked|rewritten|revised|developed|slowed|varied|shown|clearer|shorter|longer|stronger|sharper|tighter)"
_EDIT_VERB = r"(?:cut|trim|shorten|tighten|expand|clarify|rework|rewrite|revise|develop|vary)"
_WRITING_NOUN = r"(?:writing|prose|image|images|imagery|detail|details|description|descriptions|dialogue|scene|opening|ending|sentence|sentences|paragraph|passage|line|lines|voice|touch|choice|choices|use|contrast|pacing|structure|moment|metaphor|simile|portrait|control|command|handling)"
_GRADE_ADJ = r"(?:effective|ineffective|powerful|compelling|striking|masterful|deft|elegant|skil+ful|impressive|brilliant|excellent|strong|weak|vivid|clumsy|awkward|flat|successful|beautiful|lovely|good|great|fine|assured|confident|sure)"

_ADVICE_PATTERNS = [
    r"\b(?:the|this|that|your|each|every)\s+" + _WRITING + r"\s+(?:\w+ly\s+)?" + _MODAL_STRICT + r"\b",
    r"(?:^|[.;:!?]\s+)(?:this|it)\s+(?:needs?|should|could\s+use)\b",
    r"\b" + _MODAL + r"\s+be\s+(?:\w+\s+)?" + _EDITED + r"\b",
    r"\b" + _MODAL + r"\s+" + _EDIT_VERB + r"\b",
    r"\byou\s+(?:should|could|might|may\s+want|need\s+to|ought\s+to|must)\b",
    r"\bconsider\s+(?:\w+ing|whether|how|if|a|an|the)\b",
    r"\bI\s+(?:would\s+|'d\s+)?(?:suggest|recommend|advise)\b",
    r"\b(?:my|a)\s+(?:suggestion|recommendation)\b",
    r"\bwould\s+benefit\b",
    r"\b(?:might|may)\s+(?:want|wish)\s+to\b",
    r"\bwhat\s+if\s+(?:you|the\s+" + _WRITING + r")\b",
    r"\bwhy\s+not\b",
    r"\bhave\s+you\s+considered\b",
    r"\bit\s+(?:would|might)\s+(?:help|be\s+(?:better|clearer|stronger))\b",
    r"\bwould\s+(?:improve|tighten|strengthen|sharpen)\b",
]

_GRADE_PATTERNS = [
    r"\b" + _GRADE_ADJ + r"(?:ly)?\s+" + _WRITING_NOUN + r"\b",
    r"\b(?:deftly|skil+fully|masterfully|expertly|vividly|beautifully|brilliantly|elegantly|powerfully)\b",
    r"\bwell[- ](?:crafted|drawn|observed|paced|written|judged|chosen|handled|earned)\b",
    r"\bworks\s+(?:well|best|better)\b",
    r"\bto\s+(?:great|good|strong|powerful)\s+effect\b",
    r"\b(?:strength|weakness|problem|flaw|issue|mistake)s?\s+(?:of|in|with)\s+(?:the|this|your)\s+" + _WRITING + r"\b",
    r"\bunearned\b",
    r"\bearns\s+its\b",
    r"\b(?:the|this)\s+" + _WRITING + r"\s+(?:is|feels|reads)\s+(?:too\s+)?" + _GRADE_ADJ + r"\b",
]

_SEMINAR_PATTERNS = [
    r"\b(?:formal|narrative)\s+contract\b",
    r"\bfocali[sz]\w*\b",
    r"\bfree\s+indirect\b",
    r"\b(?:extra|intra|homo|hetero)?diegetic\b",
    r"\bpsychic\s+distance\b",
    r"\binteriority\b",
    r"\bliminal\w*\b",
    r"\bomniscien\w+\b",
    r"\bessayistic\b",
    r"\banalepsis\b",
    r"\bprolepsis\b",
    r"\bmacro\b",
    r"\btempo\b",
    r"\bcent(?:re|er)\s+of\s+gravity\b",
]

_ADVICE_RE = [re.compile(p, re.IGNORECASE) for p in _ADVICE_PATTERNS]
_GRADE_RE = [re.compile(p, re.IGNORECASE) for p in _GRADE_PATTERNS]
_SEMINAR_RE = [re.compile(p, re.IGNORECASE) for p in _SEMINAR_PATTERNS]


def _first_hit(patterns: List["re.Pattern[str]"], text: str) -> Optional[str]:
    for pat in patterns:
        m = pat.search(text)
        if m:
            return m.group(0)
    return None


def seminar_terms(text: str) -> List[str]:
    own = _outside_quotes(text)
    found = []
    for pat in _SEMINAR_RE:
        m = pat.search(own)
        if m and m.group(0).lower() not in found:
            found.append(m.group(0).lower())
    return found


# ---------------------------------------------------------------------------
# Quote-safe sentence splitting
# ---------------------------------------------------------------------------

_MASK = {".": "\u0001", "!": "\u0002", "?": "\u0003", "…": "\u0004"}
_UNMASK = {v: k for k, v in _MASK.items()}
_ANY_DOUBLE_SPAN_RE = re.compile(r'["“][^"“”\n]{1,400}["”]')


def split_sentences(text: str) -> List[str]:
    """Splits prose into sentences without breaking on punctuation inside quoted phrases."""
    cleaned = re.sub(r"\s+", " ", (text or "")).strip()
    if not cleaned:
        return []
    masked = _ANY_DOUBLE_SPAN_RE.sub(lambda m: "".join(_MASK.get(ch, ch) for ch in m.group(0)), cleaned)
    parts = [seg for seg, _, _ in split_sentences_with_offsets(masked, 0)]
    return ["".join(_UNMASK.get(ch, ch) for ch in seg) for seg in parts]
