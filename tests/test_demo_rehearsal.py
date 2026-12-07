"""Rehearsal gate tests: statistics, classification, real subprocess."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from demo_rehearsal import (  # noqa: E402
    RunResult, Step, evaluate_step, gate_passes, median,
    outlier_indexes, p95, run_rehearsal, subprocess_runner,
)

STEP = Step("demo", ("x.py",), budget_s=2.0, markers=("OK",))


def rr(phase, i, ok=True, dur=0.5, h="h1", problems=(), prep=False):
    return RunResult("demo", phase, i, ok, 0 if ok else 1, dur, h,
                     problems, prep)


def measured(n=5, **kw):
    return [rr("measured", i, **kw) for i in range(n)]


class TestStatistics(unittest.TestCase):
    def test_median_and_p95(self):
        self.assertEqual(median([1.0, 3.0]), 2.0)
        self.assertEqual(p95([1.0]), 1.0)
        self.assertEqual(p95([float(i) for i in range(1, 21)]), 19.0)
        self.assertEqual(p95([0.1, 0.2, 9.0]), 9.0)  # small n: p95 is max

    def test_outliers_mad_zero(self):
        # hyperfine's own MAD==0 case: identical values + one deviant
        self.assertEqual(outlier_indexes([10.0] * 7 + [100.0]), (7,))
        self.assertEqual(outlier_indexes([10.0] * 7 + [100.0, 100.0]), (7, 8))

    def test_outliers_low_variance_and_small(self):
        self.assertEqual(outlier_indexes([-0.2, 0.0, 0.2]), ())
        self.assertEqual(outlier_indexes([1000.0, 0.0]), ())  # n<3: no call
        self.assertEqual(outlier_indexes([0.5, 0.30, 0.29, 0.31, 0.30]), (0,))


class TestClassification(unittest.TestCase):
    def test_pass_stable(self):
        v = evaluate_step(STEP, [rr("cold", 0)] + measured())
        self.assertEqual(v.status, "PASS")
        self.assertEqual(v.median_s, 0.5)

    def test_flaky_one_measured_failure(self):
        results = measured()
        results[2] = rr("measured", 2, ok=False, problems=("exit 1",))
        self.assertEqual(evaluate_step(STEP, results).status, "FLAKY")

    def test_cold_failure_counts_as_flaky(self):
        results = [rr("cold", 0, ok=False, problems=("exit 1",))] + measured()
        v = evaluate_step(STEP, results)
        self.assertEqual(v.status, "FLAKY")
        self.assertIn("cold#0", v.notes[-1])

    def test_broken_all_fail(self):
        results = [rr("cold", 0, ok=False, problems=("exit 1",))]
        results += [rr("measured", i, ok=False, problems=("exit 1",))
                    for i in range(3)]
        self.assertEqual(evaluate_step(STEP, results).status, "BROKEN")

    def test_nondeterministic_hash(self):
        results = measured()
        results[1] = rr("measured", 1, h="h2")
        self.assertEqual(evaluate_step(STEP, results).status, "NONDETERMINISTIC")

    def test_over_budget_p95(self):
        results = [rr("measured", i, dur=d)
                   for i, d in enumerate([0.5, 0.5, 0.5, 0.5, 3.0])]
        self.assertEqual(evaluate_step(STEP, results).status, "OVER_BUDGET")

    def test_outlier_reported_but_passes_with_enough_runs(self):
        # n=20: one 1.9s deviant is an outlier yet p95 (19th) stays in budget
        times = [0.5] * 18 + [0.6, 1.9]
        results = [rr("measured", i, dur=d) for i, d in enumerate(times)]
        v = evaluate_step(STEP, results)
        self.assertEqual(v.status, "PASS")
        # MAD == 0 (18 identical medians): every deviant is an outlier
        self.assertEqual(v.outliers, (18, 19))

    def test_prepare_failed_is_distinct(self):
        results = measured() + [rr("warmup", 0, ok=False, prep=True,
                                   problems=("copytree: boom",))]
        self.assertEqual(evaluate_step(STEP, results).status, "PREPARE_FAILED")

    def test_fast_step_timing_unreliable_but_passes(self):
        results = [rr("measured", i, dur=0.001) for i in range(3)]
        v = evaluate_step(STEP, results)
        self.assertEqual(v.status, "PASS")
        self.assertFalse(v.timing_reliable)

    def test_runs_floor(self):
        with self.assertRaises(ValueError):
            run_rehearsal([STEP], lambda s, p, i: rr(p, i), runs=2)


class TestRealRunner(unittest.TestCase):
    def test_subprocess_step_passes_and_marker_gate(self):
        import tempfile
        with tempfile.TemporaryDirectory() as root:
            with open(os.path.join(root, "x.py"), "w") as fh:
                fh.write("print('OK demo')\n")
            step = Step("demo", ("x.py",), budget_s=10.0, markers=("OK",))
            verdicts, _ = run_rehearsal(
                [step], subprocess_runner(root, python=sys.executable),
                runs=3, warmups=1)
            self.assertTrue(gate_passes(verdicts), verdicts)

            bad = Step("demo", ("x.py",), budget_s=10.0, markers=("NOPE",))
            verdicts, _ = run_rehearsal(
                [bad], subprocess_runner(root, python=sys.executable),
                runs=3, warmups=0)
            self.assertEqual(verdicts[0].status, "BROKEN")


if __name__ == "__main__":
    unittest.main()
