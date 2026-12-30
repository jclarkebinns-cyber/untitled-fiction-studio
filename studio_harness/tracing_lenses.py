"""Pure-code Skeleton lens: offline structural view laid straight over a draft.

Zero AI, zero network calls, zero third-party dependencies.
Dims middle sentences of each paragraph so opening and closing lines stand out,
with everyday human proportions for each paragraph's share of the page.
"""

from __future__ import annotations

from typing import Dict, List

from .profiler import build_cold_profile

LENS_IDS = ("skeleton",)

LENS_LABELS: Dict[str, str] = {
    "skeleton": "Skeleton",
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


def human_share(frac: float) -> str:
    """Expresses a paragraph's proportion of the piece as an everyday fraction."""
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
    }
