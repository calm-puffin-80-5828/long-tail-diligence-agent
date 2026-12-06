"""Long Tail 主体服务 v6 — 可离线验证发布包 + HTTP 服务 (2026-12-05 21:30 轮)。

模式来源 (只学方法论, 代码原创, 标准库实现):
  - sigstore/rekor (1,242 stars, Apache-2.0, 2026-12-04 有推送; 读
    pkg/verify/verify.go 241 行 + pkg/types/hashedrekord): VerifyLogEntry
    由三项独立校验组合而成, 每项 fail-closed 且点名失败原因 ——
    VerifyInclusion (叶子哈希经包含证明升到根哈希)、
    VerifyCheckpointSignature (证明的根必须等于签名检查点的根)、
    VerifySignedEntryTimestamp (对 JCS 规范化后的 bundle {body,
    integratedTime, logIndex, logID} 验签)。叶子哈希走 RFC6962
    域分隔 (HashLeaf 给叶子加 0x00 前缀、内部节点 0x01, 防二阶原像
    把内部节点冒充叶子)。缺证明直接报错 ("inclusion proof not
    provided"), 绝不跳过校验。规范化先行: 同一逻辑对象必须先变成
    唯一字节串再哈希/签名, 键序与空白不影响结果。
  - temporalio/sdk-python (1,262 stars, MIT, 2026-12-05 有推送; 读
    temporalio/worker/_replayer.py + _workflow_instance.py +
    workflow_sandbox/_restrictions.py): 确定性重放 —— 工作流代码在
    记录的历史事件上重演, 已完成 activity 的结果从历史读取、绝不
    重执行 ("successfully completed activities are not involved in
    replay"); is_replaying 期间副作用被抑制; 沙箱在运行时封锁非确定
    API (随机/时钟/线程) 并点名报错, 确定性靠构造保证而非自觉;
    重放不匹配是显式失败 (replay_failure), 不是静默分叉。

本轮组合 (Long Tail 主体服务, 闭合 v5 遗留「核心无服务层、报告
不可被第三方复核、重放须重调 LLM」):
  1. 发布包 (bundle): 尽调结果打包为 {bundle_version, snapshot_id,
     key, text, anchors, provenance, decision} + bundle_digest。
     摘要 = SHA-256(域分隔前缀 + 规范 JSON(bundle 去摘要字段)),
     规范 JSON 复用 snapshot_plane.canonical_json (键排序+紧凑分隔),
     并拒绝 NaN/Inf (allow_nan=False) —— 同一逻辑包必得同一摘要。
  2. 离线验证 verify_bundle (Rekor 式组合校验, 收集全部失败点名):
     结构与版本钉扎 (未知 bundle_version 或 rubric_version 与当前
     不符即拒绝, 防降级到旧宽松 rubric) -> 摘要重算 -> 快照内容
     寻址复核 (snapshot_id_for 重算必须等于包内 id, 防快照仓被换
     内容) -> 确定性重导 (Temporal 式重放: 从快照 payload 重建
     FactStore 并重跑 rubric, 逐字段比对决策记录, 时间戳除外;
     LLM 绝不参与验证) -> 叙述校验 (已记录的 LLM 活动只校验不
     重跑: 锚点位置绑定 + 溯源表与重导 store 逐项一致)。
     摘要只是快速定位层: 攻击者重算摘要也过不了重导比对 ——
     安全根是内容寻址快照 + 确定性重导, 不是无密钥哈希本身。
  3. HTTP 服务 (标准库 ThreadingHTTPServer, lifespan 式关停沿用
     v4): POST /diligence 建包、POST /verify 验包 (验证失败是
     成功执行的验证, 返回 200 + ok=false + 点名清单, 供录屏
     篡改演示)、POST /render 先验后渲 (未通过验证的包拒绝渲染
     为可信报告页, 422 + 失败清单)、GET /health。请求边界严格
     校验: JSON 须为对象、key 非空字符串、请求体大小上限、
     错误分型 (400 坏 JSON / 404 未知路径或快照 / 409 新鲜度 /
     413 过大 / 422 数据与校验)。
  4. 报告页: 决策卡 (结论/综合分/覆盖率/逐维档位与证据/缺失
     清单/命中规则/rubric 版本/包摘要短码) + 锚点高亮正文 +
     溯源表, 全文转义, 锚点切片先校验 (沿用 v4 高亮纪律)。

适用: 报告须被评委/第三方离线复核、演示需现场篡改抓包、LLM
  不确定性须与确定性结论分离的尽调服务。
不适用: 需要法律级不可否认性的场景 (本包无签名与密钥管理,
  只防篡改检测不证明发布者身份; 真签名留待 Sigstore 式接入);
  数据本身真实性的场景 (验证只保证包与快照、快照与 rubric 重导
  一致, 快照内容是否属实仍信任上游 CoinGecko —— Rekor 同理:
  密码学校验的是日志完整性, 不是工件内容为真);
  快照仓本身不可信且验证方拿不到原始 payload 的场景 (验证须
  能按 snapshot_id 取回 payload 并复核其内容寻址); rubric 升版
  后旧包按设计不可验 (fail-closed, 须用旧版本代码重导)。
"""
from __future__ import annotations

import contextlib
import hashlib
import html
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

_HERE = os.path.dirname(os.path.abspath(__file__))

from diligence_core import (  # noqa: E402
    RUBRIC_VERSION, VERDICT_LABELS, build_diligence, build_diligence_v5,
    evaluate_rubric, ingest_extended, narrative_reward)
from durable_plane import (  # noqa: E402
    ClockSkewError, DurablePlane, MissingUpstreamTimeError,
    StaleSnapshotError, UnknownDataClassError, UpstreamStaleError)
from grounded_report import DataError, FactStore, GroundingError  # noqa: E402
from snapshot_plane import canonical_json, snapshot_id_for  # noqa: E402
from span_anchoring import Anchor, verify_anchored  # noqa: E402

BUNDLE_VERSION = "longtail-bundle-1"
_DIGEST_DOMAIN = b"\x00longtail-bundle-v1\x00"  # RFC6962 式域分隔前缀
MAX_BODY_BYTES = 1_000_000


# ---------------------------------------------------------------- 发布包

def _canonical_bytes(obj) -> bytes:
    """规范 JSON 字节: 复用 snapshot_plane 口径, 拒绝 NaN/Inf。

    json.dumps 默认允许 NaN/Infinity 输出非法 JSON; 摘要材料里出现
    非有限数说明上游已坏, 必须拒绝而不是给坏数据发摘要。
    """
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")


def bundle_digest(bundle: dict) -> str:
    """包摘要: 域分隔前缀 + 规范 JSON(bundle 去 bundle_digest 字段)。"""
    material = {k: v for k, v in bundle.items() if k != "bundle_digest"}
    return hashlib.sha256(_DIGEST_DOMAIN + _canonical_bytes(material)).hexdigest()


def make_bundle(result: dict) -> dict:
    """build_diligence 结果 -> 可验证发布包 (成功与弃权两种形态)。

    弃权包只承载决策记录: 叙述弃权依赖 LLM 当轮表现, 验证方无法
    重导「LLM 曾失败」, 故弃权包的验证范围明示为决策正确性。
    """
    if result.get("abstained"):
        bundle = {
            "bundle_version": BUNDLE_VERSION,
            "abstained": True,
            "reason": result["reason"],
            "snapshot_id": result["decision"]["snapshot_id"],
            "key": result["decision"]["key"],
            "decision": result["decision"],
        }
    else:
        bundle = {
            "bundle_version": BUNDLE_VERSION,
            "abstained": False,
            "snapshot_id": result["snapshot_id"],
            "key": result["key"],
            "text": result["text"],
            "anchors": result["anchors"],
            "provenance": result["provenance"],
            "decision": result["decision"],
        }
        for extra in ("fetched_wall", "upstream_time"):
            if extra in result:
                bundle[extra] = result[extra]
    bundle["bundle_digest"] = bundle_digest(bundle)
    return bundle


def _fail(check: str, detail: str) -> dict:
    return {"check": check, "detail": detail}


def verify_bundle(bundle, plane: DurablePlane) -> dict:
    """离线验证发布包。返回 {ok, failures, checks}。

    Rekor 式组合校验: 每项独立执行、失败点名、收集全部失败
    (Rekor 逐项抛错即停; 本服务收集全部供录屏演示一次看清所有
    破损点 —— 有意分歧, ok 判定仍是零失败才通过)。
    验证不查新鲜度: 新鲜度是发布门禁, 验证只管完整性与重导一致。
    """
    failures: list = []
    checks: list = []

    def run(name, fn):
        checks.append(name)
        try:
            fn()
        except _CheckFailed as exc:
            failures.append(_fail(name, str(exc)))
        except Exception as exc:  # 校验器异常 = 校验未通过, 点名不崩
            failures.append(_fail(name, f"{type(exc).__name__}: {exc}"))

    # ---- 1) 结构与版本钉扎 (缺证明直接失败, 不跳过)
    _TOP_FIELDS = {"bundle_version", "abstained", "reason", "snapshot_id",
                   "key", "text", "anchors", "provenance", "decision",
                   "fetched_wall", "upstream_time", "bundle_digest"}

    def structure():
        if not isinstance(bundle, dict):
            raise _CheckFailed(f"bundle is not an object: {type(bundle).__name__}")
        unknown = set(bundle) - _TOP_FIELDS
        if unknown:
            raise _CheckFailed(
                f"unknown top-level fields {sorted(unknown)!r}; "
                f"unverified fields are not allowed in a bundle")
        for field_name in ("bundle_version", "abstained", "snapshot_id",
                           "key", "decision", "bundle_digest"):
            if field_name not in bundle:
                raise _CheckFailed(f"missing field {field_name!r}")
        if bundle["bundle_version"] != BUNDLE_VERSION:
            raise _CheckFailed(
                f"unknown bundle_version {bundle['bundle_version']!r}, "
                f"verifier knows {BUNDLE_VERSION!r}")
        if not isinstance(bundle["abstained"], bool):
            raise _CheckFailed("abstained is not a boolean")
        if not isinstance(bundle["decision"], dict):
            raise _CheckFailed("decision is not an object")
        rubric = bundle["decision"].get("rubric_version")
        if rubric != RUBRIC_VERSION:
            raise _CheckFailed(
                f"rubric_version {rubric!r} != verifier {RUBRIC_VERSION!r}; "
                f"refusing to verify under a different rubric (downgrade guard)")
        if bundle["abstained"]:
            # 弃权包形态绑定: 携带叙述字段的混合包拒绝 (防翻转 abstained
            # 标志绕过叙述校验后仍借叙述字段展示未验内容)
            carried = [f for f in ("text", "anchors", "provenance")
                       if f in bundle]
            if carried:
                raise _CheckFailed(
                    f"abstention bundle must not carry narrative fields "
                    f"{carried!r}")
            if not isinstance(bundle.get("reason"), str):
                raise _CheckFailed("abstention bundle missing reason")
        else:
            for field_name in ("text", "anchors", "provenance"):
                if field_name not in bundle:
                    raise _CheckFailed(f"missing field {field_name!r}")
            if not isinstance(bundle["text"], str) \
                    or not isinstance(bundle["anchors"], list) \
                    or not isinstance(bundle["provenance"], list):
                raise _CheckFailed("text/anchors/provenance type mismatch")
    run("structure", structure)
    if failures:
        return {"ok": False, "failures": failures, "checks": checks}

    # ---- 2) 摘要重算 (快速定位层)
    def digest():
        actual = bundle_digest(bundle)
        if actual != bundle["bundle_digest"]:
            raise _CheckFailed(
                f"bundle_digest mismatch: bundle says "
                f"{bundle['bundle_digest'][:16]}…, recomputed {actual[:16]}…")
    run("digest", digest)

    # ---- 3) 快照内容寻址复核 (安全根之一: id 必须等于内容哈希)
    snap_holder: dict = {}

    def snapshot_binding():
        snap = plane.get(bundle["snapshot_id"])  # KeyError -> 点名失败
        snap_holder["snap"] = snap
        recomputed = snapshot_id_for(snap.key, snap.data_class, snap.payload)
        if recomputed != snap.snapshot_id:
            raise _CheckFailed(
                f"snapshot store content does not hash to its id: "
                f"stored {snap.snapshot_id[:16]}…, recomputed "
                f"{recomputed[:16]}… (store tampered or corrupt)")
        if snap.key != bundle["key"]:
            raise _CheckFailed(
                f"bundle key {bundle['key']!r} != snapshot key {snap.key!r}")
        if bundle["decision"].get("snapshot_id") != bundle["snapshot_id"]:
            raise _CheckFailed("decision.snapshot_id != bundle.snapshot_id")
        # 附带时间字段若出现必须与快照一致 (摘要覆盖但语义也要验)
        for field_name, snap_value in (("fetched_wall", snap.fetched_wall),
                                       ("upstream_time", snap.upstream_time)):
            if field_name in bundle and bundle[field_name] != snap_value:
                raise _CheckFailed(
                    f"bundle.{field_name} {bundle[field_name]!r} != "
                    f"snapshot {snap_value!r}")
    run("snapshot_binding", snapshot_binding)
    if "snap" not in snap_holder:
        return {"ok": False, "failures": failures, "checks": checks}
    snap = snap_holder["snap"]

    # ---- 4) 确定性重导 (Temporal 式重放: 纯函数重算, LLM 不参与)
    rederived: dict = {}

    def rederive():
        store = FactStore()
        missing = ingest_extended(snap.payload, store)
        decision = evaluate_rubric(store, missing, snap.key, snap.snapshot_id)
        store.add_raw("coverage_pct", decision.coverage * 100.0, "pct",
                      f"rubric:{RUBRIC_VERSION}")
        if decision.composite is not None:
            store.add_raw("risk_composite", decision.composite, "score",
                          f"rubric:{RUBRIC_VERSION}")
        rederived["store"] = store
        rederived["decision"] = decision
        expected = decision.to_record()
        actual = bundle["decision"]
        for field_name in ("decision_id", "rubric_version", "snapshot_id",
                           "key", "missing_facts", "coverage", "composite",
                           "verdict", "verdict_label", "rule_fired",
                           "extreme_scored", "intermediate_results"):
            if field_name not in actual:
                raise _CheckFailed(
                    f"decision.{field_name} missing; omission is not "
                    f"equality even when the re-derived value is None")
            if actual[field_name] != expected[field_name]:
                raise _CheckFailed(
                    f"decision.{field_name} mismatch: bundle has "
                    f"{actual[field_name]!r}, re-derived "
                    f"{expected[field_name]!r}")
    run("rederive_decision", rederive)
    if "store" not in rederived:
        return {"ok": False, "failures": failures, "checks": checks}
    store = rederived["store"]

    # ---- 5) 叙述校验 (已记录活动只校验不重跑; 弃权包跳过此项并明示)
    if not bundle["abstained"]:
        def narrative():
            anchors = []
            for a in bundle["anchors"]:
                if not isinstance(a, dict):
                    raise _CheckFailed(f"anchor is not an object: {a!r}")
                for field_name in ("fact_id", "exact", "start", "end",
                                   "prefix", "suffix"):
                    if field_name not in a:
                        raise _CheckFailed(
                            f"anchor missing field {field_name!r}")
                if not isinstance(a["start"], int) \
                        or not isinstance(a["end"], int) \
                        or isinstance(a["start"], bool) \
                        or isinstance(a["end"], bool):
                    raise _CheckFailed(
                        f"anchor offsets must be integers: {a!r}")
                # spec 伪造封死: 发布门禁本就禁 spec, 验证方同样拒绝 ——
                # 否则攻击者可用 .2f 把亚分价渲染成 0.00 而锚点照样过
                if a.get("spec", "") != "":
                    raise _CheckFailed(
                        f"anchor {a['fact_id']!r} carries format spec "
                        f"{a.get('spec')!r}; specs are forbidden")
                anchors.append(Anchor(a["fact_id"], a["exact"], a["start"],
                                      a["end"], a["prefix"], a["suffix"], ""))
            violations = verify_anchored(bundle["text"], anchors, store)
            if violations:
                named = "; ".join(
                    f"{v.get('fact_id') or v.get('token')!r}: {v['reason']}"
                    for v in violations)
                raise _CheckFailed(f"anchored verification failed: {named}")
            decision = rederived["decision"]
            label = VERDICT_LABELS[decision.verdict]
            # 结论句必须由代码渲染且位于文首 (诚实包恒以此开头)
            if not bundle["text"].startswith(f"尽调结论:{label}"):
                raise _CheckFailed(
                    f"text does not start with the code-rendered header "
                    f"'尽调结论:{label}'")
            # 生产门禁验证方复检 (Rekor 纪律: 验证方不信任生产方已查):
            # 由锚点反构模板, 重跑 narrative_reward 须满分 —— 矛盾措辞、
            # 中文数字、引用相关性与生产时同一标准
            template = _reconstruct_template(bundle["text"], anchors)
            reward, reward_violations = narrative_reward(
                template, store, decision)
            if reward < 1.0 or reward_violations:
                named = "; ".join(v["reason"] for v in reward_violations)
                raise _CheckFailed(
                    f"narrative reward re-check failed (reward={reward}): "
                    f"{named}")
            if _canonical_bytes(bundle["provenance"]) != \
                    _canonical_bytes(store.provenance_table()):
                raise _CheckFailed(
                    "provenance table does not match re-derived fact store")
        run("narrative_anchors", narrative)
    else:
        checks.append("narrative_anchors(skipped: abstention bundle "
                      "verifies decision only)")

    return {"ok": not failures, "failures": failures, "checks": checks}


class _CheckFailed(Exception):
    """单项校验失败 (点名原因, 由 verify_bundle 收集)。"""


def _reconstruct_template(text: str, anchors: list) -> str:
    """由渲染文本 + 锚点反构占位符模板 (锚点区间换回 {{fact_id}})。

    供验证方重跑生产门禁 narrative_reward: 锚点已先行校验与文本
    切片一致, 反构模板与生产时模板只差散文是否被动过 —— 散文被
    改过则 reward 复检点名 (矛盾措辞/中文数字/裸数字覆盖检查)。
    """
    parts: list = []
    cursor = 0
    for a in sorted(anchors, key=lambda x: x.start):
        parts.append(text[cursor:a.start])
        parts.append("{{" + a.fact_id + "}}")
        cursor = a.end
    parts.append(text[cursor:])
    return "".join(parts)


# ---------------------------------------------------------------- 报告页

_VERDICT_CLASS = {
    "HIGH_RISK": "verdict-high", "CAUTION": "verdict-caution",
    "WATCH": "verdict-watch", "RELATIVELY_HEALTHY": "verdict-healthy",
    "INSUFFICIENT_DATA": "verdict-insufficient",
}


def render_diligence_html(bundle: dict) -> str:
    """报告页: 决策卡 + 锚点高亮正文 + 溯源表。调用方须先验包。

    锚点切片先校验 (沿用 v4 纪律): exact 与 text 切片不一致直接
    拒绝渲染 —— 高亮撒谎比不渲染更坏。
    """
    decision = bundle["decision"]
    esc = lambda s: html.escape(str(s), quote=True)  # noqa: E731
    dims_rows = "".join(
        f"<tr><td>{esc(d['dimension'])}</td><td>{esc(d['state'])}</td>"
        f"<td>{esc(d['band'] or '—')}</td>"
        f"<td>{esc('—' if d['points'] is None else d['points'])}</td>"
        f"<td>{esc(', '.join(d['evidence']))}</td>"
        f"<td>{esc(d['reason'])}</td></tr>"
        for d in decision["intermediate_results"])
    missing = ", ".join(decision["missing_facts"]) or "无"
    card = (
        f"<section class=\"decision-card\">"
        f"<h2 class=\"{_VERDICT_CLASS.get(decision['verdict'], '')}\">"
        f"尽调结论: {esc(decision['verdict_label'])}</h2>"
        f"<p>综合风险分 {esc(decision['composite'])} · "
        f"证据覆盖率 {esc(round(decision['coverage'] * 100, 1))}% · "
        f"命中规则 {esc(decision['rule_fired'])}</p>"
        f"<p>缺失证据: {esc(missing)}</p>"
        f"<table><tr><th>维度</th><th>状态</th><th>档位</th><th>风险分</th>"
        f"<th>证据</th><th>说明</th></tr>{dims_rows}</table>"
        f"<p>rubric {esc(decision['rubric_version'])} · "
        f"快照 {esc(str(bundle['snapshot_id'])[:12])} · "
        f"包摘要 {esc(str(bundle['bundle_digest'])[:16])}…</p></section>")
    if bundle["abstained"]:
        body = (f"<p>叙述弃权: {esc(bundle['reason'])}</p>"
                f"<p>结论本身仍可审计 (见决策卡)。</p>")
        return ("<!DOCTYPE html><html lang=\"zh-CN\"><head>"
                "<meta charset=\"utf-8\"><title>Long Tail 尽调报告</title>"
                f"</head><body>{card}{body}</body></html>")
    text = bundle["text"]
    anchors = sorted(bundle["anchors"], key=lambda a: a["start"])
    parts: list = []
    cursor = 0
    for a in anchors:
        if text[a["start"]:a["end"]] != a["exact"]:
            raise GroundingError(
                f"anchor {a['fact_id']!r} slice mismatch: text has "
                f"{text[a['start']:a['end']]!r}, anchor says {a['exact']!r}")
        if a["start"] < cursor:
            raise GroundingError(f"anchor {a['fact_id']!r} overlaps previous")
        parts.append(html.escape(text[cursor:a["start"]]))
        parts.append(f'<mark data-fact="{esc(a["fact_id"])}">'
                     f'{html.escape(a["exact"])}</mark>')
        cursor = a["end"]
    parts.append(html.escape(text[cursor:]))
    rows = "".join(
        f"<tr><td>{esc(p.get('fact_id', ''))}</td>"
        f"<td>{esc(p.get('value', ''))}</td>"
        f"<td>{esc(p.get('origin', ''))}</td></tr>"
        for p in bundle["provenance"])
    return ("<!DOCTYPE html><html lang=\"zh-CN\"><head>"
            "<meta charset=\"utf-8\"><title>Long Tail 尽调报告</title>"
            "</head><body>"
            f"{card}<p>{''.join(parts)}</p>"
            f"<table><tr><th>事实</th><th>值</th><th>来源</th></tr>"
            f"{rows}</table></body></html>")


# ---------------------------------------------------------------- HTTP 服务

_STATUS = {
    StaleSnapshotError: 409, UpstreamStaleError: 409, ClockSkewError: 409,
    MissingUpstreamTimeError: 409, UnknownDataClassError: 422,
    DataError: 422, GroundingError: 422, KeyError: 404, TypeError: 422,
}


def _make_handler(plane: DurablePlane, llm_fn):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, status: int, body: bytes,
                  content_type: str = "application/json") -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_json(self, status: int, obj) -> None:
            self._send(status, json.dumps(obj, ensure_ascii=False).encode())

        def _fail(self, exc: BaseException) -> None:
            status = _STATUS.get(type(exc), 500)
            self._send_json(status, {"error": type(exc).__name__,
                                     "detail": str(exc)})

        def _read_json_body(self):
            """读请求体: 大小上限 + 必须是 JSON 对象。返回 (body, 错误已发送)。"""
            length = int(self.headers.get("Content-Length", 0))
            if length > MAX_BODY_BYTES:
                # 先排空请求体再回 413: 直接关连接会让仍在写的客户端
                # 撞 Broken pipe (实测间歇失败); 超大声明 (>10MB) 不排空
                if length <= 10_000_000:
                    self.rfile.read(length)
                self._send_json(413, {"error": "BodyTooLarge",
                                      "detail": f"{length} > {MAX_BODY_BYTES}"})
                return None, True
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except json.JSONDecodeError as exc:
                self._send_json(400, {"error": "BadJSON", "detail": str(exc)})
                return None, True
            if not isinstance(body, dict):
                self._send_json(422, {"error": "BodyNotObject",
                                      "detail": type(body).__name__})
                return None, True
            return body, False

        def do_GET(self):
            try:
                if urlparse(self.path).path == "/health":
                    self._send_json(200, {"ok": True,
                                          "snapshots": len(plane.store),
                                          "rubric_version": RUBRIC_VERSION,
                                          "bundle_version": BUNDLE_VERSION})
                else:
                    self._send_json(404, {"error": "NotFound",
                                          "detail": self.path})
            except BaseException as exc:
                self._fail(exc)

        def do_POST(self):
            try:
                path = urlparse(self.path).path
                if path not in ("/diligence", "/verify", "/render"):
                    self._send_json(404, {"error": "NotFound", "detail": path})
                    return
                body, sent = self._read_json_body()
                if sent:
                    return
                if path == "/diligence":
                    key = body.get("key")
                    if not isinstance(key, str) or not key or len(key) > 128:
                        self._send_json(422, {
                            "error": "BadKey",
                            "detail": "key must be a non-empty string <=128 chars"})
                        return
                    result = build_diligence_v5(
                        plane, key, llm_fn, body.get("data_class", "price"))
                    self._send_json(200, make_bundle(result))
                elif path == "/verify":
                    if "bundle" not in body:
                        self._send_json(422, {"error": "MissingBundle",
                                              "detail": "field 'bundle' required"})
                        return
                    self._send_json(200, verify_bundle(body["bundle"], plane))
                else:  # /render: 先验后渲, 未过验拒绝渲染为可信报告
                    if "bundle" not in body:
                        self._send_json(422, {"error": "MissingBundle",
                                              "detail": "field 'bundle' required"})
                        return
                    verdict = verify_bundle(body["bundle"], plane)
                    if not verdict["ok"]:
                        self._send_json(422, {"error": "UnverifiedBundle",
                                              "failures": verdict["failures"]})
                        return
                    self._send(200, render_diligence_html(body["bundle"]).encode(),
                               "text/html; charset=utf-8")
            except BaseException as exc:
                self._fail(exc)

    return Handler


@contextlib.contextmanager
def serve_diligence(plane: DurablePlane, llm_fn, host: str = "127.0.0.1",
                    port: int = 0):
    """lifespan 式服务上下文: 出门先停服务再排空写队列关仓 (沿用 v4 顺序)。"""
    server = ThreadingHTTPServer((host, port), _make_handler(plane, llm_fn))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        plane.store.close()
