"""Long Tail 尽调核心 v5 — 三态证据评分 + 奖励门控叙述 (2026-12-05 11:00 轮)。

模式来源 (只学方法论, 代码原创, 标准库实现):
  - open-policy-agent/opa (12,564 stars, Apache-2.0, CNCF graduated,
    v1.22.4 2026-11; 读 v1/plugins/logs/plugin.go EventV1 + 官方 Rego
    文档): (1) undefined != false — 引用不存在的数据得 undefined (无
    结果), 不是定义的 false; 不写显式 default 时 undefined 会被消费方
    误读为放行。 (2) 决策日志 EventV1: decision_id + bundles revision
    (策略版本) + path/query + Input + Result + IntermediateResults +
    Erased/Masked + Timestamp —— 每个决策自带输入、策略版本与中间
    结果, 可重放审计。 (3) OPA 只做 PDP (回答), 不做执行/改写。
  - stanfordnlp/dspy (39,375 stars, MIT, 2026-12-05 实测; 读
    dspy/predict/best_of_n.py forward 源码 + 官方 module variants 文档;
    dspy.Assert/Suggest 已弃用并在 3.x 移除, 现行机制是 Refine/
    BestOfN): reward_fn(args, pred) -> float 是纯代码、可单测; 每轮
    尝试深拷贝模块 + 换 rollout_id/temperature 绕缓存; reward 达
    threshold 立即短路; Refine 在失败尝试间生成反馈 (快照: 模块源码+
    签名+I/O 轨迹+reward_fn 源码 -> OfferFeedback -> hint_ 字段注入
    下一轮, 作用域只限该轮)。关键陷阱 (源码实证): 无一尝试达标时
    BestOfN/Refine 仍返回最高分尝试 —— reward 只是选择建议, 调用方
    必须复检并拒绝未达标者, 否则未达标输出会静默发布。

本轮组合 (Long Tail 主体核心, 闭合 v4 遗留「无评分/无结论/模板手写」):
  1. 三态评分: 每维风险评估只能是 scored (有证据) / undefined (缺
     证据, 绝不当 0 风险) / 数据错误 (证据为负数等非法值, 按 v1
     失败契约上抛 DataError)。综合分只在已评分维度上加权, 证据覆盖
     率随结论披露; 覆盖率 <50% 时显式 default 结论 INSUFFICIENT_DATA,
     覆盖率 <75% 时结论封顶 WATCH —— undefined 不许滑成「健康」。
  2. 决策记录 (EventV1 同构): decision_id + rubric_version + 快照 id
     + 逐维中间结果 + 缺失清单 + 命中的结论规则; 同快照同版本重放
     必得同一结论 (decision_id/时间戳除外)。
  3. 叙述 Refine 循环: reward_fn 纯代码 (锚点溯源违规 + 与代码结论/
     分维档位矛盾的措辞 + 证据占位符引用数), 有界 3 轮, 达标短路;
     反馈用代码点名违规 (本领域违规可机械枚举, 比 DSPy 的 LM 生成
     反馈更便宜且更精确 —— 有意分歧)。硬门禁: 只有 reward == 1.0
     才发布, 否则弃权并留全部失败尝试 (修 DSPy 返回未达标最优的
     陷阱)。结论句由代码模板渲染, LLM 只写占位符周围的连接叙述,
     连结论数字都碰不到。

适用: 证据可能缺失且结论必须可审计的尽调/风控报告 (长尾代币正是
  FDV/ATH 常缺失的人群, v1 摄入对缺字段整份抛错会在目标人群上全灭)。
不适用: 证据恒完整的场景 (三态退化为普通评分, 无害但多余); 结论
  本质是主观判断的场景 (rubric 只能编码可判定规则); 叙述质量需
  语义级评审的场景 (本 reward 只查溯源/矛盾/引用, 不评文采)。
"""
from __future__ import annotations

import math
import os
import re
import sys
import time
import uuid
from dataclasses import dataclass, field

_HERE = os.path.dirname(os.path.abspath(__file__))
from durable_plane import (  # noqa: E402
    DurablePlane, MissingUpstreamTimeError, UpstreamStaleError)
from grounded_report import DataError, FactStore, GroundingError  # noqa: E402
from span_anchoring import render_with_anchors, verify_anchored  # noqa: E402

RUBRIC_VERSION = "longtail-rubric-1.1.0"

# 结论档位 (风险从高到低) 与中文标签 (代码渲染, LLM 碰不到)
VERDICT_LABELS = {
    "INSUFFICIENT_DATA": "数据不足, 无法尽调",
    "HIGH_RISK": "高风险",
    "CAUTION": "谨慎",
    "WATCH": "观察",
    "RELATIVELY_HEALTHY": "相对健康",
}
# 结论措辞矛盾词表: 叙述里出现与代码结论相反的断言即违规
VERDICT_FORBIDDEN = {
    "HIGH_RISK": ["低风险", "相对健康", "放心", "安全"],
    "CAUTION": ["低风险", "相对健康", "放心"],
    "WATCH": ["低风险", "相对健康", "高风险", "危险"],
    "RELATIVELY_HEALTHY": ["高风险", "危险", "远离", "谨慎"],
    "INSUFFICIENT_DATA": ["低风险", "高风险", "相对健康", "危险", "安全", "放心"],
}


# ---------------------------------------------------------------- 摄入

def _num(value, fact_id: str) -> float | None:
    """数值字段归一: None/缺失 -> None (undefined 证据); 非数值/负数 -> DataError。"""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DataError(f"field for {fact_id!r} is not numeric: {value!r}")
    v = float(value)
    if not math.isfinite(v):
        raise DataError(f"field for {fact_id!r} is not finite: {value!r}")
    return v


def ingest_extended(payload: dict, store: FactStore) -> list:
    """宽容摄入: price 缺失/非法 -> DataError 上抛; 其余字段缺失记入
    missing 清单 (undefined 证据), 不整份作废。返回 missing fact_id 列表。"""
    if not isinstance(payload, dict):
        raise DataError(f"payload is not an object: {payload!r}")
    md = payload.get("market_data") or {}
    if not isinstance(md, dict):
        raise DataError(f"market_data is not an object: {md!r}")

    def _nested(key):
        v = md.get(key)
        if v is None:
            return {}
        if not isinstance(v, dict):
            raise DataError(f"field {key!r} is not an object: {v!r}")
        return v

    src = "coingecko:/coins/{id}.market_data"
    fields = [
        ("price_usd", _nested("current_price").get("usd"), "usd",
         f"{src}.current_price.usd", True),
        ("market_cap_usd", _nested("market_cap").get("usd"), "usd",
         f"{src}.market_cap.usd", False),
        ("fdv_usd", _nested("fully_diluted_valuation").get("usd"),
         "usd", f"{src}.fully_diluted_valuation.usd", False),
        ("volume_24h_usd", _nested("total_volume").get("usd"), "usd",
         f"{src}.total_volume.usd", False),
        ("change_24h_pct", md.get("price_change_percentage_24h"), "pct",
         f"{src}.price_change_percentage_24h", False),
        ("change_7d_pct", md.get("price_change_percentage_7d"), "pct",
         f"{src}.price_change_percentage_7d", False),
        ("ath_change_pct", _nested("ath_change_percentage").get("usd"),
         "pct", f"{src}.ath_change_percentage.usd", False),
        ("circulating_supply", md.get("circulating_supply"), "count",
         f"{src}.circulating_supply", False),
        ("total_supply", md.get("total_supply"), "count",
         f"{src}.total_supply", False),
        ("market_cap_rank",
         md.get("market_cap_rank", payload.get("market_cap_rank")), "count",
         f"{src}.market_cap_rank", False),
    ]
    missing = []
    for fact_id, raw, unit, source, required in fields:
        value = _num(raw, fact_id)
        if value is None:
            if required:
                raise DataError(f"payload missing required field {fact_id!r}")
            missing.append(fact_id)
            continue
        if fact_id in ("price_usd", "market_cap_usd", "fdv_usd",
                       "volume_24h_usd") and value < 0:
            raise DataError(f"field {fact_id!r} is negative: {value}")
        if fact_id == "price_usd" and value == 0:
            raise DataError("price_usd is zero; payload is degenerate")
        if fact_id == "ath_change_pct" and not -100.0 <= value <= 0.0:
            raise DataError(f"ath_change_pct out of [-100,0]: {value}")
        if fact_id in ("change_24h_pct", "change_7d_pct") and value < -100.0:
            raise DataError(f"field {fact_id!r} below -100%: {value}")
        if fact_id in ("circulating_supply", "total_supply") and value < 0:
            raise DataError(f"field {fact_id!r} is negative: {value}")
        if fact_id == "market_cap_rank" and (value < 1 or value != int(value)):
            raise DataError(f"market_cap_rank not a positive integer: {value}")
        store.add_raw(fact_id, value, unit, source)
    # 派生量: 输入齐全才派生, 缺输入不派生 (rubric 侧读作 undefined)
    have = {f.fact_id for f in store.all()}
    if {"market_cap_usd", "fdv_usd"} <= have \
            and store.get("market_cap_usd").value > 0 \
            and store.get("fdv_usd").value > 0:
        if store.get("market_cap_usd").value > store.get("fdv_usd").value * 1.01:
            # 市值超 FDV 超容差: 口径矛盾, 稀释维度记 undefined 不当低稀释
            missing.append("mcap_to_fdv")
        else:
            store.derive("mcap_to_fdv", "ratio", "market_cap_usd / fdv_usd",
                         ("market_cap_usd", "fdv_usd"), lambda mc, fdv: mc / fdv)
    if {"volume_24h_usd", "market_cap_usd"} <= have \
            and store.get("market_cap_usd").value > 0:
        store.derive("volume_to_mcap", "ratio",
                     "volume_24h_usd / market_cap_usd",
                     ("volume_24h_usd", "market_cap_usd"),
                     lambda v, mc: v / mc)
    if {"circulating_supply", "total_supply"} <= have \
            and store.get("total_supply").value > 0:
        store.derive("supply_ratio", "ratio",
                     "circulating_supply / total_supply",
                     ("circulating_supply", "total_supply"),
                     lambda c, t: c / t)
    return missing


def _fact(store: FactStore, fact_id: str) -> float | None:
    try:
        return store.get(fact_id).value
    except GroundingError:
        return None


# ---------------------------------------------------------------- 三态评分

@dataclass
class DimensionResult:
    name: str
    weight: float
    state: str                       # "scored" | "undefined"
    band: str = ""                   # 档位标签 (scored 时)
    points: float | None = None      # 风险分 0-100 (越高越险)
    evidence: list = field(default_factory=list)   # fact_id 链
    reason: str = ""
    severe: bool = False       # 本维最高风险档 (severe 按维定义, 非统一 85 分)


def _band(value: float, cuts: list) -> tuple:
    """cuts: [(上界含, 档位, 分)] 自低到高; 返回 (档位, 分)。"""
    for hi, label, points in cuts:
        if value <= hi:
            return label, points
    return cuts[-1][1], cuts[-1][2]


def _dim_liquidity(store: FactStore) -> DimensionResult:
    ratio = _fact(store, "volume_to_mcap")
    if ratio is None:
        return DimensionResult(
            "liquidity", 3.0, "undefined",
            reason="缺 volume_24h_usd 或 market_cap_usd (或市值为 0), "
                   "流动性不可判定")
    band, pts = _band(ratio, [(0.03, "流动性薄弱", 85.0),
                              (0.10, "流动性一般", 45.0),
                              (1.0, "流动性充足", 10.0),
                              (float("inf"), "量市比异常", 85.0)])
    # 边界语义: 恰 0.03 归薄弱? _band 用 <=: 0.03 -> 薄弱; 0.10 -> 一般
    # 量市比 >1 视为刷量嫌疑的异常档 (severe), 不再当最健康
    return DimensionResult("liquidity", 3.0, "scored", band, pts,
                           ["volume_to_mcap"], f"量市比 {ratio:.4f}",
                           severe=pts >= 85.0)


def _dim_dilution(store: FactStore) -> DimensionResult:
    ratio = _fact(store, "mcap_to_fdv")
    if ratio is None:
        return DimensionResult(
            "dilution", 3.0, "undefined",
            reason="缺 fdv_usd 或 market_cap_usd, 稀释/解锁压力不可判定 "
                   "(长尾代币常见, 不当低稀释处理)")
    band, pts = _band(ratio, [(0.5, "稀释压力高", 85.0),
                              (0.8, "稀释压力中等", 45.0),
                              (float("inf"), "稀释压力低", 10.0)])
    return DimensionResult("dilution", 3.0, "scored", band, pts,
                           ["mcap_to_fdv"], f"市值/FDV {ratio:.4f}",
                           severe=pts >= 85.0)


def _dim_volatility(store: FactStore) -> DimensionResult:
    cands = []  # (points, band, evidence, note)
    c24 = _fact(store, "change_24h_pct")
    if c24 is not None:
        band, pts = _band(abs(c24), [(5.0, "波动低", 15.0),
                                     (15.0, "波动中等", 40.0),
                                     (30.0, "波动高", 65.0),
                                     (float("inf"), "波动极高", 90.0)])
        cands.append((pts, band, ["change_24h_pct"], f"|24h| {abs(c24):.2f}%"))
    c7 = _fact(store, "change_7d_pct")
    if c7 is not None:
        band, pts = _band(abs(c7), [(10.0, "波动低", 15.0),
                                    (30.0, "波动中等", 40.0),
                                    (60.0, "波动高", 65.0),
                                    (float("inf"), "波动极高", 90.0)])
        cands.append((pts, band, ["change_7d_pct"], f"|7d| {abs(c7):.2f}%"))
    if not cands:
        return DimensionResult("volatility", 2.0, "undefined",
                               reason="缺 change_24h_pct 与 change_7d_pct, "
                                      "波动不可判定")
    pts, band, ev, note = max(cands, key=lambda c: c[0])
    return DimensionResult("volatility", 2.0, "scored", band, pts, ev, note,
                           severe=pts >= 90.0)


def _dim_size(store: FactStore) -> DimensionResult:
    mcap = _fact(store, "market_cap_usd")
    if mcap is None:
        return DimensionResult("size", 2.0, "undefined",
                               reason="缺 market_cap_usd, 规模不可判定")
    band, pts = _band(mcap, [(1e7, "微盘", 80.0), (1e8, "小盘", 55.0),
                             (1e9, "中盘", 30.0),
                             (float("inf"), "大盘", 10.0)])
    return DimensionResult("size", 2.0, "scored", band, pts,
                           ["market_cap_usd"], f"市值 ${mcap:,.0f}",
                           severe=pts >= 80.0)


def _dim_drawdown(store: FactStore) -> DimensionResult:
    ath = _fact(store, "ath_change_pct")
    if ath is None:
        return DimensionResult("drawdown", 2.0, "undefined",
                               reason="缺 ath_change_pct, 距高点回撤不可判定")
    band, pts = _band(-ath, [(50.0, "回撤浅", 20.0), (80.0, "回撤中等", 50.0),
                             (95.0, "回撤深", 75.0),
                             (float("inf"), "回撤极深", 90.0)])
    return DimensionResult("drawdown", 2.0, "scored", band, pts,
                           ["ath_change_pct"], f"距 ATH {ath:.2f}%",
                           severe=pts >= 90.0)


_DIMENSIONS = [_dim_liquidity, _dim_dilution, _dim_volatility,
               _dim_size, _dim_drawdown]
# 每维全部档位词 (矛盾检查: 叙述出现非实际档位词即违规)
DIM_BAND_VOCAB = {
    "liquidity": ["流动性薄弱", "流动性一般", "流动性充足", "量市比异常"],
    "dilution": ["稀释压力高", "稀释压力中等", "稀释压力低"],
    "volatility": ["波动低", "波动中等", "波动高", "波动极高"],
    "size": ["微盘", "小盘", "中盘", "大盘"],
    "drawdown": ["回撤浅", "回撤中等", "回撤深", "回撤极深"],
}


@dataclass
class Decision:
    decision_id: str
    rubric_version: str
    snapshot_id: str | None
    key: str
    dimensions: list
    missing_facts: list
    coverage: float
    composite: float | None
    verdict: str
    rule_fired: str
    timestamp_wall: float
    extreme_scored: bool = False   # 证据不足但已评分维度极端 (防信号被覆盖率吞没)

    def to_record(self) -> dict:
        """OPA EventV1 同构的决策记录: 输入/中间结果/版本/结论齐全可重放。"""
        return {
            "decision_id": self.decision_id,
            "rubric_version": self.rubric_version,
            "snapshot_id": self.snapshot_id,
            "key": self.key,
            "intermediate_results": [
                {"dimension": d.name, "state": d.state, "band": d.band,
                 "points": d.points, "evidence": d.evidence,
                 "reason": d.reason} for d in self.dimensions],
            "missing_facts": self.missing_facts,
            "coverage": round(self.coverage, 4),
            "composite": None if self.composite is None
            else round(self.composite, 2),
            "verdict": self.verdict,
            "verdict_label": VERDICT_LABELS[self.verdict],
            "rule_fired": self.rule_fired,
            "extreme_scored": self.extreme_scored,
            "timestamp_wall": self.timestamp_wall,
            "replay_excludes": ["timestamp_wall"],
        }


def evaluate_rubric(store: FactStore, missing_facts: list, key: str,
                    snapshot_id: str | None = None,
                    clock=time.time) -> Decision:
    """三态评分 + 显式 default 结论规则 (顺序求值, 记录命中规则)。"""
    dims = [fn(store) for fn in _DIMENSIONS]
    total_w = sum(d.weight for d in dims)
    scored = [d for d in dims if d.state == "scored"]
    coverage = sum(d.weight for d in scored) / total_w
    composite = None
    if scored:
        composite = (sum(d.points * d.weight for d in scored)
                     / sum(d.weight for d in scored))
    severe = [d for d in scored if d.severe]

    # 结论规则 (OPA default 教训: undefined 必须有显式落点)
    if coverage < 0.5:
        verdict, rule = "INSUFFICIENT_DATA", "R1 coverage<0.5 -> default"
    elif len(severe) >= 2:
        verdict, rule = "HIGH_RISK", "R2 >=2 severe dimensions"
    elif composite >= 65.0:
        verdict, rule = "HIGH_RISK", "R3 composite>=65"
    elif severe:
        verdict, rule = "CAUTION", "R4 single severe dimension caps verdict"
    elif composite >= 45.0:
        verdict, rule = "CAUTION", "R5 composite>=45"
    elif composite >= 25.0:
        verdict, rule = "WATCH", "R6 composite>=25"
    elif coverage < 1.0:
        verdict, rule = "WATCH", "R7 coverage<1.0 caps healthy verdict"
    else:
        verdict, rule = "RELATIVELY_HEALTHY", "R8 composite<25 & coverage==1.0"
    # 双向封顶: 低覆盖率下不下最重结论 (证据少时 severe 主导会误判)
    if verdict == "HIGH_RISK" and coverage < 0.75:
        verdict = "CAUTION"
        rule += " -> coverage<0.75 downgrades HIGH_RISK to CAUTION"
    extreme = (verdict == "INSUFFICIENT_DATA" and composite is not None
               and composite >= 65.0)
    decision_id = uuid.uuid5(
        uuid.NAMESPACE_URL,
        f"longtail|{snapshot_id}|{key}|{RUBRIC_VERSION}|{verdict}|{rule}|"
        f"{composite}").hex
    return Decision(decision_id, RUBRIC_VERSION, snapshot_id, key,
                    dims, list(missing_facts), coverage, composite,
                    verdict, rule, clock(), extreme)


# ---------------------------------------------------------------- 叙述奖励门控

_PLACEHOLDER_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_]+)(?::([^}]+))?\}\}")


def _prose_only(template: str) -> str:
    """去掉占位符后的散文 (矛盾检查只看 LLM 自由措辞)。"""
    return _PLACEHOLDER_RE.sub("", template)


_NEGATIONS = "不未无非没"


def _asserted(prose: str, word: str) -> bool:
    """word 是否以断言形式出现: 前 4 字内带否定字 (并不薄弱) 不算断言。"""
    for m in re.finditer(re.escape(word), prose):
        prefix = prose[max(0, m.start() - 4):m.start()]
        if any(c in prefix for c in _NEGATIONS):
            continue
        return True
    return False


# 中文数字/量词: 绕过 ASCII 数字扫描的定量断言 (一百四十/三倍/九成/腰斩)
_CN_NUMERAL_RE = re.compile(
    r"[一二两三四五六七八九十百千万亿]{2,}"
    r"|[一二两三四五六七八九十百千万亿](?:倍|成|番)"
    r"|翻了|腰斩|过亿|上亿")


def narrative_reward(template: str, store: FactStore,
                     decision: Decision) -> tuple:
    """纯代码 reward (DSPy reward_fn 同构, 可单测): 返回 (reward, violations)。

    reward = 0.5*溯源全过 + 0.3*证据引用达标 + 0.2*无矛盾措辞。
    发布门禁要求 reward == 1.0 (三项全满), reward 只作尝试间选择。
    """
    violations = []
    # 0) 畸形占位符: 单花括号 {x} / 三花括号不会被渲染, 数字会静默丢失
    for m in re.finditer(r"(?<!\{)\{([a-zA-Z0-9_]+)\}(?!\})", template):
        violations.append({
            "kind": "grounding", "token": m.group(0), "pos": m.start(),
            "reason": f"畸形占位符 {m.group(0)!r}, 应为 "
                      f"{{{{{m.group(1)}}}}}"})
    if "{{{" in template or "}}}" in template:
        violations.append({
            "kind": "grounding", "token": "{{{", "pos": template.find("{{{"),
            "reason": "三花括号占位符不会被渲染"})
    # 0b) spec 白名单: 占位符不允许指定格式 (spec 可把数字改写成谎言)
    for m in _PLACEHOLDER_RE.finditer(template):
        if m.group(2):
            violations.append({
                "kind": "grounding", "token": m.group(0), "pos": m.start(),
                "reason": f"占位符 {m.group(0)!r} 带格式 spec, 不允许 "
                          f"(格式由代码统一渲染)"})
    # 1) 锚点溯源 (v2 位置绑定门禁)
    try:
        text, anchors = render_with_anchors(template, store)
        grounding = verify_anchored(text, anchors, store)
    except GroundingError as exc:
        grounding = [{"token": "", "pos": 0, "reason": str(exc)}]
    for v in grounding:
        violations.append({"kind": "grounding", **v})
    # 2) 证据引用: 至少 3 个不同 fact 占位符
    refs = {m.group(1) for m in _PLACEHOLDER_RE.finditer(template)}
    known = {f.fact_id for f in store.all()}
    refs &= known
    if len(refs) < 3:
        violations.append({
            "kind": "evidence_refs", "pos": 0,
            "reason": f"叙述只引用 {len(refs)} 个证据占位符, 至少需要 3 个"})
    evidence_union = {e for d in decision.dimensions if d.state == "scored"
                      for e in d.evidence}
    if refs and evidence_union and not (refs & evidence_union):
        violations.append({
            "kind": "evidence_refs", "pos": 0,
            "reason": "引用占位符未包含任何已评分维度的证据 (凑数引用不算)"})
    # 3) 矛盾措辞: 结论词表 + 分维档位词表
    prose = _prose_only(template)
    for word in VERDICT_FORBIDDEN.get(decision.verdict, []):
        if _asserted(prose, word):
            violations.append({
                "kind": "verdict_contradiction", "pos": prose.find(word),
                "reason": f"措辞 {word!r} 与代码结论 "
                          f"{VERDICT_LABELS[decision.verdict]!r} 矛盾"})
    for d in decision.dimensions:
        for word in DIM_BAND_VOCAB[d.name]:
            if d.state == "scored" and word == d.band:
                continue
            if _asserted(prose, word):
                reason = (f"措辞 {word!r} 与 {d.name} 实际档位 {d.band!r} 矛盾"
                          if d.state == "scored"
                          else f"{d.name} 维度数据不足, 措辞 {word!r} 属无据断言")
                violations.append({
                    "kind": "band_contradiction", "pos": prose.find(word),
                    "reason": reason})
    # 中文数字/量词定量断言 (ASCII 扫描抓不到)
    cn = _CN_NUMERAL_RE.search(re.sub(
        r"万一|二十四小时|三十天|一百天", "", prose))
    if cn:
        violations.append({
            "kind": "grounding", "token": cn.group(0), "pos": cn.start(),
            "reason": f"中文数字/量词 {cn.group(0)!r} 属无据定量断言, "
                      f"数字只能用占位符"})
    grounding_ok = not any(v["kind"] == "grounding" for v in violations)
    contradiction_ok = not any(
        v["kind"] in ("verdict_contradiction", "band_contradiction")
        for v in violations)
    refs_score = min(1.0, len(refs) / 3.0)
    if any(v["kind"] == "evidence_refs" for v in violations):
        refs_score *= 0.5   # 引用不达标 (数量或相关性) 不得满分
    reward = (0.5 * (1.0 if grounding_ok else 0.0)
              + 0.3 * refs_score
              + 0.2 * (1.0 if contradiction_ok else 0.0))
    return reward, violations


def _feedback(violations: list, store: FactStore, decision: Decision) -> str:
    """代码点名反馈 (不含新数字): 违规清单 + 可用占位符 + 档位词表。"""
    named = "; ".join(f"[{v['kind']}] {v['reason']}" for v in violations)
    ids = ", ".join(f.fact_id for f in store.all())
    bands = "; ".join(
        f"{d.name}={d.band}" if d.state == "scored"
        else f"{d.name}=数据不足(不得断言档位)"
        for d in decision.dimensions)
    return (f"上一稿违规: {named}。数字只能用占位符: {ids}。"
            f"各维档位 (措辞必须与之一致): {bands}。"
            f"结论已由代码判定为 {VERDICT_LABELS[decision.verdict]!r}, "
            f"叙述不得给出相反断言。")


def refine_narrative(llm_fn, store: FactStore, decision: Decision,
                     max_attempts: int = 3, fail_count: int = 2) -> dict:
    """Refine 式有界循环 + 硬复检门禁。

    llm_fn(feedback, context) -> 模板字符串。达标 (reward==1.0) 立即
    短路; 否则保留最高分尝试作选择参考, 但发布门禁只认 1.0 ——
    未达标一律弃权 (修 DSPy 返回未达标最优的陷阱)。llm 连续抛错
    fail_count 次提前弃权 (fail_count 语义)。"""
    context = {
        "verdict_label": VERDICT_LABELS[decision.verdict],
        "dimensions": [
            {"name": d.name, "state": d.state, "band": d.band,
             "evidence": d.evidence} for d in decision.dimensions],
        "fact_ids": [f.fact_id for f in store.all()],
        "missing_facts": decision.missing_facts,
    }
    feedback, attempts, best = "", [], None
    llm_errors = 0
    for n in range(1, max_attempts + 1):
        try:
            template = llm_fn(feedback, context)
        except Exception as exc:  # llm 故障计入 fail_count, 不当违规
            llm_errors += 1
            attempts.append({"attempt": n, "error": f"{type(exc).__name__}: {exc}"})
            if llm_errors >= fail_count:
                return {"abstained": True, "reason": "llm_unavailable",
                        "failed_attempts": attempts}
            feedback = "上一轮生成失败, 请重新生成完整叙述模板。"
            continue
        try:
            reward, violations = narrative_reward(template, store, decision)
        except Exception as exc:  # 校验器异常不当违规也不崩循环
            attempts.append({"attempt": n,
                             "error": f"reward {type(exc).__name__}: {exc}"})
            feedback = "上一轮校验异常, 请重新生成完整叙述模板。"
            continue
        attempts.append({"attempt": n, "reward": round(reward, 3),
                         "violations": violations})
        if best is None or reward > best[0]:
            best = (reward, template)
        if reward >= 1.0:
            return {"abstained": False, "template": template,
                    "reward": reward, "attempts": attempts}
        feedback = _feedback(violations, store, decision)
    best_txt = f"{best[0]:.2f}" if best is not None else "none"
    return {"abstained": True,
            "reason": f"narrative reward <1.0 after {max_attempts} attempts "
                      f"(best {best_txt}); 未达标最优不发布",
            "failed_attempts": attempts}


# ---------------------------------------------------------------- 端到端 v5

def _header(decision: Decision) -> str:
    """结论句由代码渲染: 结论标签是代码字符串, 数字走占位符。"""
    if decision.verdict == "INSUFFICIENT_DATA":
        note = ("已评分维度风险极端, 证据补齐前不得视为低风险。"
                if decision.extreme_scored else "")
        return (f"尽调结论:{VERDICT_LABELS[decision.verdict]}"
                f"(证据覆盖率 {{{{coverage_pct}}}})。{note}")
    return (f"尽调结论:{VERDICT_LABELS[decision.verdict]}"
            f"(综合风险分 {{{{risk_composite}}}}, "
            f"证据覆盖率 {{{{coverage_pct}}}})。")


def build_diligence(payload: dict, key: str, llm_fn,
                    snapshot_id: str | None = None) -> dict:
    """摄入 -> 三态评分 -> 决策记录 -> 叙述门控 -> 锚定报告。

    DataError (坏数据) 上抛; 叙述未达标 -> 弃权包 (含决策记录, 结论
    本身仍可审计); 成功 -> 全文 + 锚点 + 溯源表 + 决策记录。"""
    store = FactStore()
    missing = ingest_extended(payload, store)
    decision = evaluate_rubric(store, missing, key, snapshot_id)
    store.add_raw("coverage_pct", decision.coverage * 100.0, "pct",
                  f"rubric:{RUBRIC_VERSION}")
    if decision.composite is not None:
        store.add_raw("risk_composite", decision.composite, "score",
                      f"rubric:{RUBRIC_VERSION}")
    refined = refine_narrative(llm_fn, store, decision)
    record = decision.to_record()
    if refined["abstained"]:
        return {"abstained": True, "reason": refined["reason"],
                "decision": record,
                "failed_attempts": refined["failed_attempts"]}
    template = _header(decision) + refined["template"]
    text, anchors = render_with_anchors(template, store)
    violations = verify_anchored(text, anchors, store)
    if violations:  # 二次校验失败: 按弃权处理 (坏叙述不发布, 结论仍可审计)
        named = "; ".join(f"{v.get('fact_id') or v.get('token')!r}: "
                          f"{v['reason']}" for v in violations)
        return {"abstained": True,
                "reason": f"final anchored verification failed: {named}",
                "decision": record,
                "failed_attempts": refined["attempts"]}
    return {
        "abstained": False,
        "snapshot_id": snapshot_id,
        "key": key,
        "text": text,
        "anchors": [{"fact_id": a.fact_id, "exact": a.exact,
                     "start": a.start, "end": a.end,
                     "prefix": a.prefix, "suffix": a.suffix,
                     "spec": a.spec} for a in anchors],
        "provenance": store.provenance_table(),
        "decision": record,
        "narrative_attempts": refined["attempts"],
    }


def build_diligence_v5(plane: DurablePlane, key: str, llm_fn,
                       data_class: str = "price") -> dict:
    """v4 数据面 (双时钟门禁) + v5 尽调核心。上游滞后强制重取一次。"""
    snap = plane.fetch(key, data_class)
    try:
        plane.require_fresh(snap)
    except (UpstreamStaleError, MissingUpstreamTimeError):
        snap = plane.fetch(key, data_class, force=True)
        plane.require_fresh(snap)
    result = build_diligence(snap.payload, key, llm_fn, snap.snapshot_id)
    result["fetched_wall"] = snap.fetched_wall
    result["upstream_time"] = snap.upstream_time
    return result


def replay_diligence_v5(plane: DurablePlane, snapshot_id: str,
                        llm_fn) -> dict:
    """凭快照重放: 不打上游、不查新鲜度; 同快照同 rubric 必得同结论。"""
    snap = plane.get(snapshot_id)
    return build_diligence(snap.payload, snap.key, llm_fn, snap.snapshot_id)
