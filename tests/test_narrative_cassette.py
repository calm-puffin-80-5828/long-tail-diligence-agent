"""叙述磁带 (record/replay) 测试 (2026-12-06 21:30 轮)。

学 kevin1024/vcrpy 的录制模式与失败关闭语义 + promptfoo 的
缓存键绑定 (provider 前缀 + 全输入哈希): 真实 LLM 叙述录制一次,
录屏/冷启动/评委复核时确定性回放, 永不依赖实时免费链。

覆盖: 键绑定 (feedback/context/model/prompt_version 任一变化即
不同键)、录制-回放往返、none 模式未命中点名失败且不调内层、
once 模式已有磁带拒绝实时调用、all 模式覆盖、响应哈希与键
绑定损坏 fail-closed、空响应/内层异常不录制、出厂磁带驱动
真实 BONK 载荷构建不弃权。
"""
import json
import os
import sys
import tempfile
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, "..", "src"))

from narrative_cassette import (  # noqa: E402
    CassetteCorrupt, CassetteMiss, NarrativeCassette, cassette_key,
    replay_only)
from diligence_core import build_diligence  # noqa: E402

CTX = {
    "verdict_label": "Caution",
    "dimensions": [
        {"name": "liquidity", "state": "scored", "band": "thin liquidity",
         "evidence": ["volume_to_mcap"]},
    ],
    "fact_ids": ["price_usd", "market_cap_usd", "volume_to_mcap"],
    "missing_facts": [],
}
MODEL = "test-model-1"
PV = "prompt-v1"
GOOD = "Price {{price_usd}}, market cap {{market_cap_usd}}, volume-to-market-cap {{volume_to_mcap}}."


def raiser(feedback, context):
    raise AssertionError("inner llm must not be called in replay")


class CassetteKeyTests(unittest.TestCase):
    def test_key_binds_every_input(self):
        base = cassette_key("", CTX, MODEL, PV)
        self.assertEqual(len(base), 64)
        self.assertNotEqual(base, cassette_key("fb", CTX, MODEL, PV))
        ctx2 = dict(CTX, verdict_label="Watch")
        self.assertNotEqual(base, cassette_key("", ctx2, MODEL, PV))
        self.assertNotEqual(base, cassette_key("", CTX, "other", PV))
        self.assertNotEqual(base, cassette_key("", CTX, MODEL, "prompt-v2"))

    def test_key_ignores_dict_key_order(self):
        shuffled = {k: CTX[k] for k in reversed(list(CTX))}
        self.assertEqual(cassette_key("", CTX, MODEL, PV),
                         cassette_key("", shuffled, MODEL, PV))


class RecordReplayTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "cassette.json")

    def tearDown(self):
        self.tmp.cleanup()

    def _record(self, mode="new_episodes"):
        cas = NarrativeCassette(self.path, mode=mode, model_label=MODEL,
                                prompt_version=PV)
        calls = []

        def live(feedback, context):
            calls.append(feedback)
            return GOOD

        out = cas.wrap(live)("", CTX)
        return cas, calls, out

    def test_record_then_replay_identical(self):
        cas, calls, out = self._record()
        self.assertEqual(out, GOOD)
        self.assertEqual(cas.stats["recorded"], 1)
        replay = NarrativeCassette(self.path, mode="none",
                                   model_label=MODEL, prompt_version=PV)
        self.assertEqual(replay_only(replay)("", CTX), GOOD)
        self.assertEqual(replay.stats["hits"], 1)

    def test_miss_in_none_mode_fails_closed_by_name(self):
        replay = NarrativeCassette(self.path, mode="none",
                                   model_label=MODEL, prompt_version=PV)
        with self.assertRaises(CassetteMiss) as cm:
            replay_only(replay)("", CTX)
        self.assertIn(cassette_key("", CTX, MODEL, PV)[:12], str(cm.exception))

    def test_once_mode_with_existing_file_refuses_live(self):
        self._record()
        cas = NarrativeCassette(self.path, mode="once", model_label=MODEL,
                                prompt_version=PV)
        with self.assertRaises(CassetteMiss):
            cas.wrap(raiser)("different feedback", CTX)

    def test_once_mode_without_file_records(self):
        cas = NarrativeCassette(self.path, mode="once", model_label=MODEL,
                                prompt_version=PV)
        self.assertEqual(cas.wrap(lambda f, c: GOOD)("", CTX), GOOD)
        self.assertTrue(os.path.exists(self.path))

    def test_all_mode_always_calls_inner_and_overwrites(self):
        self._record()
        cas = NarrativeCassette(self.path, mode="all", model_label=MODEL,
                                prompt_version=PV)
        out = cas.wrap(lambda f, c: "New draft {{price_usd}}")("", CTX)
        self.assertEqual(out, "New draft {{price_usd}}")
        replay = NarrativeCassette(self.path, mode="none",
                                   model_label=MODEL, prompt_version=PV)
        self.assertEqual(replay_only(replay)("", CTX), "New draft {{price_usd}}")

    def test_refine_trajectory_replays_in_sequence(self):
        def live(feedback, context):
            return "Bad draft 140 dollars" if feedback == "" else GOOD

        cas = NarrativeCassette(self.path, mode="new_episodes",
                                model_label=MODEL, prompt_version=PV)
        wrapped = cas.wrap(live)
        self.assertEqual(wrapped("", CTX), "Bad draft 140 dollars")
        self.assertEqual(wrapped("violation feedback", CTX), GOOD)
        replay = NarrativeCassette(self.path, mode="none",
                                   model_label=MODEL, prompt_version=PV)
        rw = replay_only(replay)
        self.assertEqual(rw("", CTX), "Bad draft 140 dollars")
        self.assertEqual(rw("violation feedback", CTX), GOOD)
        self.assertEqual(replay.stats["hits"], 2)

    def test_empty_response_is_not_recorded(self):
        cas = NarrativeCassette(self.path, mode="new_episodes",
                                model_label=MODEL, prompt_version=PV)
        with self.assertRaises(ValueError):
            cas.wrap(lambda f, c: "   ")("", CTX)
        replay = NarrativeCassette(self.path, mode="none",
                                   model_label=MODEL, prompt_version=PV)
        with self.assertRaises(CassetteMiss):
            replay_only(replay)("", CTX)

    def test_inner_exception_propagates_and_records_nothing(self):
        def boom(feedback, context):
            raise RuntimeError("provider down")

        cas = NarrativeCassette(self.path, mode="new_episodes",
                                model_label=MODEL, prompt_version=PV)
        with self.assertRaises(RuntimeError):
            cas.wrap(boom)("", CTX)
        self.assertEqual(cas.stats["recorded"], 0)

    def test_unknown_mode_rejected(self):
        with self.assertRaises(ValueError):
            NarrativeCassette(self.path, mode="sometimes",
                              model_label=MODEL, prompt_version=PV)


class CorruptionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "cassette.json")
        cas = NarrativeCassette(self.path, mode="new_episodes",
                                model_label=MODEL, prompt_version=PV)
        cas.wrap(lambda f, c: GOOD)("", CTX)

    def tearDown(self):
        self.tmp.cleanup()

    def _edit(self, fn):
        with open(self.path, encoding="utf-8") as f:
            data = json.load(f)
        fn(data)
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)

    def test_tampered_response_fails_closed(self):
        def edit(data):
            entry = next(iter(data["entries"].values()))
            entry["response"] = "Tampered draft {{price_usd}}"
        self._edit(edit)
        with self.assertRaises(CassetteCorrupt):
            NarrativeCassette(self.path, mode="none", model_label=MODEL,
                              prompt_version=PV)

    def test_tampered_feedback_breaks_key_binding(self):
        def edit(data):
            entry = next(iter(data["entries"].values()))
            entry["feedback"] = "forged feedback"
        self._edit(edit)
        with self.assertRaises(CassetteCorrupt):
            NarrativeCassette(self.path, mode="none", model_label=MODEL,
                              prompt_version=PV)

    def test_model_mismatch_fails_closed(self):
        with self.assertRaises(CassetteCorrupt):
            NarrativeCassette(self.path, mode="none",
                              model_label="other-model", prompt_version=PV)


class ShippedCassetteTests(unittest.TestCase):
    def _build(self, payload_name, key):
        root = os.path.join(_HERE, "..")
        with open(os.path.join(root, "examples", payload_name),
                  encoding="utf-8") as f:
            payload = json.load(f)
        cas = NarrativeCassette(
            os.path.join(root, "examples", "narrative_cassette.json"),
            mode="none")
        result = build_diligence(payload, key, replay_only(cas))
        self.assertFalse(result["abstained"], result.get("reason"))
        self.assertGreaterEqual(cas.stats["hits"], 1)
        return result

    def test_shipped_cassette_builds_bonk_without_abstaining(self):
        self._build("payload_bonk.json", "coingecko:/coins/bonk")

    def test_shipped_cassette_builds_solana_without_abstaining(self):
        self._build("payload_solana.json", "coingecko:/coins/solana")


if __name__ == "__main__":
    unittest.main()
