"""CLI entrypoint for Untitled Fiction Studio's offline Skeleton view."""

from __future__ import annotations

import argparse
import json

from .session import StudioSessionManager
from .tracing_lenses import LENS_IDS


def main() -> None:
    parser = argparse.ArgumentParser(description="Untitled Fiction Studio — Offline CLI")
    parser.add_argument("--piece", default="untitled", help="Piece slug in story-studio/pieces/")
    parser.add_argument("--version", default=None, help="Version label or ID (e.g. v1, v002)")
    parser.add_argument("--workspace", default=None, help="Path to StoryStudio workspace directory")
    parser.add_argument(
        "--lens",
        choices=list(LENS_IDS),
        default="skeleton",
        help="Offline structural sheet to compute (default: skeleton)",
    )
    args = parser.parse_args()

    mgr = StudioSessionManager(workspace_dir=args.workspace)
    out = mgr.run_tracing_lens(args.piece, args.lens, version_id=args.version)
    print(json.dumps(out, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
