"""Data models for manuscript profiling and cross-version diffs."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Literal, Optional


@dataclass
class SentenceCoord:
    sentence_id: str  # e.g. "P1.S2"
    paragraph_id: str  # e.g. "P1"
    text: str
    start_char: int
    end_char: int
    word_count: int


@dataclass
class ParagraphCoord:
    paragraph_id: str  # e.g. "P1"
    section_index: int
    start_char: int
    end_char: int
    word_count: int
    word_share_pct: float
    sentences: List[SentenceCoord] = field(default_factory=list)


@dataclass
class SectionProportion:
    section_id: str  # e.g. "Section 1"
    start_p: str
    end_p: str
    word_count: int
    sentence_count: int
    word_share_pct: float


@dataclass
class ColdProfile:
    piece_slug: str
    version_id: str
    total_words: int
    total_sentences: int
    total_paragraphs: int
    quoted_dialogue_pct: float
    sections: List[SectionProportion]
    paragraphs: List[ParagraphCoord]
    coord_lookup: Dict[str, dict]
    indexed_text: str


@dataclass
class DiffHunk:
    hunk_id: str
    change_type: Literal["CUT", "ADDED", "MODIFIED", "MOVED"]
    vn_anchor_ref: str
    prev_excerpt: str
    curr_excerpt: str
    context_before: str
    context_after: str
    surviving_neighbor_after_cut: Optional[str] = None


@dataclass
class DiffProfile:
    from_version: Optional[str]
    to_version: str
    changed_word_count: int
    deleted_sentences_count: int
    moved_paragraphs_count: int
    skip_trajectory_auditor: bool
    skip_reason: Optional[str]
    recommended_model_tier: Literal["SKIP", "gemini-2.5-flash", "gemini-2.5-pro"]
    skeleton_summary: str
    hunks: List[DiffHunk] = field(default_factory=list)
