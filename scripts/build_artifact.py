"""Build dist/long-tail-evidence.zip — the attested evidence artifact.

Deterministic: sorted entries, fixed timestamps, fixed permissions,
so the same inputs always produce the same sha256. CI signs this zip
with GitHub Artifact Attestations (Sigstore); a judge verifies with:

    gh attestation verify long-tail-evidence.zip \
        --repo calm-puffin-80-5828/long-tail-diligence-agent

Run:  python3 scripts/build_artifact.py
"""
from __future__ import annotations

import hashlib
import os
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "dist", "long-tail-evidence.zip")
FIXED_DATE = (2026, 12, 7, 0, 0, 0)
FILES = [
    "report/report.html",
    "examples/example_bundle.json",
    "examples/example_bundle_solana.json",
    "examples/example_bundle_longtail.json",
    "examples/narrative_cassette.json",
    "examples/narrative_cassette_longtail.json",
    "demo/tamper.cast",
    "docs/sbom.spdx.json",
]


def main() -> int:
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    sums = []
    with zipfile.ZipFile(OUT, "w", zipfile.ZIP_STORED) as z:
        for rel in sorted(FILES):
            data = open(os.path.join(ROOT, rel), "rb").read()
            sums.append(f"{hashlib.sha256(data).hexdigest()}  {rel}")
            info = zipfile.ZipInfo(rel, date_time=FIXED_DATE)
            info.external_attr = 0o644 << 16
            info.compress_type = zipfile.ZIP_STORED
            z.writestr(info, data)
        sums_data = ("\n".join(sums) + "\n").encode("utf-8")
        info = zipfile.ZipInfo("SHA256SUMS", date_time=FIXED_DATE)
        info.external_attr = 0o644 << 16
        info.compress_type = zipfile.ZIP_STORED
        z.writestr(info, sums_data)
    digest = hashlib.sha256(open(OUT, "rb").read()).hexdigest()
    print(f"built {OUT}")
    print(f"sha256 {digest}")
    for line in sums:
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
