"""尽调核心 v5 测试 (2026-12-05 11:00 轮)。

覆盖: 三态评分与边界、undefined 语义 (缺证据不当低风险)、显式
default 结论、决策记录重放确定性、Refine 式奖励门控 (达标短路/
点名反馈/未达标不发布/fail_count)、矛盾措辞拦截、v4 数据面集成。
"""
import os
import sys
import tempfile
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, "..", "src"))

from diligence_core import (  # noqa: E402
    build_diligence, build_diligence_v5, evaluate_rubric,
    ingest_extended, narrative_reward, replay_diligence_v5)
from durable_plane import DurablePlane, DurableSnapshotStore  # noqa: E402
from grounded_report import DataError, FactStore  # noqa: E402


def payload(price=100.0, mcap=5e9, fdv=6e9, vol=8e8, c24=2.0, c7=5.0,
            ath=-30.0, circ=5e7, total=6e7, rank=20):
    from datetime import datetime, timezone
    md = {"current_price": {"usd": price},
          "last_updated": datetime.now(timezone.utc).isoformat()}
    if mcap is not None:
        md["market_cap"] = {"usd": mcap}
    if fdv is not None:
        md["fully_diluted_valuation"] = {"usd": fdv}
    if vol is not None:
        md["total_volume"] = {"usd": vol}
    if c24 is not None:
        md["price_change_percentage_24h"] = c24
    if c7 is not None:
        md["price_change_percentage_7d"] = c7
    if ath is not None:
        md["ath_change_percentage"] = {"usd": ath}
    if circ is not None:
        md["circulating_supply"] = circ
    if total is not None:
        md["total_supply"] = total
    if rank is not None:
        md["market_cap_rank"] = rank
    return {"id": "testcoin", "symbol": "tst", "market_data": md}


def decide(p):
    store = FactStore()
    missing = ingest_extended(p, store)
    return evaluate_rubric(store, missing, "testcoin"), store, missing


def dim(decision, name):
    return next(d for d in decision.dimensions if d.name == name)


CLEAN = ("现价 {{price_usd}}, 市值 {{market_cap_usd}}, "
         "二十四小时成交额 {{volume_24h_usd}}。")


def clean_llm(feedback, context):
    return CLEAN


class RubricTest(unittest.TestCase):
    def test_full_healthy(self):
        d, _, _ = decide(payload())
        self.assertEqual(d.verdict, "RELATIVELY_HEALTHY")
        self.assertEqual(d.coverage, 1.0)
        # liq 8e8/5e9=0.16->10; dil 5/6=.833->10; vol |2|->15;
        # size 5e9->10; dd 30->20; composite=(30+30+30+20+40)/12=12.5
        self.assertAlmostEqual(d.composite, 12.5)

    def test_missing_fdv_undefined_not_low_risk(self):
        d, _, missing = decide(payload(fdv=None))
        dil = dim(d, "dilution")
        self.assertEqual(dil.state, "undefined")
        self.assertIsNone(dil.points)
        self.assertIn("fdv_usd", missing)
        self.assertAlmostEqual(d.coverage, 9 / 12)
        # undefined 不进综合分分母: 其余四维同健康样本
        self.assertAlmostEqual(d.composite, (30 + 30 + 20 + 40) / 9)

    def test_thin_coverage_caps_healthy(self):
        # 缺 FDV+ATH: coverage 7/12=0.583, 综合分低也不许报健康
        d, _, _ = decide(payload(fdv=None, ath=None))
        self.assertAlmostEqual(d.coverage, 7 / 12)
        self.assertLess(d.composite, 25.0)
        self.assertEqual(d.verdict, "WATCH")
        self.assertIn("R7", d.rule_fired)

    def test_missing_mcap_insufficient_data(self):
        d, _, _ = decide(payload(mcap=None))
        self.assertEqual(d.verdict, "INSUFFICIENT_DATA")
        self.assertIn("R1", d.rule_fired)
        self.assertLess(d.coverage, 0.5)

    def test_missing_price_data_error(self):
        p = payload()
        p["market_data"]["current_price"] = {}
        with self.assertRaises(DataError):
            decide(p)

    def test_negative_volume_data_error(self):
        with self.assertRaises(DataError):
            decide(payload(vol=-5.0))

    def test_two_severe_high_risk(self):
        # 流动性薄弱 (1e6/5e7=0.02) + 稀释压力高 (5e7/5e8=0.1), 其余温和
        d, _, _ = decide(payload(mcap=5e7, fdv=5e8, vol=1e6, c24=1.0,
                                 c7=2.0, ath=-10.0))
        self.assertEqual(dim(d, "liquidity").points, 85.0)
        self.assertEqual(dim(d, "dilution").points, 85.0)
        self.assertEqual(d.verdict, "HIGH_RISK")
        self.assertIn("R2", d.rule_fired)

    def test_single_severe_caps_at_caution(self):
        # 只有稀释严重, 综合分不高 -> 封顶谨慎 (R4)
        d, _, _ = decide(payload(fdv=2e10))  # 5e9/2e10=0.25
        self.assertEqual(dim(d, "dilution").points, 85.0)
        self.assertEqual(d.verdict, "CAUTION")
        self.assertIn("R4", d.rule_fired)

    def test_band_boundaries(self):
        # 量市比恰 0.03 -> 薄弱 (<= 归入更险一档, 保守方向)
        d, _, _ = decide(payload(mcap=1e9, vol=3e7))
        self.assertEqual(dim(d, "liquidity").band, "流动性薄弱")
        d, _, _ = decide(payload(mcap=1e9, vol=3.01e7))
        self.assertEqual(dim(d, "liquidity").band, "流动性一般")
        # 市值/FDV 恰 0.5 -> 稀释压力高; 0.8 -> 中等
        d, _, _ = decide(payload(mcap=1e9, fdv=2e9))
        self.assertEqual(dim(d, "dilution").band, "稀释压力高")
        d, _, _ = decide(payload(mcap=8e8, fdv=1e9))
        self.assertEqual(dim(d, "dilution").band, "稀释压力中等")
        # |24h| 恰 30 -> 波动高; 30.01 -> 波动极高
        d, _, _ = decide(payload(c24=30.0, c7=1.0))
        self.assertEqual(dim(d, "volatility").band, "波动高")
        d, _, _ = decide(payload(c24=30.01, c7=1.0))
        self.assertEqual(dim(d, "volatility").band, "波动极高")
        # 市值恰 1e7 -> 微盘
        d, _, _ = decide(payload(mcap=1e7, fdv=1.2e7, vol=2e6))
        self.assertEqual(dim(d, "size").band, "微盘")

    def test_zero_mcap_denominator_guard(self):
        d, _, _ = decide(payload(mcap=0.0))
        self.assertEqual(dim(d, "liquidity").state, "undefined")
        self.assertEqual(dim(d, "dilution").state, "undefined")
        self.assertEqual(dim(d, "size").band, "微盘")

    def test_volatility_7d_only(self):
        d, _, _ = decide(payload(c24=None, c7=-70.0))
        v = dim(d, "volatility")
        self.assertEqual(v.state, "scored")
        self.assertEqual(v.band, "波动极高")
        self.assertEqual(v.evidence, ["change_7d_pct"])

    def test_decision_replay_deterministic(self):
        d1, _, _ = decide(payload(fdv=None))
        d2, _, _ = decide(payload(fdv=None))
        r1, r2 = d1.to_record(), d2.to_record()
        for k in ("decision_id", "timestamp_wall"):
            r1.pop(k)
            r2.pop(k)
        self.assertEqual(r1, r2)
        self.assertEqual(r1["rubric_version"], "longtail-rubric-1.1.0")
        self.assertIn("fdv_usd", r1["missing_facts"])


class NarrativeTest(unittest.TestCase):
    def test_clean_first_attempt_publishes(self):
        out = build_diligence(payload(), "testcoin", clean_llm)
        self.assertFalse(out["abstained"])
        self.assertIn("相对健康", out["text"])
        self.assertEqual(len(out["narrative_attempts"]), 1)
        self.assertTrue(out["anchors"])

    def test_bare_number_feedback_then_fix(self):
        calls = []

        def llm(feedback, context):
            calls.append(feedback)
            if len(calls) == 1:
                return "现价 100 美元, 市值 {{market_cap_usd}}, 成交 {{volume_24h_usd}}。"
            return CLEAN

        out = build_diligence(payload(), "testcoin", llm)
        self.assertFalse(out["abstained"])
        self.assertEqual(len(out["narrative_attempts"]), 2)
        self.assertIn("grounding", calls[1])  # 反馈点名违规种类

    def test_never_clean_abstains_best_not_published(self):
        def llm(feedback, context):
            return "现价 100 美元, 市值 {{market_cap_usd}}, 成交 {{volume_24h_usd}}。"

        out = build_diligence(payload(), "testcoin", llm)
        self.assertTrue(out["abstained"])
        self.assertNotIn("text", out)  # DSPy 陷阱: 未达标最优不发布
        self.assertEqual(len(out["failed_attempts"]), 3)
        self.assertIn("decision", out)  # 结论仍可审计

    def test_band_contradiction_blocked(self):
        calls = []

        def llm(feedback, context):
            calls.append(feedback)
            if len(calls) == 1:
                return ("流动性充足。现价 {{price_usd}}, 市值 {{market_cap_usd}}, "
                        "成交 {{volume_24h_usd}}。")
            return CLEAN

        # 实际流动性薄弱: 量市比 1e6/5e7=0.02
        out = build_diligence(payload(mcap=5e7, fdv=6e7, vol=1e6),
                              "testcoin", llm)
        self.assertFalse(out["abstained"])
        self.assertIn("band_contradiction", calls[1])
        self.assertIn("流动性薄弱", calls[1])

    def test_verdict_contradiction_blocked(self):
        def llm(feedback, context):
            return ("这是一个低风险标的。现价 {{price_usd}}, "
                    "市值 {{market_cap_usd}}, 成交 {{volume_24h_usd}}。")

        out = build_diligence(payload(mcap=5e7, fdv=5e8, vol=1e6),
                              "testcoin", llm)
        self.assertTrue(out["abstained"])  # 高风险结论下写低风险, 三轮不改 -> 弃权
        kinds = [v["kind"] for a in out["failed_attempts"]
                 for v in a.get("violations", [])]
        self.assertIn("verdict_contradiction", kinds)

    def test_too_few_evidence_refs(self):
        def llm(feedback, context):
            return "现价 {{price_usd}}。"

        out = build_diligence(payload(), "testcoin", llm)
        self.assertTrue(out["abstained"])
        kinds = [v["kind"] for a in out["failed_attempts"]
                 for v in a.get("violations", [])]
        self.assertIn("evidence_refs", kinds)

    def test_malformed_placeholder_blocked(self):
        # 单花括号 {fact_id} 不渲染: 数字静默丢失, 必须当 grounding 违规
        def llm(feedback, context):
            return ("现价 {price_usd}, 市值 {{market_cap_usd}}, "
                    "成交 {{volume_24h_usd}}。")

        out = build_diligence(payload(), "testcoin", llm)
        self.assertTrue(out["abstained"])
        reasons = [v["reason"] for a in out["failed_attempts"]
                   for v in a.get("violations", [])]
        self.assertTrue(any("畸形占位符" in r for r in reasons))

    def test_subcent_price_renders_significant_digits(self):
        out = build_diligence(payload(price=0.00001234), "testcoin",
                              clean_llm)
        self.assertFalse(out["abstained"])
        # 2026-12-05 21:30 轮: 亚分价改定点渲染 (科学计数法录屏不可读),
        # 有效数字不变: 1.234e-05 -> 0.00001234
        self.assertIn("$0.00001234", out["text"])
        self.assertNotIn("e-05", out["text"])
        # 定点渲染含 "$0.00" 子串, 退化渲染须用正则判: $0.00 后不跟数字
        self.assertNotRegex(out["text"], r"\$0\.00(?![0-9])")

    def test_llm_errors_fail_count(self):
        def llm(feedback, context):
            raise RuntimeError("upstream down")

        out = build_diligence(payload(), "testcoin", llm)
        self.assertTrue(out["abstained"])
        self.assertEqual(out["reason"], "llm_unavailable")
        self.assertEqual(len(out["failed_attempts"]), 2)  # fail_count=2 提前停

    def test_reward_graded(self):
        d, store, _ = decide(payload())
        store.add_raw("coverage_pct", d.coverage * 100, "pct", "rubric:t")
        store.add_raw("risk_composite", d.composite, "count", "rubric:t")
        r_clean, _ = narrative_reward(CLEAN, store, d)
        r_bare, _ = narrative_reward("现价 100 美元。", store, d)
        self.assertEqual(r_clean, 1.0)
        self.assertLess(r_bare, r_clean)

    def test_insufficient_data_still_publishes(self):
        # 数据不足是已定义结论 (default), 不是弃权: 报告照常发布并明说
        def llm(feedback, context):
            return ("现价 {{price_usd}}, 二十四小时涨跌 {{change_24h_pct}}, "
                    "距历史高点 {{ath_change_pct}}。市值等关键数据缺失。")

        out = build_diligence(payload(mcap=None, fdv=None, vol=None),
                              "testcoin", llm)
        self.assertFalse(out["abstained"])
        self.assertIn("数据不足", out["text"])
        self.assertEqual(out["decision"]["verdict"], "INSUFFICIENT_DATA")


class IntegrationTest(unittest.TestCase):
    def test_v5_plane_end_to_end_and_replay(self):
        with tempfile.TemporaryDirectory() as td:
            store = DurableSnapshotStore(os.path.join(td, "snap.db"))
            plane = DurablePlane(lambda key: payload(fdv=None), store)
            try:
                out = build_diligence_v5(plane, "testcoin", clean_llm)
                self.assertFalse(out["abstained"])
                self.assertEqual(out["decision"]["snapshot_id"],
                                 out["snapshot_id"])
                # FDV 缺失 -> coverage 0.75 <1.0, 健康结论封顶 WATCH (v6)
                self.assertEqual(out["decision"]["verdict"], "WATCH")
                self.assertIn("fdv_usd", out["decision"]["missing_facts"])
                replay = replay_diligence_v5(plane, out["snapshot_id"],
                                             clean_llm)
                self.assertEqual(replay["text"], out["text"])
                self.assertEqual(replay["decision"]["verdict"],
                                 out["decision"]["verdict"])
                self.assertEqual(replay["decision"]["composite"],
                                 out["decision"]["composite"])
            finally:
                store.close()


class V6HardeningTest(unittest.TestCase):
    """2026-12-05 天秤 Opus 5.5 审校后 14 条改进的回归测试。"""

    def test_nan_inf_rejected(self):
        for bad in (float("nan"), float("inf")):
            with self.assertRaises(DataError):
                build_diligence(payload(vol=bad), "k", clean_llm)
        with self.assertRaises(DataError):
            build_diligence(payload(price=float("nan")), "k", clean_llm)

    def test_missing_fdv_caps_healthy(self):
        d = decide(payload(fdv=None))[0]
        self.assertEqual(d.coverage, 0.75)
        self.assertEqual(d.verdict, "WATCH")

    def test_wash_volume_is_severe(self):
        d = decide(payload(vol=6e9))[0]
        liq = d.dimensions[0]
        self.assertEqual(liq.band, "量市比异常")
        self.assertTrue(liq.severe)
        self.assertEqual(d.verdict, "CAUTION")

    def test_size_top_band_is_severe(self):
        d = decide(payload(mcap=5e6, vol=8e5, fdv=6e6))[0]
        size = [x for x in d.dimensions if x.name == "size"][0]
        self.assertTrue(size.severe)
        self.assertEqual(d.verdict, "CAUTION")

    def test_low_coverage_downgrades_high_risk(self):
        # coverage 0.5 (liq+dd severe, 其余 undefined) -> CAUTION 非 HIGH_RISK
        d = decide(payload(c24=-50.0, ath=-99.0, vol=None, fdv=None,
                             mcap=5e8))[0]
        self.assertEqual(d.coverage, 0.5)
        self.assertEqual(d.verdict, "CAUTION")

    def test_extreme_scored_flagged(self):
        # 只有 vol+dd 已评分且极端, coverage 0.333 -> 信号不得被吞没
        d = decide(payload(c24=-50.0, ath=-99.0, mcap=None, fdv=None,
                             vol=None))[0]
        self.assertEqual(d.verdict, "INSUFFICIENT_DATA")
        self.assertTrue(d.extreme_scored)

    def test_spec_placeholder_blocked(self):
        out = build_diligence(payload(price=0.0049), "k",
                              lambda f, c: "价格 {{price_usd:.0f}} 元,"
                              "{{volume_to_mcap}} {{mcap_to_fdv}} "
                              "{{risk_composite}}。")
        self.assertTrue(out["abstained"])

    def test_chinese_numeral_blocked(self):
        out = build_diligence(payload(), "k",
                              lambda f, c: "市值一百四十亿,量市比 "
                              "{{volume_to_mcap}},市值占比 {{mcap_to_fdv}},"
                              "风险分 {{risk_composite}}。")
        self.assertTrue(out["abstained"])

    def test_undefined_band_assertion_blocked(self):
        out = build_diligence(payload(fdv=None), "k",
                              lambda f, c: "稀释压力低,量市比 "
                              "{{volume_to_mcap}},价格 {{price_usd}},"
                              "风险分 {{risk_composite}}。")
        self.assertTrue(out["abstained"])

    def test_negation_not_contradiction(self):
        out = build_diligence(payload(vol=1e6), "k",
                              lambda f, c: "流动性并不薄弱,量市比 "
                              "{{volume_to_mcap}},价格 {{price_usd}},"
                              "风险分 {{risk_composite}}。")
        self.assertFalse(out["abstained"])

    def test_refs_must_include_scored_evidence(self):
        out = build_diligence(payload(), "k",
                              lambda f, c: "现价 {{price_usd}},覆盖率 "
                              "{{coverage_pct}},综合分 {{risk_composite}}。")
        self.assertTrue(out["abstained"])

    def test_malformed_placeholders_blocked(self):
        for tpl in ("价格 {foo},{{volume_to_mcap}} {{mcap_to_fdv}} "
                    "{{risk_composite}}。",
                    "价格 {{{price_usd}}},{{volume_to_mcap}} "
                    "{{mcap_to_fdv}} {{risk_composite}}。"):
            out = build_diligence(payload(), "k", lambda f, c, t=tpl: t)
            self.assertTrue(out["abstained"], tpl)

    def test_input_ranges(self):
        for kw in (dict(ath=5.0), dict(c24=-150.0), dict(circ=-1.0)):
            with self.assertRaises(DataError, msg=str(kw)):
                build_diligence(payload(**kw), "k", clean_llm)

    def test_mcap_over_fdv_dilution_undefined(self):
        d = decide(payload(mcap=2e9, fdv=1e9))[0]
        dil = [x for x in d.dimensions if x.name == "dilution"][0]
        self.assertEqual(dil.state, "undefined")

    def test_non_dict_field_dataerror(self):
        bad = payload()
        bad["market_data"]["current_price"] = "oops"
        with self.assertRaises(DataError):
            build_diligence(bad, "k", clean_llm)

    def test_max_attempts_zero_abstains(self):
        from diligence_core import refine_narrative
        store = FactStore()
        missing = ingest_extended(payload(), store)
        d = evaluate_rubric(store, missing, "k")
        out = refine_narrative(clean_llm, store, d, max_attempts=0)
        self.assertTrue(out["abstained"])

    def test_composite_display_one_decimal(self):
        out = build_diligence(payload(c24=20.0), "k", clean_llm)
        self.assertFalse(out["abstained"])
        import re as _re
        m = _re.search(r"综合风险分 ([0-9.]+)", out["text"])
        self.assertIsNotNone(m)
        self.assertIn(".", m.group(1))

    def test_decision_id_deterministic(self):
        d1 = decide(payload())[0]
        d2 = decide(payload())[0]
        self.assertEqual(d1.decision_id, d2.decision_id)


if __name__ == "__main__":
    unittest.main()
