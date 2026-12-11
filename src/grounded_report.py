"""数字溯源报告构建器 — Long Tail 代币尽调 agent 原型 (2026-12-03 11:00 轮)。

模式来源 (只学方法论, 代码原创):
  - virattt/ai-hedge-fund (64,955 stars, MIT, 2026-11-09 有推送):
    分析师 agent 在代码里确定性计算信号 (技术面/基本面指标), LLM 只做
    综合叙述与最终决策, 数字不由 LLM 生成。核心分离: 代码算数, 模型叙述。
  - 567-labs/instructor (14,168 stars, MIT, 2026-11-30 有推送):
    结构化输出先过 schema 校验, 校验失败把错误喂回重试; 输出不可信直到
    通过校验。本原型把"校验"从类型层推进到数值溯源层: 报告里每个数字
    必须能指回一个已登记的事实 (原始字段或代码派生量), 指不回即整份拒绝。
组合 (本轮核心): 叙述模板只允许 {{fact_id}} 占位符, 数字由事实库渲染;
渲染后独立校验器扫描全文数字 token, 逐个与事实库比对 (含四舍五入与
K/M/B 缩放的等价渲染), 裸数字 (模型手写/幻觉) 一律点名拒绝。
适用: 每个数字都要可溯源的尽调/研报/看板文案; 派生量 (比率、变化额)
      必须在代码里算并登记公式与输入, 不许模型心算。
不适用: 纯文学叙述 (数字本就是修辞); 事实库覆盖不到的常识数字须显式
        进 allowlist 并写明理由, 不能默默放行。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable, Optional


class GroundingError(Exception):
    """数字溯源失败: 未知占位符、裸数字、重复登记等。整份报告作废。"""


class DataError(Exception):
    """数据层错误 (payload 缺字段): 按 ai-hedge-fund 失败契约上抛, 不弃权。

    失败契约 (llm_agent.py): 数据层错误 PROPAGATE (坏快照绝不静默变中性
    结论); 模型输出/校验失败 ABSTAIN (弃权出结论)。两类绝不混。
    """


@dataclass(frozen=True)
class Fact:
    fact_id: str
    value: float
    unit: str                       # "usd" | "pct" | "ratio" | "count"
    source: str                     # 原始: "coingecko:/coins/{id}.market_data.current_price.usd"
    kind: str = "raw"               # "raw" | "derived"
    formula: str = ""               # derived 时: 人读公式, 如 "market_cap / fdv"
    inputs: tuple = ()              # derived 时: 输入 fact_id 链


@dataclass
class FactStore:
    _facts: dict = field(default_factory=dict)

    def add_raw(self, fact_id: str, value: float, unit: str, source: str) -> Fact:
        if fact_id in self._facts:
            raise GroundingError(f"duplicate fact_id {fact_id!r}")
        fact = Fact(fact_id, float(value), unit, source)
        self._facts[fact_id] = fact
        return fact

    def derive(self, fact_id: str, unit: str, formula: str,
               inputs: tuple, fn: Callable[..., float]) -> Fact:
        """派生量只能由代码算: 值由 fn(输入值...) 决定, 调用方给不了数字。"""
        if fact_id in self._facts:
            raise GroundingError(f"duplicate fact_id {fact_id!r}")
        missing = [i for i in inputs if i not in self._facts]
        if missing:
            raise GroundingError(f"derive {fact_id!r}: unknown inputs {missing}")
        value = float(fn(*[self._facts[i].value for i in inputs]))
        fact = Fact(fact_id, value, unit,
                    source="derived:" + ",".join(inputs),
                    kind="derived", formula=formula, inputs=tuple(inputs))
        self._facts[fact_id] = fact
        return fact

    def get(self, fact_id: str) -> Fact:
        if fact_id not in self._facts:
            raise GroundingError(f"unknown fact_id {fact_id!r}")
        return self._facts[fact_id]

    def all(self) -> list:
        return list(self._facts.values())

    def provenance_table(self) -> list:
        """每个数字一行溯源: id -> 值 -> 来源/公式。随报告一起交付。"""
        rows = []
        for f in self._facts.values():
            origin = f.source if f.kind == "raw" else f"{f.formula}  <- {', '.join(f.inputs)}"
            rows.append({"fact_id": f.fact_id, "value": f.value,
                         "unit": f.unit, "origin": origin})
        return rows


# ---------------------------------------------------------------- 渲染
_PLACEHOLDER = re.compile(r"\{\{\s*([a-zA-Z0-9_]+)(?::([^}]+))?\}\}")


def _format_value(fact: Fact, spec: Optional[str]) -> str:
    if spec:
        return format(fact.value, spec)
    if fact.unit == "usd":
        # 亚分代币 (长尾常态) 用定点有效数字, 否则 $0.00 把数字渲染没了;
        # .6g 对 1.7e-06 出科学计数法 (录屏/报告不可读), 改 Decimal 定点:
        # repr 最短往返 -> normalize 去尾零 -> 'f' 定点, 精度不丢、无指数
        if 0 < abs(fact.value) < 1:
            from decimal import Decimal
            return "$" + format(Decimal(repr(fact.value)).normalize(), "f")
        return f"${fact.value:,.2f}"
    if fact.unit == "pct":
        return f"{fact.value:+.2f}%"
    if fact.unit == "pct_plain":
        return f"{fact.value:.2f}%"
    if fact.unit == "ratio":
        return f"{fact.value:.4f}"
    if fact.unit == "score":
        return f"{fact.value:.1f}"
    return f"{fact.value:,.0f}"


def render(template: str, store: FactStore) -> str:
    """模板里的数字只能来自占位符; 未知 fact_id 点名拒绝。"""
    def sub(m: re.Match) -> str:
        return _format_value(store.get(m.group(1)), m.group(2))
    return _PLACEHOLDER.sub(sub, template)


# ---------------------------------------------------------------- 校验
# 数字 token: 可带 $ 前缀、千分位、小数、% 或 K/M/B 缩放后缀
_TOKEN = re.compile(
    r"(?P<dollar>\$)?(?P<num>[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?|[+-]?\d+(?:\.\d+)?)"
    r"(?P<scale>[KMB])?(?P<pct>%)?")
_SCALE = {"K": 1e3, "M": 1e6, "B": 1e9}


def _token_value(m: re.Match) -> tuple:
    raw = m.group("num").replace(",", "")
    value = float(raw)
    decimals = len(raw.split(".")[1]) if "." in raw else 0
    scale = _SCALE.get(m.group("scale") or "", 1.0)
    return value * scale, decimals, scale


def _matches_fact(value: float, decimals: int, scale: float, fact: Fact) -> bool:
    """token 与事实等价: 按 token 的小数位与缩放四舍五入后须逐数相等。

    例: 事实 1234567890, token "$1.23B" -> round(1234567890/1e9, 2)=1.23 等价;
        token "$1.23M" -> 1230000 != 事实, 不等价 (缩放写错数量级必须抓)。
    """
    if scale == 1.0:
        return round(fact.value, decimals) == value
    return round(fact.value / scale, decimals) == value / scale


def verify_text(text: str, store: FactStore,
                allowlist: Optional[dict] = None) -> list:
    """扫描全文数字 token, 逐个溯源。返回违规清单 (空 = 通过)。

    allowlist: {数值: 理由}, 仅限窗口/年份等非数据数字, 必须写明理由。
    """
    allowlist = allowlist or {}
    facts = store.all()
    violations = []
    for m in _TOKEN.finditer(text):
        value, decimals, scale = _token_value(m)
        if any(_matches_fact(value, decimals, scale, f) for f in facts):
            continue
        if value in allowlist:
            continue
        violations.append({
            "token": m.group(0), "value": value, "pos": m.start(),
            "reason": "no fact in store renders to this number",
        })
    return violations


# ---------------------------------------------------------------- 端到端
def ingest_coingecko(payload: dict, store: FactStore) -> None:
    """显式字段映射登记原始事实; 缺字段点名拒绝, 不猜不补。"""
    md = payload.get("market_data") or {}
    fields = [
        ("price_usd", (md.get("current_price") or {}).get("usd"), "usd",
         "coingecko:/coins/{id}.market_data.current_price.usd"),
        ("market_cap_usd", (md.get("market_cap") or {}).get("usd"), "usd",
         "coingecko:/coins/{id}.market_data.market_cap.usd"),
        ("fdv_usd", (md.get("fully_diluted_valuation") or {}).get("usd"), "usd",
         "coingecko:/coins/{id}.market_data.fully_diluted_valuation.usd"),
        ("change_24h_pct", md.get("price_change_percentage_24h"), "pct",
         "coingecko:/coins/{id}.market_data.price_change_percentage_24h"),
        ("volume_24h_usd", (md.get("total_volume") or {}).get("usd"), "usd",
         "coingecko:/coins/{id}.market_data.total_volume.usd"),
    ]
    for fact_id, value, unit, source in fields:
        if value is None:
            raise DataError(f"payload missing field for {fact_id!r}")
        store.add_raw(fact_id, value, unit, source)


def build_report(payload: dict, template: str,
                 allowlist: Optional[dict] = None) -> dict:
    """摄入 -> 代码派生 -> 渲染 -> 独立校验。任一违规整份拒绝。"""
    store = FactStore()
    ingest_coingecko(payload, store)
    store.derive("mcap_to_fdv", "ratio", "market_cap_usd / fdv_usd",
                 ("market_cap_usd", "fdv_usd"), lambda mc, fdv: mc / fdv)
    store.derive("volume_to_mcap", "ratio", "volume_24h_usd / market_cap_usd",
                 ("volume_24h_usd", "market_cap_usd"), lambda v, mc: v / mc)
    text = render(template, store)
    violations = verify_text(text, store, allowlist)
    if violations:
        named = "; ".join(f"{v['token']!r}@{v['pos']}" for v in violations)
        raise GroundingError(f"ungrounded numbers in report: {named}")
    return {"text": text, "provenance": store.provenance_table()}


# ---------------------------------------------------------------- reask 循环
def reask_feedback(violations: list, store: FactStore) -> str:
    """instructor reask 模式: 把校验错误点名喂回模型, 而不是笼统说"重试"。

    反馈须含: 每个违规 token、可用 fact_id 清单、占位符写法。模型下一稿
    只改被点名处; 反馈不含任何新数字 (数字只能来自事实库)。
    """
    named = "; ".join(f"{v['token']!r} (pos {v['pos']})" for v in violations)
    ids = ", ".join(f.fact_id for f in store.all())
    return (f"以下数字无法溯源, 必须删除或改用占位符: {named}。"
            f"可用占位符: {ids}。写法示例: {{{{price_usd}}}}。")


def build_with_reask(payload: dict, template_fn: Callable[[str], str],
                     max_attempts: int = 3,
                     allowlist: Optional[dict] = None) -> dict:
    """有界 reask 循环: 校验失败 -> 点名反馈 -> 模型重写; 耗尽 -> 弃权。

    template_fn(feedback) -> 模板字符串 (首轮 feedback 为空串)。
    数据层错误 (DataError) 直接上抛不进循环; 弃权结果带全部失败尝试记录
    (instructor InstructorRetryException.failed_attempts 同款), 供复盘。
    """
    store = FactStore()
    ingest_coingecko(payload, store)          # DataError 在此上抛
    store.derive("mcap_to_fdv", "ratio", "market_cap_usd / fdv_usd",
                 ("market_cap_usd", "fdv_usd"), lambda mc, fdv: mc / fdv)
    store.derive("volume_to_mcap", "ratio", "volume_24h_usd / market_cap_usd",
                 ("volume_24h_usd", "market_cap_usd"), lambda v, mc: v / mc)

    feedback, attempts = "", []
    for n in range(1, max_attempts + 1):
        template = template_fn(feedback)
        try:
            text = render(template, store)
        except GroundingError as exc:
            attempts.append({"attempt": n, "error": str(exc)})
            feedback = f"占位符错误: {exc}。可用占位符: " + \
                ", ".join(f.fact_id for f in store.all())
            continue
        violations = verify_text(text, store, allowlist)
        if not violations:
            return {"abstained": False, "text": text,
                    "provenance": store.provenance_table(),
                    "attempts": n}
        attempts.append({"attempt": n, "violations": violations})
        feedback = reask_feedback(violations, store)
    return {"abstained": True,
            "reason": f"grounding failed after {max_attempts} attempts",
            "failed_attempts": attempts}
