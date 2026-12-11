"""尽调服务 v6 测试 (2026-12-05 21:30 轮)。

覆盖: 规范 JSON/摘要稳定性、发布包往返验证、篡改矩阵 (改文本/
改结论重算摘要/换锚点/改溯源/换快照/降级 rubric/缺摘要)、
确定性重导不调 LLM、弃权包验证范围、HTTP 边界 (400/404/409/
413/422/先验后渲)、亚分定点渲染端到端。
"""
import copy
import json
import os
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timezone

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, "..", "src"))

from diligence_core import (  # noqa: E402
    RUBRIC_VERSION, _header, build_diligence_v5, evaluate_rubric,
    ingest_extended)
from diligence_service import (  # noqa: E402
    BUNDLE_VERSION, bundle_digest, make_bundle, render_diligence_html,
    serve_diligence, snapshot_material_from, verify_bundle)
from durable_plane import (  # noqa: E402
    DurablePlane, DurableSnapshot, DurableSnapshotStore)
from snapshot_plane import canonical_json  # noqa: E402
from grounded_report import Fact, FactStore, _format_value  # noqa: E402
from span_anchoring import render_with_anchors  # noqa: E402

WALL0 = 1_800_000_000.0


class FakeClocks:
    def __init__(self):
        self.mono = 1000.0
        self.wall = WALL0

    def clock(self):
        return self.mono

    def wall_clock(self):
        return self.wall

    def sleeper(self, seconds):
        self.mono += seconds


def iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%S.000Z")


def payload(wall=WALL0, price=0.00001234, mcap=5e7, fdv=None, vol=2e6,
            c24=-18.0, c7=-40.0, ath=-97.0):
    md = {"current_price": {"usd": price},
          "last_updated": iso(wall - 30)}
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
    return {"id": "tailcoin", "symbol": "tail", "market_data": md}


CLEAN = ("Price {{price_usd}}, market cap {{market_cap_usd}}, "
         "daily volume {{volume_24h_usd}}.")


def clean_llm(feedback, context):
    return CLEAN


def bad_llm(feedback, context):
    return "Price 12.34 dollars, an astonishing surge."  # 裸数字, 永远过不了门禁


class ServiceCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clocks = FakeClocks()
        self.store = DurableSnapshotStore(
            os.path.join(self.tmp.name, "snap.db"))
        self.payloads = {"tailcoin": payload(),
                         "othercoin": payload(price=55.0, mcap=9e9,
                                              fdv=1e10, vol=5e8,
                                              c24=1.0, c7=2.0, ath=-10.0)}
        self.plane = DurablePlane(lambda k: self.payloads[k], self.store,
                                  clock=self.clocks.clock,
                                  sleeper=self.clocks.sleeper,
                                  wall_clock=self.clocks.wall_clock)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def good_bundle(self, key="tailcoin"):
        result = build_diligence_v5(self.plane, key, clean_llm)
        self.assertFalse(result["abstained"], result)
        return make_bundle(result)


class DigestTest(ServiceCase):
    def test_key_order_invariance(self):
        b = self.good_bundle()
        shuffled = {k: b[k] for k in reversed(list(b))}
        shuffled["decision"] = {k: b["decision"][k]
                                for k in reversed(list(b["decision"]))}
        self.assertEqual(bundle_digest(b), bundle_digest(shuffled))

    def test_nan_rejected(self):
        with self.assertRaises(ValueError):
            bundle_digest({"x": float("nan")})

    def test_roundtrip_verifies(self):
        b = self.good_bundle()
        # JSON 往返后仍可验 (传输形态与内存形态同摘要)
        b2 = json.loads(json.dumps(b, ensure_ascii=False))
        verdict = verify_bundle(b2, self.plane)
        self.assertTrue(verdict["ok"], verdict)
        self.assertEqual(verdict["failures"], [])

    def test_verify_is_deterministic_and_llm_free(self):
        b = self.good_bundle()
        v1 = verify_bundle(b, self.plane)
        v2 = verify_bundle(b, self.plane)
        self.assertEqual(v1, v2)  # 同包同仓必得同结论, 无 LLM 参与


class TamperTest(ServiceCase):
    def checks_failed(self, bundle):
        verdict = verify_bundle(bundle, self.plane)
        self.assertFalse(verdict["ok"], verdict)
        return {f["check"] for f in verdict["failures"]}, verdict

    def test_text_digit_flip_caught(self):
        b = self.good_bundle()
        tampered = copy.deepcopy(b)
        tampered["text"] = tampered["text"].replace("0.00001234", "0.00001235")
        failed, verdict = self.checks_failed(tampered)
        self.assertIn("digest", failed)
        self.assertIn("narrative_anchors", failed)

    def test_verdict_flip_with_recomputed_digest_caught(self):
        # 攻击者改结论并重算摘要: 摘要层放行, 重导层必须抓住
        b = self.good_bundle()
        tampered = copy.deepcopy(b)
        tampered["decision"]["verdict"] = "RELATIVELY_HEALTHY"
        tampered["decision"]["verdict_label"] = "Relatively healthy"
        tampered["bundle_digest"] = bundle_digest(tampered)
        failed, verdict = self.checks_failed(tampered)
        self.assertNotIn("digest", failed)
        self.assertIn("rederive_decision", failed)
        details = " ".join(f["detail"] for f in verdict["failures"])
        self.assertIn("verdict", details)

    def test_anchor_swap_caught(self):
        b = self.good_bundle()
        tampered = copy.deepcopy(b)
        a0, a1 = tampered["anchors"][0], tampered["anchors"][1]
        a0["fact_id"], a1["fact_id"] = a1["fact_id"], a0["fact_id"]
        tampered["bundle_digest"] = bundle_digest(tampered)
        failed, _ = self.checks_failed(tampered)
        self.assertIn("narrative_anchors", failed)

    def test_provenance_edit_caught(self):
        b = self.good_bundle()
        tampered = copy.deepcopy(b)
        tampered["provenance"][0]["value"] = 999999.0
        tampered["bundle_digest"] = bundle_digest(tampered)
        failed, _ = self.checks_failed(tampered)
        self.assertIn("narrative_anchors", failed)

    def test_snapshot_swap_caught(self):
        # 把 othercoin 的快照 id 安到 tailcoin 的包上
        b = self.good_bundle("tailcoin")
        other = self.good_bundle("othercoin")
        tampered = copy.deepcopy(b)
        tampered["snapshot_id"] = other["snapshot_id"]
        tampered["bundle_digest"] = bundle_digest(tampered)
        failed, _ = self.checks_failed(tampered)
        self.assertTrue(failed & {"snapshot_binding", "rederive_decision"})

    def test_rubric_downgrade_rejected(self):
        b = self.good_bundle()
        tampered = copy.deepcopy(b)
        tampered["decision"]["rubric_version"] = "longtail-rubric-0.9.0"
        tampered["bundle_digest"] = bundle_digest(tampered)
        failed, _ = self.checks_failed(tampered)
        self.assertIn("structure", failed)

    def test_missing_digest_rejected(self):
        b = self.good_bundle()
        tampered = copy.deepcopy(b)
        del tampered["bundle_digest"]
        failed, _ = self.checks_failed(tampered)
        self.assertIn("structure", failed)

    def test_unknown_bundle_version_rejected(self):
        b = self.good_bundle()
        tampered = copy.deepcopy(b)
        tampered["bundle_version"] = "longtail-bundle-99"
        failed, _ = self.checks_failed(tampered)
        self.assertIn("structure", failed)

    def _forge_bundle(self, narrative_template):
        """攻击者视角造包: 有快照与代码, 绕过生产门禁直接渲染造包。"""
        snap = self.plane.fetch("tailcoin", "price")
        store = FactStore()
        missing = ingest_extended(snap.payload, store)
        decision = evaluate_rubric(store, missing, "tailcoin",
                                   snap.snapshot_id)
        store.add_raw("coverage_pct", decision.coverage * 100.0, "pct",
                      f"rubric:{RUBRIC_VERSION}")
        if decision.composite is not None:
            store.add_raw("risk_composite", decision.composite, "score",
                          f"rubric:{RUBRIC_VERSION}")
        text, anchors = render_with_anchors(
            _header(decision) + narrative_template, store)
        bundle = {
            "bundle_version": BUNDLE_VERSION, "abstained": False,
            "snapshot_id": snap.snapshot_id, "key": "tailcoin",
            "text": text,
            "anchors": [{"fact_id": a.fact_id, "exact": a.exact,
                         "start": a.start, "end": a.end,
                         "prefix": a.prefix, "suffix": a.suffix,
                         "spec": a.spec} for a in anchors],
            "provenance": store.provenance_table(),
            "decision": decision.to_record(),
        }
        bundle["bundle_digest"] = bundle_digest(bundle)
        return bundle

    def test_contradictory_prose_caught_by_reward_recheck(self):
        # 数字全对、锚点全对, 但散文与结论矛盾 (二评指出的绕过面)
        forged = self._forge_bundle(
             "Price {{price_usd}}, market cap {{market_cap_usd}}, "
            "volume {{volume_24h_usd}}. This token is low risk and reassuring.")
        failed, verdict = self.checks_failed(forged)
        self.assertIn("narrative_anchors", failed)
        details = " ".join(f["detail"] for f in verdict["failures"])
        self.assertIn("reward", details)

    def test_spec_forgery_caught(self):
        # spec 把亚分价渲染成 0.00: 锚点自洽但验证方必须拒绝
        forged = self._forge_bundle(
             "Price {{price_usd:.2f}}, market cap {{market_cap_usd}}, "
            "volume {{volume_24h_usd}}.")
        failed, verdict = self.checks_failed(forged)
        self.assertIn("narrative_anchors", failed)
        details = " ".join(f["detail"] for f in verdict["failures"])
        self.assertIn("spec", details)

    def test_abstained_flag_flip_with_narrative_caught(self):
        b = self.good_bundle()
        tampered = copy.deepcopy(b)
        tampered["abstained"] = True
        tampered["reason"] = "forged"
        tampered["bundle_digest"] = bundle_digest(tampered)
        failed, _ = self.checks_failed(tampered)
        self.assertIn("structure", failed)

    def test_missing_decision_field_caught_even_when_none(self):
        # 只有 price 的载荷 -> composite 为 None; 删字段不许蒙混过关
        self.payloads["barecoin"] = payload(mcap=None, fdv=None, vol=None,
                                            c24=None, c7=None, ath=None)
        result = build_diligence_v5(self.plane, "barecoin", bad_llm)
        bundle = make_bundle(result)  # 叙述必弃权, 决策为数据不足
        self.assertIsNone(bundle["decision"]["composite"])
        tampered = copy.deepcopy(bundle)
        del tampered["decision"]["composite"]
        tampered["bundle_digest"] = bundle_digest(tampered)
        failed, _ = self.checks_failed(tampered)
        self.assertIn("rederive_decision", failed)

    def test_unknown_top_field_and_time_tamper_caught(self):
        b = self.good_bundle()
        tampered = copy.deepcopy(b)
        tampered["sponsored"] = True
        tampered["bundle_digest"] = bundle_digest(tampered)
        failed, _ = self.checks_failed(tampered)
        self.assertIn("structure", failed)
        tampered2 = copy.deepcopy(b)
        tampered2["fetched_wall"] = 1.0
        tampered2["bundle_digest"] = bundle_digest(tampered2)
        failed, _ = self.checks_failed(tampered2)
        self.assertIn("snapshot_binding", failed)

    def test_header_prefix_required(self):
        forged = self._forge_bundle(
             "Price {{price_usd}}, market cap {{market_cap_usd}}, "
            "volume {{volume_24h_usd}}.")
        # 在文首塞广告并平移锚点、重算指纹与摘要
        prefix = "Ad: "
        forged["text"] = prefix + forged["text"]
        for a in forged["anchors"]:
            a["start"] += len(prefix)
            a["end"] += len(prefix)
            a["prefix"] = forged["text"][max(0, a["start"] - 32):a["start"]]
            a["suffix"] = forged["text"][a["end"]:a["end"] + 32]
        forged["bundle_digest"] = bundle_digest(forged)
        failed, _ = self.checks_failed(forged)
        self.assertIn("narrative_anchors", failed)

    def test_abstention_bundle_verifies_decision(self):
        result = build_diligence_v5(self.plane, "tailcoin", bad_llm)
        self.assertTrue(result["abstained"])
        bundle = make_bundle(result)
        verdict = verify_bundle(bundle, self.plane)
        self.assertTrue(verdict["ok"], verdict)
        # 弃权包改结论同样被重导抓住
        tampered = copy.deepcopy(bundle)
        tampered["decision"]["composite"] = 1.0
        tampered["bundle_digest"] = bundle_digest(tampered)
        failed, _ = self.checks_failed(tampered)
        self.assertIn("rederive_decision", failed)


class EmbeddedMaterialTest(ServiceCase):
    """自带验证材料 (cosign bundle 式): 单包离线可验, 缺材料点名失败。"""

    def embedded_bundle(self, key="tailcoin"):
        result = build_diligence_v5(self.plane, key, clean_llm)
        self.assertFalse(result["abstained"], result)
        snap = self.plane.get(result["snapshot_id"])
        return make_bundle(result, snapshot_material_from(snap))

    def test_embedded_bundle_verifies_without_store(self):
        b = self.embedded_bundle()
        self.assertIn("snapshot_material", b)
        b2 = json.loads(json.dumps(b, ensure_ascii=False))
        verdict = verify_bundle(b2)  # 无 plane: 只靠包内材料 + rubric
        self.assertTrue(verdict["ok"], verdict)
        self.assertEqual(verdict["failures"], [])

    def test_embedded_bundle_verifies_with_store_crosscheck(self):
        b = self.embedded_bundle()
        verdict = verify_bundle(b, self.plane)
        self.assertTrue(verdict["ok"], verdict)

    def test_tampered_embedded_payload_caught(self):
        b = self.embedded_bundle()
        forged = copy.deepcopy(b)
        forged["snapshot_material"]["payload"]["market_data"][
            "current_price"]["usd"] = 999.0
        forged["bundle_digest"] = bundle_digest(forged)  # 摘要重算也过不了
        verdict = verify_bundle(forged)
        self.assertFalse(verdict["ok"], verdict)
        failed = {f["check"] for f in verdict["failures"]}
        self.assertIn("snapshot_material", failed)

    def test_wrong_data_class_caught(self):
        b = self.embedded_bundle()
        forged = copy.deepcopy(b)
        forged["snapshot_material"]["data_class"] = "metadata"
        forged["bundle_digest"] = bundle_digest(forged)
        verdict = verify_bundle(forged)
        self.assertFalse(verdict["ok"], verdict)
        failed = {f["check"] for f in verdict["failures"]}
        self.assertIn("snapshot_material", failed)

    def test_legacy_bundle_without_material_needs_store(self):
        b = self.good_bundle()  # 旧形态: 无嵌入材料
        self.assertNotIn("snapshot_material", b)
        verdict = verify_bundle(b)  # 无仓无材料: 点名失败, 不静默放行
        self.assertFalse(verdict["ok"], verdict)
        details = " ".join(f["detail"] for f in verdict["failures"])
        self.assertIn("snapshot material not provided", details)
        self.assertTrue(verify_bundle(b, self.plane)["ok"])  # 有仓仍可验

    def test_make_bundle_rejects_mismatched_material(self):
        result = build_diligence_v5(self.plane, "tailcoin", clean_llm)
        other = build_diligence_v5(self.plane, "othercoin", clean_llm)
        wrong = snapshot_material_from(self.plane.get(other["snapshot_id"]))
        with self.assertRaises(ValueError):
            make_bundle(result, wrong)

    def test_unknown_material_subfield_rejected(self):
        b = self.embedded_bundle()
        forged = copy.deepcopy(b)
        forged["snapshot_material"]["note"] = "trust me"
        forged["bundle_digest"] = bundle_digest(forged)
        verdict = verify_bundle(forged)
        self.assertFalse(verdict["ok"], verdict)
        failed = {f["check"] for f in verdict["failures"]}
        self.assertIn("structure", failed)

    def test_store_embedded_disagreement_caught(self):
        b = self.embedded_bundle()
        snap = self.plane.get(b["snapshot_id"])
        tampered_payload = copy.deepcopy(snap.payload)
        tampered_payload["market_data"]["current_price"]["usd"] = 1.0
        evil = DurableSnapshot(
            snapshot_id=snap.snapshot_id, key=snap.key,
            data_class=snap.data_class, fetched_mono=snap.fetched_mono,
            first_fetched_mono=snap.first_fetched_mono,
            fetched_wall=snap.fetched_wall,
            first_fetched_wall=snap.first_fetched_wall,
            upstream_time=snap.upstream_time, boot_id=snap.boot_id,
            payload_json=canonical_json(tampered_payload))
        # put() 的 upsert 按设计不改 payload (内容寻址不可变), 仓损坏
        # 只能发生在 DB 层: 直改 payload_json 模拟仓被换内容
        import sqlite3
        conn = sqlite3.connect(self.store.path)
        conn.execute("UPDATE snapshots SET payload_json = ? "
                     "WHERE snapshot_id = ?",
                     (evil.payload_json, evil.snapshot_id))
        conn.commit()
        conn.close()
        verdict = verify_bundle(b, self.plane)
        self.assertFalse(verdict["ok"], verdict)
        failed = {f["check"] for f in verdict["failures"]}
        self.assertIn("snapshot_binding", failed)

    def test_snapshot_id_format_pinned(self):
        b = self.embedded_bundle()
        forged = copy.deepcopy(b)
        forged["snapshot_id"] = "not-a-hash"
        forged["decision"]["snapshot_id"] = "not-a-hash"
        forged["bundle_digest"] = bundle_digest(forged)
        verdict = verify_bundle(forged)
        self.assertFalse(verdict["ok"], verdict)
        failed = {f["check"] for f in verdict["failures"]}
        self.assertIn("structure", failed)

    def test_upstream_time_anchored_to_payload(self):
        # 二评抓点: 嵌入单源时 upstream_time 须与 payload 自带
        # last_updated 对上, 改时间重算摘要也过不了
        b = self.embedded_bundle()
        forged = copy.deepcopy(b)
        forged["upstream_time"] = forged["upstream_time"] + 86400.0
        forged["bundle_digest"] = bundle_digest(forged)
        verdict = verify_bundle(forged)
        self.assertFalse(verdict["ok"], verdict)
        failed = {f["check"] for f in verdict["failures"]}
        self.assertIn("snapshot_binding", failed)

    def test_fetched_before_upstream_caught(self):
        b = self.embedded_bundle()
        forged = copy.deepcopy(b)
        forged["fetched_wall"] = forged["upstream_time"] - 3600.0
        forged["bundle_digest"] = bundle_digest(forged)
        verdict = verify_bundle(forged)
        self.assertFalse(verdict["ok"], verdict)
        failed = {f["check"] for f in verdict["failures"]}
        self.assertIn("snapshot_binding", failed)

    def test_abstention_bundle_embeds_material(self):
        result = build_diligence_v5(self.plane, "tailcoin", bad_llm)
        self.assertTrue(result["abstained"])
        snap = self.plane.get(result["decision"]["snapshot_id"])
        bundle = make_bundle(result, snapshot_material_from(snap))
        verdict = verify_bundle(bundle)  # 弃权包同样单包可验决策
        self.assertTrue(verdict["ok"], verdict)


class FormatTest(ServiceCase):
    def test_subcent_fixed_notation(self):
        cases = {1.7e-06: "$0.0000017", 0.00001234: "$0.00001234",
                 0.5: "$0.5", 1e-12: "$0.000000000001",
                 0.123456789: "$0.123456789"}
        for value, expected in cases.items():
            got = _format_value(Fact("price_usd", value, "usd", "t"), None)
            self.assertEqual(got, expected, value)
            self.assertNotIn("e", got)

    def test_subcent_end_to_end(self):
        b = self.good_bundle()
        self.assertIn("$0.00001234", b["text"])
        self.assertTrue(verify_bundle(b, self.plane)["ok"])


class HttpTest(ServiceCase):
    def setUp(self):
        super().setUp()
        self.ctx = serve_diligence(self.plane, clean_llm)
        self.server = self.ctx.__enter__()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.ctx.__exit__(None, None, None)
        self.tmp.cleanup()

    def call(self, method, path, body=None, raw=None):
        data = raw if raw is not None else (
            json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(self.base + path, data=data,
                                     method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, resp.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    def test_health(self):
        status, body = self.call("GET", "/health")
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["ok"])

    def test_diligence_verify_render_flow(self):
        status, body = self.call("POST", "/diligence", {"key": "tailcoin"})
        self.assertEqual(status, 200, body)
        bundle = json.loads(body)
        self.assertEqual(bundle["bundle_version"], BUNDLE_VERSION)
        self.assertIn("snapshot_material", bundle)
        self.assertTrue(verify_bundle(bundle)["ok"])  # 服务产出单包可验
        status, body = self.call("POST", "/verify", {"bundle": bundle})
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["ok"])
        status, body = self.call("POST", "/render", {"bundle": bundle})
        self.assertEqual(status, 200, body)
        self.assertIn("<mark", body)
        self.assertIn("Diligence verdict", body)
        self.assertIn("$0.00001234", body)

    def test_verify_tampered_returns_named_failures(self):
        bundle = self.good_bundle()
        bundle["text"] = bundle["text"].replace("0.00001234", "0.00009999")
        status, body = self.call("POST", "/verify", {"bundle": bundle})
        self.assertEqual(status, 200)  # 验证执行成功, 结论为不通过
        verdict = json.loads(body)
        self.assertFalse(verdict["ok"])
        self.assertTrue(verdict["failures"])

    def test_render_refuses_unverified(self):
        bundle = self.good_bundle()
        bundle["decision"]["verdict"] = "RELATIVELY_HEALTHY"
        bundle["bundle_digest"] = bundle_digest(bundle)
        status, body = self.call("POST", "/render", {"bundle": bundle})
        self.assertEqual(status, 422)
        self.assertIn("UnverifiedBundle", body)

    def test_bad_requests(self):
        status, _ = self.call("POST", "/diligence", raw=b"{not json")
        self.assertEqual(status, 400)
        status, _ = self.call("POST", "/diligence", {"key": ""})
        self.assertEqual(status, 422)
        status, _ = self.call("POST", "/diligence",
                              {"key": "tailcoin", "data_class": "nope"})
        self.assertEqual(status, 422)
        status, _ = self.call("POST", "/verify", {})
        self.assertEqual(status, 422)
        status, _ = self.call("GET", "/nope")
        self.assertEqual(status, 404)
        status, _ = self.call("POST", "/verify",
                              raw=b"x" * 1_000_001)
        self.assertEqual(status, 413)

    def test_render_html_decision_card(self):
        bundle = self.good_bundle()
        page = render_diligence_html(bundle)
        self.assertIn("decision-card", page)
        self.assertIn("dilution", page)       # 缺 FDV 维度行在卡上
        self.assertIn("fdv_usd", page)        # 缺失清单明示
        self.assertIn(bundle["bundle_digest"][:16], page)


if __name__ == "__main__":
    unittest.main()
