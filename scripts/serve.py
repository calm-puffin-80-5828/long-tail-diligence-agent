#!/usr/bin/env python3
"""Serve the diligence HTTP API locally (offline, cassette replay).

    python3 scripts/serve.py            # http://127.0.0.1:8790
    curl -s -X POST http://127.0.0.1:8790/render \
        -H 'Content-Type: application/json' \
        -d '{"bundle": <contents of examples/example_bundle.json>}'
    # verified bundle -> 200 HTML; tampered bundle -> 422
"""
from __future__ import annotations

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(_HERE)
sys.path.insert(0, _HERE)
sys.path.insert(0, os.path.join(ROOT, "src"))

from diligence_service import serve_diligence  # noqa: E402
from offline_plane import cassette_llm_factory, make_plane  # noqa: E402


def main() -> int:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8790
    plane = make_plane(os.path.join(ROOT, "hidden-record.db"))
    with serve_diligence(plane, cassette_llm_factory(), port=port) as srv:
        print(f"serving on http://127.0.0.1:{srv.server_address[1]} "
              f"(POST /diligence /verify /render; Ctrl-C to stop)")
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
