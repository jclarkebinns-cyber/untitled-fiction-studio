"""CLI entrypoint for Untitled Fiction Studio tracing-paper lenses and change summaries."""

from __future__ import annotations

import argparse
import json

from .session import StudioSessionManager
from .tracing_lenses import LENS_IDS


def main() -> None:
    parser = argparse.ArgumentParser(description="Untitled Fiction Studio — Tracing-Paper CLI")
    parser.add_argument("--piece", default="untitled", help="Piece slug in story-studio/pieces/")
    parser.add_argument("--version", default=None, help="Version label or ID (e.g. v1, v002)")
    parser.add_argument("--workspace", default=None, help="Path to StoryStudio workspace directory")
    parser.add_argument(
        "--lens",
        choices=list(LENS_IDS) + ["bundle", "changes"],
        default="skeleton",
        help="Tracing-paper sheet to run (default: skeleton — offline, zero AI)",
    )
    parser.add_argument("--fresh", action="store_true", help="Ignore cached reading and run fresh")
    args = parser.parse_args()

    mgr = StudioSessionManager(workspace_dir=args.workspace)
    if args.lens == "bundle":
        out = mgr.run_tracing_bundle(args.piece, version_id=args.version, force_fresh=args.fresh)
    elif args.lens == "changes":
        out = mgr.get_or_run_change_note(args.piece, version_id=args.version, force_fresh=args.fresh)
    else:
        out = mgr.run_tracing_lens(args.piece, args.lens, version_id=args.version, force_fresh=args.fresh)
    print(json.dumps(out, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
