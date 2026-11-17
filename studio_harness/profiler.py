"""Module H1: Noise-Free Coordinate Geometry (H1a) & Windowed Cross-Draft Diff Profiler (H1b)."""

from __future__ import annotations
import difflib
import re
from typing import Dict, List, Optional, Tuple
from .models import (
    ColdProfile,
    DiffHunk,
    DiffProfile,
    ParagraphCoord,
    SectionProportion,
    SentenceCoord,
)

ABBREV_PATTERN = re.compile(
    r"\b(?:Mr|Mrs|Ms|Dr|Prof|St|Jr|Sr|vs|etc|Fig|No|Vol| Gen|Col|Lt|Capt|[A-Z])\.",
    re.UNICODE,
)
SCENE_BREAK_RE = re.compile(r"^\s*(?:\*\s*\*\s*\*|---+)\s*$")
WORD_RE = re.compile(r"\b[\w'’-]+\b", re.UNICODE)
QUOTE_SPAN_RE = re.compile(r'["“][^"”]+["”]', re.UNICODE)


def count_words(text: str) -> int:
    return len(WORD_RE.findall(text))


def split_sentences_with_offsets(paragraph_text: str, para_start_char: int) -> List[Tuple[str, int, int]]:
    """Splits a paragraph into sentences while preserving honorifics, internal ellipses, and dialogue quotes."""
    masked = list(paragraph_text)
    for m in ABBREV_PATTERN.finditer(paragraph_text):
        dot_idx = m.end() - 1
        masked[dot_idx] = "\u0000"

    # Protect internal ellipses followed by lowercase word or ellipsis+space+lowercase (e.g. "So... tantalising.")
    for m in re.finditer(r"(\.\.\.|…)(\s+[a-z\"“”])", paragraph_text):
        for i in range(m.start(1), m.end(1)):
            masked[i] = "\u0000"

    # Protect ellipses inside quotes before dialogue attribution (e.g. '"I thought…" Clara said')
    for m in re.finditer(r'(\.\.\.|…)(["”]\s+[A-Z])', paragraph_text):
        for i in range(m.start(1), m.end(1)):
            masked[i] = "\u0000"

    masked_str = "".join(masked)
    boundaries = []
    # Match sentence-ending punctuation (. ! ? or terminal …) optionally followed by closing quote, then whitespace + capital/quote/end
    pattern = re.compile(r'([.!?…]+["”\']?)(\s+)(?=[A-Z"“‘])')
    last_idx = 0
    for m in pattern.finditer(masked_str):
        end_idx = m.end(1)
        seg = paragraph_text[last_idx:end_idx].strip()
        if seg:
            raw_start = paragraph_text.find(seg, last_idx)
            raw_end = raw_start + len(seg)
            boundaries.append((seg, para_start_char + raw_start, para_start_char + raw_end))
        last_idx = m.end()

    tail = paragraph_text[last_idx:].strip()
    if tail:
        raw_start = paragraph_text.find(tail, last_idx)
        raw_end = raw_start + len(tail)
        boundaries.append((tail, para_start_char + raw_start, para_start_char + raw_end))

    return boundaries


def build_cold_profile(piece_slug: str, version_id: str, text: str) -> ColdProfile:
    """H1a: Deterministic [P#] and [P#.S#] coordinate indexer & objective section/paragraph proportion map."""
    raw_blocks = re.split(r"(\n\s*\n)", text)
    paragraphs: List[ParagraphCoord] = []
    coord_lookup: Dict[str, dict] = {}
    section_index = 1
    section_paras: Dict[int, List[ParagraphCoord]] = {1: []}

    cursor = 0
    p_counter = 0

    for block in raw_blocks:
        if not block.strip():
            cursor += len(block)
            continue
        stripped = block.strip()
        if SCENE_BREAK_RE.match(stripped):
            section_index += 1
            section_paras.setdefault(section_index, [])
            cursor += len(block)
            continue
        if stripped.startswith("#"):
            # Skip markdown title headers from paragraph coordinate numbering
            cursor += len(block)
            continue

        p_counter += 1
        p_id = f"P{p_counter}"
        lead_ws = len(block) - len(block.lstrip())
        trail_ws = len(block) - len(block.rstrip())
        p_start = cursor + lead_ws
        p_end = cursor + len(block) - trail_ws
        p_text = text[p_start:p_end]
        p_words = count_words(p_text)

        sents_raw = split_sentences_with_offsets(p_text, p_start)
        sents: List[SentenceCoord] = []
        for s_idx, (s_text, s_start, s_end) in enumerate(sents_raw, start=1):
            s_id = f"{p_id}.S{s_idx}"
            sc = SentenceCoord(
                sentence_id=s_id,
                paragraph_id=p_id,
                text=s_text,
                start_char=s_start,
                end_char=s_end,
                word_count=count_words(s_text),
            )
            sents.append(sc)
            coord_lookup[s_id] = {
                "type": "SENTENCE",
                "id": s_id,
                "paragraph_id": p_id,
                "text": s_text,
                "start_char": s_start,
                "end_char": s_end,
                "word_count": sc.word_count,
            }

        pc = ParagraphCoord(
            paragraph_id=p_id,
            section_index=section_index,
            start_char=p_start,
            end_char=p_end,
            word_count=p_words,
            word_share_pct=0.0,
            sentences=sents,
        )
        paragraphs.append(pc)
        section_paras.setdefault(section_index, []).append(pc)
        coord_lookup[p_id] = {
            "type": "PARAGRAPH",
            "id": p_id,
            "paragraph_id": p_id,
            "text": p_text,
            "start_char": p_start,
            "end_char": p_end,
            "word_count": p_words,
            "sentence_ids": [s.sentence_id for s in sents],
            "first_sentence": sents[0].text if sents else "",
            "last_sentence": sents[-1].text if sents else "",
        }
        cursor += len(block)

    total_words = sum(p.word_count for p in paragraphs) or 1
    total_sentences = sum(len(p.sentences) for p in paragraphs)

    for p in paragraphs:
        p.word_share_pct = round((p.word_count / total_words) * 100.0, 1)
        coord_lookup[p.paragraph_id]["word_share_pct"] = p.word_share_pct

    quoted_words = sum(count_words(m.group(0)) for m in QUOTE_SPAN_RE.finditer(text))
    quoted_dialogue_pct = round((quoted_words / total_words) * 100.0, 1)

    sections: List[SectionProportion] = []
    for sec_idx, plist in sorted(section_paras.items()):
        if not plist:
            continue
        sec_words = sum(p.word_count for p in plist)
        sec_sents = sum(len(p.sentences) for p in plist)
        sections.append(
            SectionProportion(
                section_id=f"Section {sec_idx}",
                start_p=plist[0].paragraph_id,
                end_p=plist[-1].paragraph_id,
                word_count=sec_words,
                sentence_count=sec_sents,
                word_share_pct=round((sec_words / total_words) * 100.0, 1),
            )
        )

    indexed_lines = []
    for p in paragraphs:
        sent_parts = [f"[{s.sentence_id}] {s.text}" for s in p.sentences]
        indexed_lines.append(f"[{p.paragraph_id} | {p.word_share_pct}%] " + " ".join(sent_parts))

    return ColdProfile(
        piece_slug=piece_slug,
        version_id=version_id,
        total_words=sum(p.word_count for p in paragraphs),
        total_sentences=total_sentences,
        total_paragraphs=len(paragraphs),
        quoted_dialogue_pct=quoted_dialogue_pct,
        sections=sections,
        paragraphs=paragraphs,
        coord_lookup=coord_lookup,
        indexed_text="\n\n".join(indexed_lines),
    )


def build_diff_profile(
    prev_version_id: Optional[str],
    prev_text: Optional[str],
    curr_profile: ColdProfile,
    curr_text: str,
) -> DiffProfile:
    """H1b: Cross-Draft Sentence Diff & Micro-Edit Gate with +-1 Paragraph Context Windowing."""
    skeleton_lines = []
    for p in curr_profile.paragraphs:
        opening_words = " ".join(WORD_RE.findall(curr_profile.coord_lookup[p.paragraph_id]["text"])[:6])
        skeleton_lines.append(
            f"[{p.paragraph_id}] ({p.word_count}w, {p.word_share_pct}%): \"{opening_words}...\""
        )
    skeleton_summary = "\n".join(skeleton_lines)

    if not prev_version_id or not prev_text or curr_profile.version_id in ("v001", "v1"):
        return DiffProfile(
            from_version=prev_version_id,
            to_version=curr_profile.version_id,
            changed_word_count=0,
            deleted_sentences_count=0,
            moved_paragraphs_count=0,
            skip_trajectory_auditor=True,
            skip_reason="INITIAL_SNAPSHOT (v001): No prior version exists; Agent B skipped (0 tokens).",
            recommended_model_tier="SKIP",
            skeleton_summary=skeleton_summary,
            hunks=[],
        )

    prev_profile = build_cold_profile(curr_profile.piece_slug, prev_version_id, prev_text)
    prev_sents = [(s.sentence_id, s.paragraph_id, s.text) for p in prev_profile.paragraphs for s in p.sentences]
    curr_sents = [(s.sentence_id, s.paragraph_id, s.text) for p in curr_profile.paragraphs for s in p.sentences]

    prev_texts = [t[2] for t in prev_sents]
    curr_texts = [t[2] for t in curr_sents]

    matcher = difflib.SequenceMatcher(None, prev_texts, curr_texts)
    hunks: List[DiffHunk] = []
    changed_words = 0
    deleted_sentences = 0
    hunk_idx = 0

    p_map = {p.paragraph_id: idx for idx, p in enumerate(curr_profile.paragraphs)}

    def get_neighbor_context(p_id: str) -> Tuple[str, str]:
        idx = p_map.get(p_id, 0)
        before = (
            curr_profile.coord_lookup[curr_profile.paragraphs[idx - 1].paragraph_id]["text"]
            if idx > 0
            else ""
        )
        after = (
            curr_profile.coord_lookup[curr_profile.paragraphs[idx + 1].paragraph_id]["text"]
            if idx + 1 < len(curr_profile.paragraphs)
            else ""
        )
        return before, after

    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        hunk_idx += 1
        prev_chunk = " ".join(prev_texts[i1:i2])
        curr_chunk = " ".join(curr_texts[j1:j2])

        if tag == "delete":
            deleted_sentences += i2 - i1
            changed_words += count_words(prev_chunk)
            change_type = "CUT"
        elif tag == "insert":
            changed_words += count_words(curr_chunk)
            change_type = "ADDED"
        else:
            # Compute word-level diff inside modified sentences
            w_prev = WORD_RE.findall(prev_chunk)
            w_curr = WORD_RE.findall(curr_chunk)
            w_matcher = difflib.SequenceMatcher(None, w_prev, w_curr)
            for wtag, wi1, wi2, wj1, wj2 in w_matcher.get_opcodes():
                if wtag != "equal":
                    changed_words += max(wi2 - wi1, wj2 - wj1)
            change_type = "MODIFIED"

        anchor_sent = curr_sents[min(j1, len(curr_sents) - 1)] if curr_sents else ("P1.S1", "P1", "")
        vn_ref = anchor_sent[0]
        vn_pid = anchor_sent[1]
        ctx_before, ctx_after = get_neighbor_context(vn_pid)

        surviving_neighbor = None
        if tag in ("delete", "replace") and j2 < len(curr_sents):
            surv_id, _, surv_text = curr_sents[j2]
            surviving_neighbor = f"[{surv_id}] {surv_text}"

        hunks.append(
            DiffHunk(
                hunk_id=f"H{hunk_idx}",
                change_type=change_type,
                vn_anchor_ref=vn_ref,
                prev_excerpt=prev_chunk,
                curr_excerpt=curr_chunk,
                context_before=ctx_before,
                context_after=ctx_after,
                surviving_neighbor_after_cut=surviving_neighbor,
            )
        )

    # Check micro-edit gate (< 15 words changed and 0 deleted sentences)
    if changed_words < 15 and deleted_sentences == 0:
        return DiffProfile(
            from_version=prev_version_id,
            to_version=curr_profile.version_id,
            changed_word_count=changed_words,
            deleted_sentences_count=deleted_sentences,
            moved_paragraphs_count=0,
            skip_trajectory_auditor=True,
            skip_reason=f"MICRO_EDIT_GATE: Only {changed_words} words changed (< 15 word threshold); Agent B skipped (0 tokens).",
            recommended_model_tier="SKIP",
            skeleton_summary=skeleton_summary,
            hunks=hunks,
        )

    tier = "gemini-2.5-flash" if len(hunks) <= 5 else "gemini-2.5-pro"
    return DiffProfile(
        from_version=prev_version_id,
        to_version=curr_profile.version_id,
        changed_word_count=changed_words,
        deleted_sentences_count=deleted_sentences,
        moved_paragraphs_count=0,
        skip_trajectory_auditor=False,
        skip_reason=None,
        recommended_model_tier=tier,
        skeleton_summary=skeleton_summary,
        hunks=hunks,
    )
