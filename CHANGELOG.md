# Changelog

## v6.2.2-submission (2026-12-14)

Demo-video hosting compliance fix; no product logic, rubric, bundle,
or evidence-zip changes (evidence zip sha256 unchanged).

- README demo-video link now points to the X post
  (https://x.com/Jackhui180/status/2132299615739474371, 81s final
  cut with cover title card), per the listing's YouTube/Loom/X
  hosting rule; the GitHub Release copy remains as backup + digest
  evidence (sha256 078ef8e7…).
- Freeze manifest re-sealed: 52 files.

## v6.2.1-submission (2026-12-14)

Post-freeze wording and trust-label fixes from external review; no
product logic, rubric, bundle, or evidence-zip changes (evidence zip
sha256 unchanged).

- Pages verifier header now states the VERIFIED banner is computed
  live in the browser on load (Pyodide cold start ~15-20s desktop,
  measured 17.3s), not pre-rendered; changing the Tamper class
  re-runs the verifier live.
- One-liner narrowed: "any tampering is detectable" ->
  "any tampering with the report is detectable".
- README marks the demo-video link as a placeholder to be replaced
  with the YouTube/Loom/X link once uploaded.
- Freeze manifest re-sealed: 52 files (51 + this CHANGELOG).

## v6.2-submission (2026-12-13)

Frozen submission: 51 files, 122 tests, tamper repro 4/4.
