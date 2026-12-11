"""Freeze manifest: an in-toto-style layout/verify gate for this tree.

Pattern learned from in-toto/in-toto (verifylib.py, Apache-2.0):
verification starts from a declared expectation (the layout), not from
whatever happens to be on disk. Artifacts sit in a queue; a MATCH rule
consumes an artifact only when path *and* hash agree; ALLOW consumes
declared exceptions; a terminal DISALLOW * fails verification if
anything remains unconsumed, so unaccounted files can never slip in.
An expired layout fails closed, and failures carry a named trace.

Adaptation for the 2026-12-10 submission freeze:

- ``make`` measures evidence live (test suite must pass, the shipped
  bundle must verify offline, the evidence zip is hashed) and refuses
  to seal a tree whose evidence fails -- in-toto runs inspections only
  after rule checks pass, so compromised files never reach execution;
  here a failing tree never reaches a freeze.
- The manifest is the layout: every file with its sha256, the declared
  exclusion patterns (the ALLOW rules: bytecode caches, the runtime
  record DB, this manifest itself), the evidence measured at freeze
  time, and ``valid_until`` (the submission deadline).
- ``verify`` replays the queue semantics: each on-disk file must be
  consumed by an exact path+hash MATCH or by a declared exclusion;
  leftovers are DISALLOW failures naming the files; manifest entries
  absent on disk are REQUIRE failures; hash mismatches name expected
  vs actual. The manifest digest is recomputed first (the layout
  signature analog): editing an entry without recomputing the digest
  fails, and the digest is anchored externally by committing
  FREEZE.json to the public repo. Like the bundle digest, this is
  tamper-evidence, not publisher identity.

Run:
    python3 scripts/freeze_manifest.py make
    python3 scripts/freeze_manifest.py verify
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone

_HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(_HERE)
sys.path.insert(0, os.path.join(ROOT, "src"))

FORMAT = "long-tail-freeze/1"
MANIFEST_NAME = "FREEZE.json"
DEFAULT_VALID_UNTIL = "2026-12-16T07:59:00+08:00"  # submission deadline
EXCLUDED_PATTERNS = [
    "FREEZE.json",
    "__pycache__/*",
    "*/__pycache__/*",
    "*.pyc",
    "hidden-record.db*",
]
_HEX64 = re.compile(r"^[0-9a-f]{64}$")


class FreezeError(Exception):
    """Raised when a freeze cannot be made or a manifest is unusable."""


def _canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _is_excluded(rel: str, patterns) -> bool:
    return any(fnmatch.fnmatch(rel, pat) for pat in patterns)


def walk_tree(root: str, patterns):
    """Return (entries, excluded_present) for the tree at ``root``.

    entries: sorted [{path, sha256, size}] for every non-excluded file.
    Symlinks are refused by name: a freeze must pin bytes, and a link
    pins only a target string whose bytes can change underneath it.
    """
    entries = []
    excluded = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            if os.path.islink(full):
                raise FreezeError(f"symlink in freeze tree: {rel}")
            if _is_excluded(rel, patterns):
                excluded.append(rel)
                continue
            entries.append({
                "path": rel,
                "sha256": _sha256_file(full),
                "size": os.path.getsize(full),
            })
    entries.sort(key=lambda e: e["path"])
    return entries, sorted(excluded)


def manifest_digest(body: dict) -> str:
    """Digest over the manifest body (everything except ``digest``)."""
    return _sha256_bytes(_canonical(body))


def make_freeze(root: str, valid_until: str, evidence: dict,
                now: datetime | None = None) -> dict:
    entries, _excluded = walk_tree(root, EXCLUDED_PATTERNS)
    if not entries:
        raise FreezeError("freeze tree has no files to pin")
    body = {
        "format": FORMAT,
        "created_at": (now or datetime.now(timezone.utc)).isoformat(),
        "valid_until": valid_until,
        "excluded_patterns": list(EXCLUDED_PATTERNS),
        "entries": entries,
        "evidence": evidence,
    }
    body["digest"] = manifest_digest(body)
    return body


def _safe_rel_path(path) -> bool:
    return (
        isinstance(path, str) and path
        and not path.startswith("/")
        and ".." not in path.split("/")
        and "\\" not in path
    )


def validate_manifest(m) -> list:
    """Structural checks; returns named issues (empty == usable)."""
    issues = []
    if not isinstance(m, dict):
        return ["manifest: not a JSON object"]
    if m.get("format") != FORMAT:
        issues.append(f"manifest: format {m.get('format')!r} != {FORMAT!r}")
    for field in ("created_at", "valid_until", "digest"):
        if not isinstance(m.get(field), str) or not m[field]:
            issues.append(f"manifest: missing string field {field}")
    if isinstance(m.get("digest"), str) and not _HEX64.match(m["digest"]):
        issues.append("manifest: digest is not 64 lowercase hex")
    pats = m.get("excluded_patterns")
    if not isinstance(pats, list) or not all(isinstance(p, str) for p in pats):
        issues.append("manifest: excluded_patterns must be a list of strings")
    entries = m.get("entries")
    if not isinstance(entries, list) or not entries:
        issues.append("manifest: entries must be a non-empty list")
        entries = []
    seen = set()
    paths = []
    for e in entries:
        if not isinstance(e, dict):
            issues.append("manifest: entry is not an object")
            continue
        p = e.get("path")
        if not _safe_rel_path(p):
            issues.append(f"manifest: unsafe entry path {p!r}")
            continue
        if p in seen:
            issues.append(f"manifest: duplicate entry path {p}")
        seen.add(p)
        paths.append(p)
        if not (isinstance(e.get("sha256"), str) and _HEX64.match(e["sha256"])):
            issues.append(f"manifest: entry {p} sha256 is not 64 lowercase hex")
        if not isinstance(e.get("size"), int) or e["size"] < 0:
            issues.append(f"manifest: entry {p} size is not a non-negative int")
    if paths != sorted(paths):
        issues.append("manifest: entries are not sorted by path")
    if not isinstance(m.get("evidence"), dict):
        issues.append("manifest: evidence must be an object")
    return issues


def verify_freeze(root: str, manifest: dict,
                  now: datetime | None = None) -> dict:
    """Replay the queue-consumption verification. Returns
    {ok, issues, consumed, excluded_present} with every failure named.
    """
    issues = validate_manifest(manifest)
    if issues:
        return {"ok": False, "issues": issues, "consumed": 0,
                "excluded_present": []}

    # Layout signature analog: the digest must cover the body as-is.
    body = {k: v for k, v in manifest.items() if k != "digest"}
    if manifest_digest(body) != manifest["digest"]:
        issues.append("digest: manifest body does not match its digest "
                      "(an entry or field was edited after freezing)")

    # Expired layout fails closed (in-toto verify_layout_expiration).
    now = now or datetime.now(timezone.utc)
    try:
        valid_until = datetime.fromisoformat(manifest["valid_until"])
        if valid_until.tzinfo is None:
            valid_until = valid_until.replace(tzinfo=timezone.utc)
        if now > valid_until:
            issues.append(f"expired: freeze valid_until "
                          f"{manifest['valid_until']} has passed")
    except ValueError:
        issues.append(f"expired: valid_until {manifest['valid_until']!r} "
                      "is not an ISO timestamp")

    patterns = manifest["excluded_patterns"]
    expected = {e["path"]: e for e in manifest["entries"]}
    try:
        on_disk, excluded_present = walk_tree(root, patterns)
    except FreezeError as exc:
        issues.append(f"tree: {exc}")
        return {"ok": False, "issues": issues, "consumed": 0,
                "excluded_present": []}

    consumed = 0
    disk_paths = set()
    for entry in on_disk:
        path = entry["path"]
        disk_paths.add(path)
        want = expected.get(path)
        if want is None:
            # Terminal DISALLOW: not consumed by any MATCH or ALLOW.
            issues.append(f"extra: {path} is not in the freeze manifest "
                          "and matches no declared exclusion")
        elif want["sha256"] != entry["sha256"] or want["size"] != entry["size"]:
            issues.append(f"drifted: {path} expected sha256 "
                          f"{want['sha256'][:12]}... size {want['size']}, "
                          f"found {entry['sha256'][:12]}... size {entry['size']}")
        else:
            consumed += 1
    for path in sorted(set(expected) - disk_paths):
        issues.append(f"missing: {path} is in the freeze manifest but "
                      "absent on disk")

    return {"ok": not issues, "issues": issues, "consumed": consumed,
            "excluded_present": excluded_present}


def measure_evidence(root: str) -> dict:
    """Measure freeze-time evidence live; refuse to seal on failure."""
    proc = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", "tests"],
        cwd=root, capture_output=True, text=True)
    m = re.search(r"Ran (\d+) tests", proc.stderr)
    tests_run = int(m.group(1)) if m else -1
    tests_ok = proc.returncode == 0 and "OK" in proc.stderr
    if not tests_ok:
        raise FreezeError(
            f"test suite is not green (ran={tests_run}); refusing to freeze")

    from diligence_service import verify_bundle  # noqa: E402

    bundle_path = os.path.join(root, "examples", "example_bundle.json")
    with open(bundle_path, encoding="utf-8") as fh:
        bundle = json.load(fh)
    result = verify_bundle(bundle)
    if not result.get("ok"):
        raise FreezeError(
            f"shipped bundle fails offline verification: "
            f"{result.get('failures')}; refusing to freeze")

    artifact = os.path.join(root, "dist", "long-tail-evidence.zip")
    artifact_sha256 = _sha256_file(artifact) if os.path.exists(artifact) else None

    decision = bundle.get("decision", {})
    return {
        "tests_run": tests_run,
        "tests_ok": True,
        "bundle": {
            "snapshot_id": bundle.get("snapshot_id"),
            "bundle_digest": bundle.get("bundle_digest"),
            "verdict": decision.get("verdict"),
            "composite": decision.get("composite"),
            "verified_offline": True,
        },
        "artifact_sha256": artifact_sha256,
    }


def cmd_make(root: str, valid_until: str) -> int:
    evidence = measure_evidence(root)
    manifest = make_freeze(root, valid_until, evidence)
    out = os.path.join(root, MANIFEST_NAME)
    tmp = out + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    os.replace(tmp, out)
    print(f"froze {len(manifest['entries'])} files -> {out}")
    print(f"digest {manifest['digest']}")
    print(f"evidence tests={evidence['tests_run']} ok, "
          f"bundle verdict={evidence['bundle']['verdict']} "
          f"composite={evidence['bundle']['composite']}, "
          f"artifact={evidence['artifact_sha256']}")
    return 0


def cmd_verify(root: str) -> int:
    path = os.path.join(root, MANIFEST_NAME)
    if not os.path.exists(path):
        print(f"FREEZE VERIFY: FAIL\n- manifest: {MANIFEST_NAME} not found")
        return 1
    with open(path, encoding="utf-8") as fh:
        manifest = json.load(fh)
    result = verify_freeze(root, manifest)
    if result["ok"]:
        print(f"FREEZE VERIFY: PASS ({result['consumed']} files consumed, "
              f"{len(result['excluded_present'])} excluded files present)")
        return 0
    print("FREEZE VERIFY: FAIL")
    for issue in result["issues"]:
        print(f"- {issue}")
    return 1


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] not in ("make", "verify"):
        print(__doc__.split("Run:")[1].strip())
        return 2
    try:
        if argv[0] == "make":
            valid_until = DEFAULT_VALID_UNTIL
            if "--valid-until" in argv:
                valid_until = argv[argv.index("--valid-until") + 1]
            return cmd_make(ROOT, valid_until)
        return cmd_verify(ROOT)
    except FreezeError as exc:
        print(f"FREEZE: REFUSED\n- {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
