"""位置绑定溯源 — Long Tail 数字溯源 v2 (2026-12-03 21:30 轮)。

模式来源 (只学方法论, 代码原创):
  - hypothesis/client 锚定层 (annotator/anchoring/match-quote.ts +
    types.ts TextQuoteAnchor; 同项目 hypothesis/h 3,193 stars BSD-2,
    2026-12-01 有推送; client 本身 744 stars): 锚点 = exact 引文 +
    前后各 32 字符上下文 (prefix/suffix) + 位置 hint; 重锚定时先精确
    搜索、再按 quote/prefix/suffix/位置加权打分 (50/20/20/2, hint 只
    作 tie-breaker), 无可接受匹配返回 null (fail-closed)。其测试证明
    上下文能消歧重复引文 ("before us" 出现两次靠 prefix 区分)。
  - run-llama/llama_index CitationQueryEngine (~53k stars, MIT,
    2026-12-03 有推送): 把检索节点切成 512 字符块并编号 "Source N:",
    提示词要求模型内联引用 [N] 且"只在明确引用时才引"。反面教训:
    引用正确性只靠提示词信任, 没有代码校验 [N] 是否指对了源 ——
    Long Tail 不能继承这种信任, 绑定必须由代码验证。

本轮核心 (修今早 11:00 轮自评缺口): 今早 verify_text 按"数值等价"溯源
—— 每个数字 token 只要能匹配任意一个事实就放行。两个事实数值接近或
散文把 A 的数字安到 B 头上时, 值对、源错, 校验照样通过。本模块升级为
位置绑定: 渲染时为每个占位符记录锚点 (fact_id, 渲染串, 起止偏移,
前后 32 字符指纹); 发布门禁逐锚点核对"该位置上的串 == 该事实的格式
化值", 并要求全文每个数字 token 都落在某个锚点内 (覆盖检查)。

与 hypothesis 的两处故意分歧 (金融溯源比标注 UX 更严):
  1. 数字永不模糊匹配: hypothesis 对引文做编辑距离模糊匹配; 数字改一
     位就是另一个事实, exact 必须逐字相等, 只借它的上下文消歧思想。
  2. 并列即弃权: hypothesis 打分取最高分、hint 破平局; 溯源遇到两个
     上下文完全相同的候选位置时拒绝猜测 (AmbiguousAnchor), 位置 hint
     只进诊断信息, 绝不把并列"破"成接受。

适用: 数字由代码渲染进终稿, 之后可能经历偏移平移的变换 (Markdown→
HTML、文首加标题、远离数字的文案润色) —— 重锚定恢复偏移后复验。
不适用: 模型自由重写含数字的句子 (应重新渲染, 不是重锚定); 编辑落
在数字 32 字符上下文内 (指纹失效, fail-closed 要求重渲染); 数字在图
片/独立渲染的表格里 (须逐单元格锚点, 本原型未覆盖)。
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass

from grounded_report import (  # noqa: E402
    FactStore, GroundingError, _PLACEHOLDER, _TOKEN, _format_value,
    _token_value, ingest_coingecko,
)

CONTEXT_LEN = 32  # hypothesis TextQuoteAnchor.fromRange 的 contextLen


class AmbiguousAnchor(GroundingError):
    """重锚定出现多个上下文完全相同的候选位置: 拒绝猜测, 整份弃权。"""


@dataclass(frozen=True)
class Anchor:
    fact_id: str
    exact: str          # 该位置上渲染出的字符串 (如 "$123.46")
    start: int          # 在当前文本中的起始偏移
    end: int            # 结束偏移 (不含)
    prefix: str         # 渲染时 exact 之前至多 32 字符
    suffix: str         # 渲染时 exact 之后至多 32 字符
    spec: str = ""      # 占位符格式规格 (空 = 按 unit 默认)


def render_with_anchors(template: str, store: FactStore):
    """渲染模板并为每个占位符落锚点。未知 fact_id 点名拒绝 (沿用 v1)。"""
    parts, anchors, pos, last = [], [], 0, 0
    for m in _PLACEHOLDER.finditer(template):
        head = template[last:m.start()]
        parts.append(head)
        pos += len(head)
        fact = store.get(m.group(1))
        exact = _format_value(fact, m.group(2))
        anchors.append(Anchor(fact.fact_id, exact, pos, pos + len(exact),
                              "", "", m.group(2) or ""))
        parts.append(exact)
        pos += len(exact)
        last = m.end()
    parts.append(template[last:])
    text = "".join(parts)
    anchors = [
        Anchor(a.fact_id, a.exact, a.start, a.end,
               text[max(0, a.start - CONTEXT_LEN):a.start],
               text[a.end:a.end + CONTEXT_LEN], a.spec)
        for a in anchors
    ]
    return text, anchors


def verify_anchored(text: str, anchors: list, store: FactStore,
                    allowlist: dict | None = None) -> list:
    """位置绑定发布门禁。返回违规清单 (空 = 通过)。

    与 v1 verify_text 的本质区别: token 不再与"任意事实"比对, 而是与
    "它所在锚点的事实"比对; 且锚点外的数字 token 一律违规 (allowlist
    除外), 哪怕它恰好等于某个事实的值。
    """
    allowlist = allowlist or {}
    violations = []

    prev_end = 0
    for a in anchors:
        if a.start < prev_end:
            violations.append({"fact_id": a.fact_id, "pos": a.start,
                               "reason": "anchors overlap or out of order"})
        prev_end = max(prev_end, a.end)
        if not (0 <= a.start <= a.end <= len(text)):
            violations.append({"fact_id": a.fact_id, "pos": a.start,
                               "reason": "anchor out of bounds"})
            continue
        expected = _format_value(store.get(a.fact_id), a.spec or None)
        if text[a.start:a.end] != a.exact or a.exact != expected:
            violations.append({
                "fact_id": a.fact_id, "pos": a.start,
                "reason": f"span holds {text[a.start:a.end]!r}, "
                          f"fact {a.fact_id!r} renders {expected!r}"})
        if text[a.start - len(a.prefix):a.start] != a.prefix:
            violations.append({"fact_id": a.fact_id, "pos": a.start,
                               "reason": "prefix fingerprint mismatch"})
        if text[a.end:a.end + len(a.suffix)] != a.suffix:
            violations.append({"fact_id": a.fact_id, "pos": a.start,
                               "reason": "suffix fingerprint mismatch"})

    spans = [(a.start, a.end) for a in anchors]
    for m in _TOKEN.finditer(text):
        if any(s <= m.start() and m.end() <= e for s, e in spans):
            continue
        value, _, _ = _token_value(m)
        if value in allowlist:
            continue
        violations.append({
            "token": m.group(0), "pos": m.start(),
            "reason": "number outside every anchor span"})
    return violations


def _context_matches(text: str, start: int, end: int, a: Anchor) -> bool:
    return (text[start - len(a.prefix):start] == a.prefix
            and text[end:end + len(a.suffix)] == a.suffix)


def reanchor(text: str, anchors: list) -> list:
    """文本变换后按 exact+上下文指纹恢复锚点偏移。

    每个锚点: 精确搜索 exact 的全部出现位置, 只保留上下文指纹逐字
    相等的候选。恰好 1 个 -> 新偏移; 0 个 -> GroundingError (数字被改
    或上下文被动过, 须重渲染); 多个 -> AmbiguousAnchor (拒绝猜测)。
    数字不做任何模糊匹配; 旧偏移 hint 只写进错误诊断。
    """
    out = []
    for a in anchors:
        candidates, i = [], text.find(a.exact)
        while i != -1:
            if _context_matches(text, i, i + len(a.exact), a):
                candidates.append(i)
            i = text.find(a.exact, i + 1)
        if not candidates:
            raise GroundingError(
                f"anchor {a.fact_id!r} ({a.exact!r}, was @{a.start}) "
                f"not found with intact context; re-render required")
        if len(candidates) > 1:
            raise AmbiguousAnchor(
                f"anchor {a.fact_id!r} ({a.exact!r}) matches "
                f"{len(candidates)} positions {candidates} with identical "
                f"context; refusing to guess")
        s = candidates[0]
        out.append(Anchor(a.fact_id, a.exact, s, s + len(a.exact),
                          a.prefix, a.suffix, a.spec))
    return out


def verify_after_transform(text: str, anchors: list, store: FactStore,
                           allowlist: dict | None = None) -> list:
    """变换后全流程: 先重锚定, 再跑位置绑定门禁。"""
    return verify_anchored(text, reanchor(text, anchors), store, allowlist)


def build_report_v2(payload: dict, template: str,
                    allowlist: dict | None = None) -> dict:
    """摄入 -> 代码派生 -> 带锚渲染 -> 位置绑定门禁。违规整份拒绝。"""
    store = FactStore()
    ingest_coingecko(payload, store)
    store.derive("mcap_to_fdv", "ratio", "market_cap_usd / fdv_usd",
                 ("market_cap_usd", "fdv_usd"), lambda mc, fdv: mc / fdv)
    store.derive("volume_to_mcap", "ratio", "volume_24h_usd / market_cap_usd",
                 ("volume_24h_usd", "market_cap_usd"), lambda v, mc: v / mc)
    text, anchors = render_with_anchors(template, store)
    violations = verify_anchored(text, anchors, store, allowlist)
    if violations:
        named = "; ".join(
            f"{v.get('fact_id') or v.get('token')!r}@{v['pos']}: {v['reason']}"
            for v in violations)
        raise GroundingError(f"anchored verification failed: {named}")
    return {"text": text, "anchors": anchors,
            "provenance": store.provenance_table(), "store": store}
