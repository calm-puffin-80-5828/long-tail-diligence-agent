"""Demo rehearsal gate: repeated-run stability for the recording day.

Methodology adapted from sharkdp/hyperfine (Apache-2.0/MIT; read
src/benchmark/mod.rs, src/quantity/statistics.rs,
src/outlier_detection.rs on 2026-12-07; no code copied):

- Warmup runs are excluded from timing statistics.
- Timing is summarized over repeated runs (median, p95), never a
  single sample; outliers are detected with modified Z-scores
  (x - median) / MAD, threshold 1.4826 * 10, MAD == 0 handled so a
  lone deviant among identical values still counts as an outlier.
- Setup/prepare failures are a distinct hard error, not a slow run.
- Measurements below 5 ms are flagged timing-unreliable.

Deliberate departures for a demo (correctness, not benchmarking):

- A run is only "ok" if exit code is 0, every expected marker is
  present, and declared output files exist. Correctness deviations
  are never discarded as outliers: some-pass/some-fail is FLAKY,
  all-ok-but-different-output-hash is NONDETERMINISTIC, all-fail
  is BROKEN. All three fail the gate.
- Cold and warmup runs count toward correctness (recording day
  starts cold); only their timings are excluded from statistics.
- Every run executes in a fresh copy of the submission tree, so
  state leaked by a previous run cannot mask a cold-start failure.
- Timing outliers are reported, and fail the gate only through the
  p95 budget (nearest-rank p95). With few runs p95 is strict by
  design; raise --runs for a softer timing read.
"""
from __future__ import annotations

import hashlib
import math
import os
import re
import shutil
import statistics
import subprocess
import tempfile
import time
from dataclasses import dataclass, field

OUTLIER_THRESHOLD = 1.4826 * 10.0
MIN_RELIABLE_S = 0.005


@dataclass(frozen=True)
class Step:
    name: str
    argv: tuple  # relative to the submission root, e.g. ("scripts/build_report.py",)
    budget_s: float
    markers: tuple = ()          # substrings that must appear in stdout
    output_files: tuple = ()     # relative paths that must exist after the run
    hash_files: tuple = ()       # relative paths folded into the output hash
    normalize: tuple = ()        # regexes blanked before hashing stdout


@dataclass
class RunResult:
    step: str
    phase: str          # "cold" | "warmup" | "measured"
    index: int
    ok: bool
    exit_code: int | None
    duration_s: float
    output_hash: str
    problems: tuple = ()
    prepare_failed: bool = False


@dataclass
class StepVerdict:
    step: str
    status: str         # PASS | FLAKY | BROKEN | NONDETERMINISTIC | OVER_BUDGET | PREPARE_FAILED
    median_s: float | None
    p95_s: float | None
    outliers: tuple = ()        # measured-run indexes flagged as timing outliers
    timing_reliable: bool = True
    notes: tuple = field(default_factory=tuple)


def median(xs):
    return statistics.median(xs)


def p95(xs):
    """Nearest-rank p95: the smallest value covering 95% of samples."""
    if not xs:
        raise ValueError("p95 requires at least one sample")
    ordered = sorted(xs)
    rank = max(1, math.ceil(0.95 * len(ordered)))
    return ordered[rank - 1]


def outlier_indexes(xs):
    """Modified Z-score outlier detection (median/MAD), hyperfine-style."""
    if len(xs) < 3:
        return ()
    med = median(xs)
    mad = median([abs(x - med) for x in xs])
    flagged = []
    for i, x in enumerate(xs):
        if mad == 0:
            if x != med:
                flagged.append(i)
        elif abs((x - med) / mad) > OUTLIER_THRESHOLD:
            flagged.append(i)
    return tuple(flagged)


def evaluate_step(step: Step, results: list) -> StepVerdict:
    measured = [r for r in results if r.phase == "measured"]
    if any(r.prepare_failed for r in results):
        bad = [r for r in results if r.prepare_failed][0]
        return StepVerdict(step.name, "PREPARE_FAILED", None, None,
                           notes=(f"prepare failed ({bad.phase} #{bad.index}): "
                                  + "; ".join(bad.problems),))
    if not measured:
        return StepVerdict(step.name, "BROKEN", None, None,
                           notes=("no measured runs",))
    times = [r.duration_s for r in measured]
    med = median(times)
    p = p95(times)
    outs = outlier_indexes(times)
    reliable = med >= MIN_RELIABLE_S
    notes = []
    if not reliable:
        notes.append(f"median {med * 1000:.1f}ms < 5ms: timing unreliable, "
                     "correctness only")
    if outs:
        notes.append(f"timing outliers at measured runs {list(outs)}")

    ok_flags = [r.ok for r in results]  # cold + warmup count for correctness
    if not any(ok_flags):
        first = results[0]
        notes.append("all runs failed; first: " + "; ".join(first.problems))
        return StepVerdict(step.name, "BROKEN", med, p, outs, reliable, tuple(notes))
    if not all(ok_flags):
        failed = [f"{r.phase}#{r.index}" for r in results if not r.ok]
        notes.append(f"intermittent failures: {failed}")
        return StepVerdict(step.name, "FLAKY", med, p, outs, reliable, tuple(notes))

    hashes = {r.output_hash for r in results}
    if len(hashes) > 1:
        notes.append(f"{len(hashes)} distinct output hashes across runs")
        return StepVerdict(step.name, "NONDETERMINISTIC", med, p, outs,
                           reliable, tuple(notes))
    if reliable and p > step.budget_s:
        notes.append(f"p95 {p:.2f}s > budget {step.budget_s:.2f}s")
        return StepVerdict(step.name, "OVER_BUDGET", med, p, outs,
                           reliable, tuple(notes))
    return StepVerdict(step.name, "PASS", med, p, outs, reliable, tuple(notes))


def _hash_run(step: Step, workdir: str, stdout: str) -> str:
    text = stdout.replace(workdir, "<ROOT>")
    for pattern in step.normalize:
        text = re.sub(pattern, "<NORM>", text)
    h = hashlib.sha256(text.encode("utf-8"))
    for rel in step.hash_files:
        path = os.path.join(workdir, rel)
        h.update(rel.encode("utf-8"))
        if os.path.exists(path):
            with open(path, "rb") as fh:
                h.update(fh.read())
        else:
            h.update(b"<missing>")
    return h.hexdigest()


def subprocess_runner(root: str, python: str = "python3"):
    """Real runner: fresh copy of root per run, timed subprocess."""
    def run(step: Step, phase: str, index: int) -> RunResult:
        workdir = tempfile.mkdtemp(prefix="rehearsal-")
        try:
            try:
                shutil.copytree(
                    root, workdir, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            except OSError as exc:
                return RunResult(step.name, phase, index, False, None, 0.0,
                                 "", (f"copytree: {exc}",), prepare_failed=True)
            start = time.perf_counter()
            try:
                proc = subprocess.run(
                    [python, *step.argv], cwd=workdir,
                    capture_output=True, text=True, timeout=step.budget_s * 4 + 30)
                duration = time.perf_counter() - start
                exit_code = proc.returncode
                stdout = proc.stdout
                stderr = proc.stderr
            except subprocess.TimeoutExpired:
                duration = time.perf_counter() - start
                return RunResult(step.name, phase, index, False, None, duration,
                                 "", (f"timeout after {duration:.1f}s",))
            problems = []
            if exit_code != 0:
                problems.append(f"exit {exit_code}: {stderr.strip()[:200]}")
            for marker in step.markers:
                if marker not in stdout:
                    problems.append(f"marker missing: {marker!r}")
            for rel in step.output_files:
                if not os.path.exists(os.path.join(workdir, rel)):
                    problems.append(f"output missing: {rel}")
            return RunResult(step.name, phase, index, not problems, exit_code,
                             duration, _hash_run(step, workdir, stdout),
                             tuple(problems))
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
    return run


def run_rehearsal(steps, runner, runs: int = 5, warmups: int = 1):
    """Cold run + warmups + measured runs per step; returns verdicts."""
    if runs < 3:
        raise ValueError("runs must be >= 3 for a meaningful p95/outlier read")
    verdicts = []
    all_results = {}
    for step in steps:
        results = [runner(step, "cold", 0)]
        results += [runner(step, "warmup", i) for i in range(warmups)]
        results += [runner(step, "measured", i) for i in range(runs)]
        all_results[step.name] = results
        verdicts.append(evaluate_step(step, results))
    return verdicts, all_results


def gate_passes(verdicts) -> bool:
    return all(v.status == "PASS" for v in verdicts)


def format_report(verdicts) -> str:
    lines = []
    total_median = 0.0
    for v in verdicts:
        med = f"{v.median_s:.2f}s" if v.median_s is not None else "-"
        p = f"{v.p95_s:.2f}s" if v.p95_s is not None else "-"
        lines.append(f"{v.status:<16} {v.step:<22} median {med}  p95 {p}")
        for note in v.notes:
            lines.append(f"                 note: {note}")
        if v.median_s is not None:
            total_median += v.median_s
    lines.append(f"estimated demo wall time (sum of medians): {total_median:.2f}s")
    lines.append("REHEARSAL GATE: " + ("PASS" if gate_passes(verdicts) else "FAIL"))
    return "\n".join(lines)
