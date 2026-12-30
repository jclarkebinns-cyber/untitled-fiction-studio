"""Cloud Run entrypoint for Untitled Fiction Studio."""

from __future__ import annotations

import os
from studio_harness.server import run_server


def main() -> None:
    port = int(os.environ.get("PORT", "8080"))
    host = os.environ.get("STUDIO_HOST", "0.0.0.0")
    os.environ.setdefault("STUDIO_CLOUD_MODE", "1")
    run_server(host=host, port=port, cloud_mode=True)


if __name__ == "__main__":
    main()
