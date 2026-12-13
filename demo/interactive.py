import marimo

__generated_with = "0.26.1"
app = marimo.App(width="medium")


@app.cell
def _():
    import base64
    import copy
    import zlib

    import marimo as mo
    from dataclasses import dataclass
    from dataclasses import dataclass, field
    from datetime import datetime, timezone
    import hashlib
    import json
    import math
    import re
    import time
    import uuid

    return (base64, copy, dataclass, datetime, field, hashlib, json, math, mo, re, time, timezone, uuid, zlib,)


@app.cell
def _(mo):
    mo.md(
        """
        # Long Tail — attack the bundle yourself

        Every figure in this report is either a CoinGecko field shown
        with its exact field path, or a value derived in code from
        such fields with its formula shown. Tamper-evident, not
        tamper-proof: sealing proves the bundle was not changed
        after sealing, not that it was true when sealed. The LLM
        writes prose only; scores, arithmetic and publish gates are
        computed in code. This page runs the **same verifier** that
        ships in `src/diligence_service.py` (extracted mechanically
        by `demo/build_interactive.py`, agreement-tested against the
        core) entirely in your browser — no server, no API key.

        Data powered by [CoinGecko](https://www.coingecko.com)
        (Powered by CoinGecko · Data by Coingecko API). The shipped
        payload material is a point-in-time snapshot truncated to
        the fields the rubric consumes.

        **Live verification, not a screenshot.** Nothing on this
        page is pre-rendered: the VERIFIED banner below is computed
        in your browser when the page loads (Pyodide cold start,
        ~15-20s on desktop; the banner appears only after the
        verifier has actually run). Change the Tamper class below
        to re-run the verifier live and watch it refuse.

        Pick a tamper below. The clean bundle verifies; every tamper
        is refused with the failing check named. Toggle **rehash** to
        see why a recomputed digest alone cannot save a forged bundle:
        the deeper checks re-derive the decision from the snapshot.
        """
    )
    return


@app.cell
def _(dataclass, datetime, field, hashlib, json, math, re, time, timezone, uuid):
    # ---- verifier: AST-extracted closure of verify_bundle /
    # bundle_digest from src/*.py (see demo/build_interactive.py).
    # Do not edit by hand; regenerate instead.
    @dataclass(frozen=True)
    class Anchor:
        fact_id: str
        exact: str
        start: int
        end: int
        prefix: str
        suffix: str
        spec: str = ''


    BUNDLE_VERSION = 'longtail-bundle-1'


    @dataclass(frozen=True)
    class Fact:
        fact_id: str
        value: float
        unit: str
        source: str
        kind: str = 'raw'
        formula: str = ''
        inputs: tuple = ()


    class GroundingError(Exception):
        """数字溯源失败: 未知占位符、裸数字、重复登记等。整份报告作废。"""


    @dataclass
    class FactStore:
        _facts: dict = field(default_factory=dict)

        def add_raw(self, fact_id: str, value: float, unit: str, source: str) -> Fact:
            if fact_id in self._facts:
                raise GroundingError(f'duplicate fact_id {fact_id!r}')
            fact = Fact(fact_id, float(value), unit, source)
            self._facts[fact_id] = fact
            return fact

        def derive(self, fact_id: str, unit: str, formula: str, inputs: tuple, fn: object) -> Fact:
            """派生量只能由代码算: 值由 fn(输入值...) 决定, 调用方给不了数字。"""
            if fact_id in self._facts:
                raise GroundingError(f'duplicate fact_id {fact_id!r}')
            missing = [i for i in inputs if i not in self._facts]
            if missing:
                raise GroundingError(f'derive {fact_id!r}: unknown inputs {missing}')
            value = float(fn(*[self._facts[i].value for i in inputs]))
            fact = Fact(fact_id, value, unit, source='derived:' + ','.join(inputs), kind='derived', formula=formula, inputs=tuple(inputs))
            self._facts[fact_id] = fact
            return fact

        def get(self, fact_id: str) -> Fact:
            if fact_id not in self._facts:
                raise GroundingError(f'unknown fact_id {fact_id!r}')
            return self._facts[fact_id]

        def all(self) -> list:
            return list(self._facts.values())

        def provenance_table(self) -> list:
            """每个数字一行溯源: id -> 值 -> 来源/公式。随报告一起交付。"""
            rows = []
            for f in self._facts.values():
                origin = f.source if f.kind == 'raw' else f'{f.formula}  <- {', '.join(f.inputs)}'
                rows.append({'fact_id': f.fact_id, 'value': f.value, 'unit': f.unit, 'origin': origin})
            return rows


    RUBRIC_VERSION = 'longtail-rubric-1.2.0'


    SKEW_TOLERANCE_S = 120.0


    VERDICT_LABELS = {'INSUFFICIENT_DATA': 'Insufficient data', 'HIGH_RISK': 'High risk', 'CAUTION': 'Caution', 'WATCH': 'Watch', 'RELATIVELY_HEALTHY': 'Relatively healthy'}


    class _CheckFailed(Exception):
        """单项校验失败 (点名原因, 由 verify_bundle 收集)。"""


    class _EmbeddedSnap:
        """嵌入材料拼出的最小快照视图 (重导只用 payload/key/id)。"""

        def __init__(self, payload, key, snapshot_id):
            self.payload = payload
            self.key = key
            self.snapshot_id = snapshot_id


    def _canonical_bytes(obj) -> bytes:
        """规范 JSON 字节: 复用 snapshot_plane 口径, 拒绝 NaN/Inf。

        json.dumps 默认允许 NaN/Infinity 输出非法 JSON; 摘要材料里出现
        非有限数说明上游已坏, 必须拒绝而不是给坏数据发摘要。
        """
        return json.dumps(obj, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode('utf-8')


    def _fail(check: str, detail: str) -> dict:
        return {'check': check, 'detail': detail}


    def canonical_json(payload) -> str:
        """键排序 + 紧凑分隔的规范 JSON: 同内容必同串 (与键序无关)。"""
        return json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=False)


    def snapshot_id_for(key: str, data_class: str, payload) -> str:
        """内容寻址 id = hash(key + data_class + payload)。

        只 hash payload 会让"同内容、不同数据类"的两份快照撞同一 id 并
        在存储里互相覆盖 (测试实测抓到: price 与 metadata 同 payload 时
        新鲜度判断串类)。把逻辑流身份 (key+类) 纳入哈希: 同流同内容
        仍同 id (去重), 跨流永不相撞。fetched_at 不入哈希: 重取到逐字
        相同的内容应命中同一快照, 只刷新观测时间。
        """
        material = {'key': key, 'data_class': data_class, 'payload': payload}
        return hashlib.sha256(canonical_json(material).encode('utf-8')).hexdigest()


    def _material_error(material, snapshot_id, key):
        """嵌入材料形状+绑定校验。返回错误字符串, 无误返回 None。"""
        if not isinstance(material, dict):
            return f'snapshot_material is not an object: {type(material).__name__}'
        if set(material) != {'key', 'data_class', 'payload'}:
            return f"snapshot_material fields {sorted(material)!r} != ['data_class', 'key', 'payload']; unverified fields are not allowed in verification material"
        if not isinstance(material['key'], str) or not material['key']:
            return 'snapshot_material.key is not a non-empty string'
        if not isinstance(material['data_class'], str) or not material['data_class']:
            return 'snapshot_material.data_class is not a non-empty string'
        if not isinstance(material['payload'], dict):
            return 'snapshot_material.payload is not an object'
        if material['key'] != key:
            return f'snapshot_material key {material['key']!r} != bundle key {key!r}'
        recomputed = snapshot_id_for(material['key'], material['data_class'], material['payload'])
        if recomputed != snapshot_id:
            return f'embedded snapshot material does not hash to snapshot_id: material hashes to {recomputed[:16]}…, bundle claims {str(snapshot_id)[:16]}…'
        return None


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
            parts.append('{{' + a.fact_id + '}}')
            cursor = a.end
        parts.append(text[cursor:])
        return ''.join(parts)


    _DIGEST_DOMAIN = b'\x00longtail-bundle-v1\x00'


    def bundle_digest(bundle: dict) -> str:
        """包摘要: 域分隔前缀 + 规范 JSON(bundle 去 bundle_digest 字段)。"""
        material = {k: v for k, v in bundle.items() if k != 'bundle_digest'}
        return hashlib.sha256(_DIGEST_DOMAIN + _canonical_bytes(material)).hexdigest()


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
        extreme_scored: bool = False

        def to_record(self) -> dict:
            """OPA EventV1 同构的决策记录: 输入/中间结果/版本/结论齐全可重放。"""
            return {'decision_id': self.decision_id, 'rubric_version': self.rubric_version, 'snapshot_id': self.snapshot_id, 'key': self.key, 'intermediate_results': [{'dimension': d.name, 'state': d.state, 'band': d.band, 'points': d.points, 'evidence': d.evidence, 'reason': d.reason} for d in self.dimensions], 'missing_facts': self.missing_facts, 'coverage': round(self.coverage, 4), 'composite': None if self.composite is None else round(self.composite, 2), 'verdict': self.verdict, 'verdict_label': VERDICT_LABELS[self.verdict], 'rule_fired': self.rule_fired, 'extreme_scored': self.extreme_scored, 'timestamp_wall': self.timestamp_wall, 'replay_excludes': ['timestamp_wall']}


    @dataclass
    class DimensionResult:
        name: str
        weight: float
        state: str
        band: str = ''
        points: float | None = None
        evidence: list = field(default_factory=list)
        reason: str = ''
        severe: bool = False


    def _band(value: float, cuts: list) -> tuple:
        """cuts: [(上界含, 档位, 分)] 自低到高; 返回 (档位, 分)。"""
        for hi, label, points in cuts:
            if value <= hi:
                return (label, points)
        return (cuts[-1][1], cuts[-1][2])


    def _fact(store: FactStore, fact_id: str) -> float | None:
        try:
            return store.get(fact_id).value
        except GroundingError:
            return None


    def _dim_dilution(store: FactStore) -> DimensionResult:
        circ, total = (_fact(store, 'circulating_supply'), _fact(store, 'total_supply'))
        if circ == 0 and total == 0:
            return DimensionResult('dilution', 3.0, 'undefined', reason='circulating/total supply both zero; data anomaly, dilution cannot be judged')
        ratio = _fact(store, 'mcap_to_fdv')
        if ratio is None:
            return DimensionResult('dilution', 3.0, 'undefined', reason='missing fdv_usd or market_cap_usd; dilution/unlock pressure cannot be judged (common for long-tail tokens; never treated as low dilution)')
        band, pts = _band(ratio, [(0.5, 'high dilution pressure', 85.0), (0.8, 'moderate dilution pressure', 45.0), (float('inf'), 'low dilution pressure', 10.0)])
        return DimensionResult('dilution', 3.0, 'scored', band, pts, ['mcap_to_fdv'], f'market cap / FDV {ratio:.4f}', severe=pts >= 85.0)


    def _dim_drawdown(store: FactStore) -> DimensionResult:
        ath = _fact(store, 'ath_change_pct')
        if ath is None:
            return DimensionResult('drawdown', 2.0, 'undefined', reason='missing ath_change_pct; drawdown from ATH cannot be judged')
        band, pts = _band(-ath, [(50.0, 'shallow drawdown', 20.0), (80.0, 'moderate drawdown', 50.0), (95.0, 'deep drawdown', 75.0), (float('inf'), 'extreme drawdown', 90.0)])
        return DimensionResult('drawdown', 2.0, 'scored', band, pts, ['ath_change_pct'], f'{ath:.2f}% from ATH', severe=pts >= 90.0)


    def _dim_liquidity(store: FactStore) -> DimensionResult:
        ratio = _fact(store, 'volume_to_mcap')
        if ratio is None:
            return DimensionResult('liquidity', 3.0, 'undefined', reason='missing volume_24h_usd or market_cap_usd (or zero market cap); liquidity cannot be judged')
        band, pts = _band(ratio, [(0.03, 'thin liquidity', 85.0), (0.1, 'moderate liquidity', 45.0), (1.0, 'ample liquidity', 10.0), (float('inf'), 'abnormal volume ratio', 85.0)])
        return DimensionResult('liquidity', 3.0, 'scored', band, pts, ['volume_to_mcap'], f'volume-to-market-cap {ratio:.4f}', severe=pts >= 85.0)


    def _dim_size(store: FactStore) -> DimensionResult:
        mcap = _fact(store, 'market_cap_usd')
        if mcap is None or mcap <= 0:
            return DimensionResult('size', 2.0, 'undefined', reason='missing market_cap_usd or zero market cap; size cannot be judged')
        band, pts = _band(mcap, [(10000000.0, 'micro-cap', 80.0), (100000000.0, 'small-cap', 55.0), (1000000000.0, 'mid-cap', 30.0), (float('inf'), 'large-cap', 10.0)])
        return DimensionResult('size', 2.0, 'scored', band, pts, ['market_cap_usd'], f'market cap ${mcap:,.0f}', severe=pts >= 80.0)


    def _dim_volatility(store: FactStore) -> DimensionResult:
        cands = []
        c24 = _fact(store, 'change_24h_pct')
        if c24 is not None:
            band, pts = _band(abs(c24), [(5.0, 'low volatility', 15.0), (15.0, 'moderate volatility', 40.0), (30.0, 'high volatility', 65.0), (float('inf'), 'extreme volatility', 90.0)])
            cands.append((pts, band, ['change_24h_pct'], f'|24h| {abs(c24):.2f}%'))
        c7 = _fact(store, 'change_7d_pct')
        if c7 is not None:
            band, pts = _band(abs(c7), [(10.0, 'low volatility', 15.0), (30.0, 'moderate volatility', 40.0), (60.0, 'high volatility', 65.0), (float('inf'), 'extreme volatility', 90.0)])
            cands.append((pts, band, ['change_7d_pct'], f'|7d| {abs(c7):.2f}%'))
        if not cands:
            return DimensionResult('volatility', 2.0, 'undefined', reason='missing change_24h_pct and change_7d_pct; volatility cannot be judged')
        pts, band, ev, note = max(cands, key=lambda c: c[0])
        return DimensionResult('volatility', 2.0, 'scored', band, pts, ev, note, severe=pts >= 90.0)


    _DIMENSIONS = [_dim_liquidity, _dim_dilution, _dim_volatility, _dim_size, _dim_drawdown]


    def evaluate_rubric(store: FactStore, missing_facts: list, key: str, snapshot_id: str | None=None, clock=time.time) -> Decision:
        """三态评分 + 显式 default 结论规则 (顺序求值, 记录命中规则)。"""
        dims = [fn(store) for fn in _DIMENSIONS]
        total_w = sum((d.weight for d in dims))
        scored = [d for d in dims if d.state == 'scored']
        coverage = sum((d.weight for d in scored)) / total_w
        composite = None
        if scored:
            composite = sum((d.points * d.weight for d in scored)) / sum((d.weight for d in scored))
        severe = [d for d in scored if d.severe]
        if coverage < 0.5:
            verdict, rule = ('INSUFFICIENT_DATA', 'R1 coverage<0.5 -> default')
        elif len(severe) >= 2:
            verdict, rule = ('HIGH_RISK', 'R2 >=2 severe dimensions')
        elif composite >= 65.0:
            verdict, rule = ('HIGH_RISK', 'R3 composite>=65')
        elif severe:
            verdict, rule = ('CAUTION', 'R4 single severe dimension caps verdict')
        elif composite >= 45.0:
            verdict, rule = ('CAUTION', 'R5 composite>=45')
        elif composite >= 25.0:
            verdict, rule = ('WATCH', 'R6 composite>=25')
        elif coverage < 1.0:
            verdict, rule = ('WATCH', 'R7 coverage<1.0 caps healthy verdict')
        else:
            verdict, rule = ('RELATIVELY_HEALTHY', 'R8 composite<25 & coverage==1.0')
        if verdict == 'HIGH_RISK' and coverage < 0.75 and (not severe):
            verdict = 'CAUTION'
            rule += ' -> coverage<0.75 downgrades HIGH_RISK to CAUTION'
        extreme = coverage < 0.75 and composite is not None and (composite >= 65.0 or bool(severe))
        decision_id = uuid.uuid5(uuid.NAMESPACE_URL, f'longtail|{snapshot_id}|{key}|{RUBRIC_VERSION}|{verdict}|{rule}|{composite}').hex
        return Decision(decision_id, RUBRIC_VERSION, snapshot_id, key, dims, list(missing_facts), coverage, composite, verdict, rule, clock(), extreme)


    _UPSTREAM_PATHS = (('market_data', 'last_updated'), ('last_updated',), ('updated_at',), ('timestamp',))


    def _parse_time(value) -> float | None:
        if isinstance(value, (int, float)) and (not isinstance(value, bool)):
            v = float(value)
            return v / 1000.0 if v > 1000000000000.0 else v
        if isinstance(value, str):
            text = value.strip()
            try:
                dt = datetime.fromisoformat(text.replace('Z', '+00:00'))
            except ValueError:
                return None
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        return None


    def extract_upstream_time(payload: dict) -> float | None:
        """从 payload 提取上游事件时间 (epoch 秒); 无则 None, 不猜。

        认 ISO8601 (含 Z) 与 epoch 秒/毫秒数值。无法解析的值视为没有
        (由策略决定拒绝还是披露), 不抛错打断取数。
        """
        for path in _UPSTREAM_PATHS:
            node = payload
            for part in path:
                if not isinstance(node, dict) or part not in node:
                    node = None
                    break
                node = node[part]
            if node is None:
                continue
            parsed = _parse_time(node)
            if parsed is not None:
                return parsed
        return None


    class DataError(Exception):
        """数据层错误 (payload 缺字段): 按 ai-hedge-fund 失败契约上抛, 不弃权。

        失败契约 (llm_agent.py): 数据层错误 PROPAGATE (坏快照绝不静默变中性
        结论); 模型输出/校验失败 ABSTAIN (弃权出结论)。两类绝不混。
        """


    def _num(value, fact_id: str) -> float | None:
        """数值字段归一: None/缺失 -> None (undefined 证据); 非数值/负数 -> DataError。"""
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise DataError(f'field for {fact_id!r} is not numeric: {value!r}')
        try:
            v = float(value)
        except OverflowError:
            raise DataError(f'field for {fact_id!r} overflows float: {value!r}')
        if not math.isfinite(v):
            raise DataError(f'field for {fact_id!r} is not finite: {value!r}')
        return v


    def ingest_extended(payload: dict, store: FactStore) -> list:
        """宽容摄入: price 缺失/非法 -> DataError 上抛; 其余字段缺失记入
            missing 清单 (undefined 证据), 不整份作废。返回 missing fact_id 列表。"""
        if not isinstance(payload, dict):
            raise DataError(f'payload is not an object: {payload!r}')
        md = payload.get('market_data') or {}
        if not isinstance(md, dict):
            raise DataError(f'market_data is not an object: {md!r}')

        def _nested(key):
            v = md.get(key)
            if v is None:
                return {}
            if not isinstance(v, dict):
                raise DataError(f'field {key!r} is not an object: {v!r}')
            return v
        src = 'coingecko:/coins/{id}.market_data'
        fields = [('price_usd', _nested('current_price').get('usd'), 'usd', f'{src}.current_price.usd', True), ('market_cap_usd', _nested('market_cap').get('usd'), 'usd', f'{src}.market_cap.usd', False), ('fdv_usd', _nested('fully_diluted_valuation').get('usd'), 'usd', f'{src}.fully_diluted_valuation.usd', False), ('volume_24h_usd', _nested('total_volume').get('usd'), 'usd', f'{src}.total_volume.usd', False), ('change_24h_pct', md.get('price_change_percentage_24h'), 'pct', f'{src}.price_change_percentage_24h', False), ('change_7d_pct', md.get('price_change_percentage_7d'), 'pct', f'{src}.price_change_percentage_7d', False), ('ath_change_pct', _nested('ath_change_percentage').get('usd'), 'pct', f'{src}.ath_change_percentage.usd', False), ('circulating_supply', md.get('circulating_supply'), 'count', f'{src}.circulating_supply', False), ('total_supply', md.get('total_supply'), 'count', f'{src}.total_supply', False), ('market_cap_rank', md.get('market_cap_rank') if md.get('market_cap_rank') is not None else payload.get('market_cap_rank'), 'count', f'{src}.market_cap_rank', False)]
        missing = []
        for fact_id, raw, unit, source, required in fields:
            value = _num(raw, fact_id)
            if value is None:
                if required:
                    raise DataError(f'payload missing required field {fact_id!r}')
                missing.append(fact_id)
                continue
            if fact_id in ('price_usd', 'market_cap_usd', 'fdv_usd', 'volume_24h_usd') and value < 0:
                raise DataError(f'field {fact_id!r} is negative: {value}')
            if fact_id == 'price_usd' and value == 0:
                raise DataError('price_usd is zero; payload is degenerate')
            if fact_id == 'ath_change_pct' and (not -100.0 <= value <= 0.0):
                raise DataError(f'ath_change_pct out of [-100,0]: {value}')
            if fact_id in ('change_24h_pct', 'change_7d_pct') and value < -100.0:
                raise DataError(f'field {fact_id!r} below -100%: {value}')
            if fact_id in ('circulating_supply', 'total_supply') and value < 0:
                raise DataError(f'field {fact_id!r} is negative: {value}')
            if fact_id == 'market_cap_rank' and (value < 1 or value != int(value)):
                raise DataError(f'market_cap_rank not a positive integer: {value}')
            store.add_raw(fact_id, value, unit, source)
        have = {f.fact_id for f in store.all()}
        if {'market_cap_usd', 'fdv_usd'} <= have and store.get('market_cap_usd').value > 0 and (store.get('fdv_usd').value > 0):
            if store.get('market_cap_usd').value > store.get('fdv_usd').value * 1.01:
                missing.append('mcap_to_fdv')
            else:
                store.derive('mcap_to_fdv', 'ratio', 'market_cap_usd / fdv_usd', ('market_cap_usd', 'fdv_usd'), lambda mc, fdv: mc / fdv)
        if {'volume_24h_usd', 'market_cap_usd'} <= have and store.get('market_cap_usd').value > 0:
            store.derive('volume_to_mcap', 'ratio', 'volume_24h_usd / market_cap_usd', ('volume_24h_usd', 'market_cap_usd'), lambda v, mc: v / mc)
        if {'circulating_supply', 'total_supply'} <= have and store.get('circulating_supply').value > store.get('total_supply').value:
            raise DataError('circulating_supply exceeds total_supply')
        if {'circulating_supply', 'total_supply'} <= have and store.get('total_supply').value > 0:
            store.derive('supply_ratio', 'ratio', 'circulating_supply / total_supply', ('circulating_supply', 'total_supply'), lambda c, t: c / t)
        return missing


    DIM_BAND_VOCAB = {'liquidity': ['thin liquidity', 'moderate liquidity', 'ample liquidity', 'abnormal volume ratio'], 'dilution': ['high dilution pressure', 'moderate dilution pressure', 'low dilution pressure'], 'volatility': ['low volatility', 'moderate volatility', 'high volatility', 'extreme volatility'], 'size': ['micro-cap', 'small-cap', 'mid-cap', 'large-cap'], 'drawdown': ['shallow drawdown', 'moderate drawdown', 'deep drawdown', 'extreme drawdown']}


    VERDICT_FORBIDDEN = {'HIGH_RISK': ['low risk', 'relatively healthy', 'reassuring', 'safe'], 'CAUTION': ['low risk', 'relatively healthy', 'reassuring'], 'WATCH': ['low risk', 'relatively healthy', 'high risk', 'dangerous'], 'RELATIVELY_HEALTHY': ['high risk', 'dangerous', 'avoid', 'caution'], 'INSUFFICIENT_DATA': ['low risk', 'high risk', 'relatively healthy', 'dangerous', 'safe', 'reassuring']}


    _CN_NUMERAL_RE = re.compile('[一二两三四五六七八九十百千万亿萬億兆壹贰叁肆伍陆柒捌玖拾佰仟]{2,}|[一二两三四五六七八九十百千万亿萬億兆壹贰叁肆伍陆柒捌玖拾佰仟](?:倍|成|番|折)|翻了|翻倍|腰斩|过亿|上亿|过半')


    _PLACEHOLDER_RE = re.compile('\\{\\{\\s*([a-zA-Z0-9_]+)(?::([^}]+))?\\}\\}')


    _NEGATIONS = '不未无非没'


    _NEGATION_FALSE_FRIENDS = ('not only', 'no doubt', 'notably', 'nonetheless', 'notwithstanding', 'no wonder')


    _NEGATION_WORDS = ('not ', 'no ', 'never ', "n't ", 'without ')


    def _asserted(prose: str, word: str, allow_negation: bool=True) -> bool:
        """True if word appears asserted. A genuine negation just before it
        ("not low risk", 并非薄弱) suppresses; false friends ("not only",
        "no doubt", 非常/未来) do not; double negation counts as asserted.
        allow_negation=False (undefined dimensions) grants no exemption."""
        low = prose.lower()
        for m in re.finditer(re.escape(word.lower()), low):
            if not allow_negation:
                return True
            wide = low[max(0, m.start() - 24):m.start()]
            for ff in _NEGATION_FALSE_FRIENDS:
                wide = wide.replace(ff, '')
            for ff in ('非常', '无疑', '未来', '不仅', '不但', '毫无', '无论', '非凡'):
                wide = wide.replace(ff, '')
            hits = sum((wide.count(w) for w in _NEGATION_WORDS))
            hits += sum((1 for c in wide[-4:] if c in _NEGATIONS))
            if hits == 1:
                continue
            return True
        return False


    def _prose_only(template: str) -> str:
        """去掉占位符后的散文 (矛盾检查只看 LLM 自由措辞)。"""
        return _PLACEHOLDER_RE.sub('', template)


    CONTEXT_LEN = 32


    _PLACEHOLDER = re.compile('\\{\\{\\s*([a-zA-Z0-9_]+)(?::([^}]+))?\\}\\}')


    def _format_value(fact: Fact, spec: object) -> str:
        if spec:
            return format(fact.value, spec)
        if fact.unit == 'usd':
            if 0 < abs(fact.value) < 1:
                from decimal import Decimal
                return '$' + format(Decimal(repr(fact.value)).normalize(), 'f')
            return f'${fact.value:,.2f}'
        if fact.unit == 'pct':
            return f'{fact.value:+.2f}%'
        if fact.unit == 'pct_plain':
            return f'{fact.value:.2f}%'
        if fact.unit == 'ratio':
            return f'{fact.value:.4f}'
        if fact.unit == 'score':
            return f'{fact.value:.1f}'
        return f'{fact.value:,.0f}'


    def render_with_anchors(template: str, store: FactStore):
        """渲染模板并为每个占位符落锚点。未知 fact_id 点名拒绝 (沿用 v1)。"""
        parts, anchors, pos, last = ([], [], 0, 0)
        for m in _PLACEHOLDER.finditer(template):
            head = template[last:m.start()]
            parts.append(head)
            pos += len(head)
            fact = store.get(m.group(1))
            exact = _format_value(fact, m.group(2))
            anchors.append(Anchor(fact.fact_id, exact, pos, pos + len(exact), '', '', m.group(2) or ''))
            parts.append(exact)
            pos += len(exact)
            last = m.end()
        parts.append(template[last:])
        text = ''.join(parts)
        anchors = [Anchor(a.fact_id, a.exact, a.start, a.end, text[max(0, a.start - CONTEXT_LEN):a.start], text[a.end:a.end + CONTEXT_LEN], a.spec) for a in anchors]
        return (text, anchors)


    _TOKEN = re.compile('(?P<dollar>\\$)?(?P<num>[+-]?\\d{1,3}(?:,\\d{3})+(?:\\.\\d+)?|[+-]?\\d+(?:\\.\\d+)?)(?P<scale>[KMB])?(?P<pct>%)?')


    _SCALE = {'K': 1000.0, 'M': 1000000.0, 'B': 1000000000.0}


    def _token_value(m: re.Match) -> tuple:
        raw = m.group('num').replace(',', '')
        value = float(raw)
        decimals = len(raw.split('.')[1]) if '.' in raw else 0
        scale = _SCALE.get(m.group('scale') or '', 1.0)
        return (value * scale, decimals, scale)


    def verify_anchored(text: str, anchors: list, store: FactStore, allowlist: dict | None=None) -> list:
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
                violations.append({'fact_id': a.fact_id, 'pos': a.start, 'reason': 'anchors overlap or out of order'})
            prev_end = max(prev_end, a.end)
            if not 0 <= a.start <= a.end <= len(text):
                violations.append({'fact_id': a.fact_id, 'pos': a.start, 'reason': 'anchor out of bounds'})
                continue
            expected = _format_value(store.get(a.fact_id), a.spec or None)
            if text[a.start:a.end] != a.exact or a.exact != expected:
                violations.append({'fact_id': a.fact_id, 'pos': a.start, 'reason': f'span holds {text[a.start:a.end]!r}, fact {a.fact_id!r} renders {expected!r}'})
            if text[a.start - len(a.prefix):a.start] != a.prefix:
                violations.append({'fact_id': a.fact_id, 'pos': a.start, 'reason': 'prefix fingerprint mismatch'})
            if text[a.end:a.end + len(a.suffix)] != a.suffix:
                violations.append({'fact_id': a.fact_id, 'pos': a.start, 'reason': 'suffix fingerprint mismatch'})
        spans = [(a.start, a.end) for a in anchors]
        for m in _TOKEN.finditer(text):
            if any((s <= m.start() and m.end() <= e for s, e in spans)):
                continue
            value, _, _ = _token_value(m)
            if value in allowlist:
                continue
            violations.append({'token': m.group(0), 'pos': m.start(), 'reason': 'number outside every anchor span'})
        return violations


    def narrative_reward(template: str, store: FactStore, decision: Decision) -> tuple:
        """纯代码 reward (DSPy reward_fn 同构, 可单测): 返回 (reward, violations)。

            reward = 0.5*溯源全过 + 0.3*证据引用达标 + 0.2*无矛盾措辞。
            发布门禁要求 reward == 1.0 (三项全满), reward 只作尝试间选择。
            """
        violations = []
        for m in re.finditer('(?<!\\{)\\{([a-zA-Z0-9_]+)\\}(?!\\})', template):
            violations.append({'kind': 'grounding', 'token': m.group(0), 'pos': m.start(), 'reason': f'malformed placeholder {m.group(0)!r}, expected {{{{{m.group(1)}}}}}'})
        stripped = _PLACEHOLDER_RE.sub('', template)
        if '{{' in stripped or '}}' in stripped:
            violations.append({'kind': 'grounding', 'token': '{{', 'pos': stripped.find('{{'), 'reason': 'unclosed placeholder would leak into the text'})
        if '{{{' in template or '}}}' in template:
            violations.append({'kind': 'grounding', 'token': '{{{', 'pos': template.find('{{{'), 'reason': 'triple-brace placeholders never render'})
        for m in _PLACEHOLDER_RE.finditer(template):
            if m.group(2):
                violations.append({'kind': 'grounding', 'token': m.group(0), 'pos': m.start(), 'reason': f'placeholder {m.group(0)!r} carries a format spec; formatting is owned by code'})
        try:
            text, anchors = render_with_anchors(template, store)
            grounding = verify_anchored(text, anchors, store)
        except GroundingError as exc:
            grounding = [{'token': '', 'pos': 0, 'reason': str(exc)}]
        for v in grounding:
            violations.append({'kind': 'grounding', **v})
        refs = {m.group(1) for m in _PLACEHOLDER_RE.finditer(template)}
        known = {f.fact_id for f in store.all()}
        refs &= known
        if len(refs) < 3:
            violations.append({'kind': 'evidence_refs', 'pos': 0, 'reason': f'narrative cites only {len(refs)} evidence placeholders; at least 3 required'})
        evidence_union = {e for d in decision.dimensions if d.state == 'scored' for e in d.evidence}
        _DERIVED_INPUTS = {'volume_to_mcap': {'volume_24h_usd', 'market_cap_usd'}, 'mcap_to_fdv': {'market_cap_usd', 'fdv_usd'}, 'supply_ratio': {'circulating_supply', 'total_supply'}}
        allowed_refs = {'price_usd', 'coverage_pct', 'risk_composite', 'market_cap_rank'}
        for e in evidence_union:
            allowed_refs.add(e)
            allowed_refs |= _DERIVED_INPUTS.get(e, set())
        _DIM_INPUTS = {'liquidity': {'volume_to_mcap', 'volume_24h_usd', 'market_cap_usd'}, 'dilution': {'mcap_to_fdv', 'market_cap_usd', 'fdv_usd', 'supply_ratio', 'circulating_supply', 'total_supply'}, 'volatility': {'change_24h_pct', 'change_7d_pct'}, 'size': {'market_cap_usd'}, 'drawdown': {'ath_change_pct'}}
        for d in decision.dimensions:
            if d.state == 'scored':
                allowed_refs |= _DIM_INPUTS.get(d.name, set())
        stray = refs - allowed_refs
        if stray:
            violations.append({'kind': 'evidence_refs', 'pos': 0, 'reason': f'placeholder cites facts outside scored-dimension evidence {sorted(stray)} (all refs must land inside scored evidence)'})
        if refs and evidence_union and (not refs & evidence_union):
            violations.append({'kind': 'evidence_refs', 'pos': 0, 'reason': 'cited placeholders include no scored-dimension evidence'})
        prose = _prose_only(template)
        for word in VERDICT_FORBIDDEN.get(decision.verdict, []):
            if _asserted(prose, word):
                violations.append({'kind': 'verdict_contradiction', 'pos': prose.find(word), 'reason': f'wording {word!r} contradicts the code verdict {VERDICT_LABELS[decision.verdict]!r}'})
        for d in decision.dimensions:
            for word in DIM_BAND_VOCAB[d.name]:
                if d.state == 'scored' and word == d.band:
                    continue
                if _asserted(prose, word, allow_negation=d.state == 'scored'):
                    reason = f'wording {word!r} contradicts the actual {d.name} band {d.band!r}' if d.state == 'scored' else f'{d.name} has insufficient data; wording {word!r} is an unsupported assertion'
                    violations.append({'kind': 'band_contradiction', 'pos': prose.find(word), 'reason': reason})
        import unicodedata
        cn = _CN_NUMERAL_RE.search(re.sub('万一|二十四小时|三十天|一百天', '', unicodedata.normalize('NFKC', prose)))
        if cn:
            violations.append({'kind': 'grounding', 'token': cn.group(0), 'pos': cn.start(), 'reason': f'Chinese numeral/quantifier {cn.group(0)!r} is an unsupported quantitative claim; numbers may only come from placeholders'})
        grounding_ok = not any((v['kind'] == 'grounding' for v in violations))
        contradiction_ok = not any((v['kind'] in ('verdict_contradiction', 'band_contradiction') for v in violations))
        refs_score = min(1.0, len(refs) / 3.0)
        if any((v['kind'] == 'evidence_refs' for v in violations)):
            refs_score *= 0.5
        reward = 0.5 * (1.0 if grounding_ok else 0.0) + 0.3 * refs_score + 0.2 * (1.0 if contradiction_ok else 0.0)
        return (reward, violations)


    def verify_bundle(bundle, plane: object=None) -> dict:
        """离线验证发布包。返回 {ok, failures, checks}。

        Rekor 式组合校验: 每项独立执行、失败点名、收集全部失败
        (Rekor 逐项抛错即停; 本服务收集全部供录屏演示一次看清所有
        破损点 —— 有意分歧, ok 判定仍是零失败才通过)。
        验证不查新鲜度: 新鲜度是发布门禁, 验证只管完整性与重导一致。

        快照材料来源 (cosign bundle 式, 2026-12-06 轮): 包内嵌入的
        snapshot_material 是随包走的证据, 验证方的信任锚是 rubric
        代码+版本钉扎与内容寻址哈希; plane 给定时再与快照仓交叉
        核对 (两源不一致即失败)。两者皆无时点名失败
        (snapshot material not provided), 绝不静默跳过快照校验。
        嵌入单源时 upstream_time 锚定到 payload 自带上游时间戳
        (last_updated), fetched_wall 只受 skew 下限约束 (本地观测
        时间无离线锚, 是嵌入路径唯一弱于仓源的声明)。
        """
        failures: list = []
        checks: list = []

        def run(name, fn):
            checks.append(name)
            try:
                fn()
            except _CheckFailed as exc:
                failures.append(_fail(name, str(exc)))
            except Exception as exc:
                failures.append(_fail(name, f'{type(exc).__name__}: {exc}'))
        _TOP_FIELDS = {'bundle_version', 'abstained', 'reason', 'snapshot_id', 'key', 'text', 'anchors', 'provenance', 'decision', 'fetched_wall', 'upstream_time', 'bundle_digest', 'snapshot_material'}

        def structure():
            if not isinstance(bundle, dict):
                raise _CheckFailed(f'bundle is not an object: {type(bundle).__name__}')
            unknown = set(bundle) - _TOP_FIELDS
            if unknown:
                raise _CheckFailed(f'unknown top-level fields {sorted(unknown)!r}; unverified fields are not allowed in a bundle')
            for field_name in ('bundle_version', 'abstained', 'snapshot_id', 'key', 'decision', 'bundle_digest'):
                if field_name not in bundle:
                    raise _CheckFailed(f'missing field {field_name!r}')
            if bundle['bundle_version'] != BUNDLE_VERSION:
                raise _CheckFailed(f'unknown bundle_version {bundle['bundle_version']!r}, verifier knows {BUNDLE_VERSION!r}')
            if not isinstance(bundle['abstained'], bool):
                raise _CheckFailed('abstained is not a boolean')
            sid = bundle['snapshot_id']
            if not isinstance(sid, str) or len(sid) != 64 or any((c not in '0123456789abcdef' for c in sid)):
                raise _CheckFailed(f'snapshot_id {sid!r} is not a 64-char lowercase hex digest; refusing type-confused snapshot ids')
            if not isinstance(bundle['key'], str) or not bundle['key']:
                raise _CheckFailed('key is not a non-empty string')
            if not isinstance(bundle['decision'], dict):
                raise _CheckFailed('decision is not an object')
            rubric = bundle['decision'].get('rubric_version')
            if rubric != RUBRIC_VERSION:
                raise _CheckFailed(f'rubric_version {rubric!r} != verifier {RUBRIC_VERSION!r}; refusing to verify under a different rubric (downgrade guard)')
            if 'snapshot_material' in bundle:
                material = bundle['snapshot_material']
                if not isinstance(material, dict) or set(material) != {'key', 'data_class', 'payload'}:
                    raise _CheckFailed('snapshot_material must be an object with exactly {key, data_class, payload}; unverified fields are not allowed in verification material')
                if not isinstance(material['payload'], dict):
                    raise _CheckFailed('snapshot_material.payload is not an object')
            if bundle['abstained']:
                carried = [f for f in ('text', 'anchors', 'provenance') if f in bundle]
                if carried:
                    raise _CheckFailed(f'abstention bundle must not carry narrative fields {carried!r}')
                if not isinstance(bundle.get('reason'), str):
                    raise _CheckFailed('abstention bundle missing reason')
            else:
                for field_name in ('text', 'anchors', 'provenance'):
                    if field_name not in bundle:
                        raise _CheckFailed(f'missing field {field_name!r}')
                if not isinstance(bundle['text'], str) or not isinstance(bundle['anchors'], list) or (not isinstance(bundle['provenance'], list)):
                    raise _CheckFailed('text/anchors/provenance type mismatch')
        run('structure', structure)
        if failures:
            return {'ok': False, 'failures': failures, 'checks': checks}

        def digest():
            actual = bundle_digest(bundle)
            if actual != bundle['bundle_digest']:
                raise _CheckFailed(f'bundle_digest mismatch: bundle says {bundle['bundle_digest'][:16]}…, recomputed {actual[:16]}…')
        run('digest', digest)
        snap_holder: dict = {}

        def snapshot_material():
            material = bundle.get('snapshot_material')
            if material is None:
                checks.append('snapshot_material(absent: store-only bundle)')
                return
            error = _material_error(material, bundle['snapshot_id'], bundle['key'])
            if error:
                raise _CheckFailed(error)
            snap_holder['embedded'] = material
        run('snapshot_material', snapshot_material)

        def snapshot_binding():
            store_snap = None
            if plane is not None:
                try:
                    store_snap = plane.get(bundle['snapshot_id'])
                except KeyError:
                    store_snap = None
            embedded = snap_holder.get('embedded')
            if store_snap is None and embedded is None:
                raise _CheckFailed(f'snapshot material not provided: bundle carries no embedded snapshot_material and no snapshot store entry resolves snapshot_id {str(bundle['snapshot_id'])[:16]}…')
            if bundle['decision'].get('snapshot_id') != bundle['snapshot_id']:
                raise _CheckFailed('decision.snapshot_id != bundle.snapshot_id')
            if store_snap is not None:
                snap = store_snap
                recomputed = snapshot_id_for(snap.key, snap.data_class, snap.payload)
                if recomputed != snap.snapshot_id:
                    raise _CheckFailed(f'snapshot store content does not hash to its id: stored {snap.snapshot_id[:16]}…, recomputed {recomputed[:16]}… (store tampered or corrupt)')
                if snap.key != bundle['key']:
                    raise _CheckFailed(f'bundle key {bundle['key']!r} != snapshot key {snap.key!r}')
                if embedded is not None:
                    if snap.data_class != embedded['data_class'] or canonical_json(snap.payload) != canonical_json(embedded['payload']):
                        raise _CheckFailed('embedded snapshot_material disagrees with snapshot store content')
                    checks.append('snapshot_source: embedded+store cross-checked')
                else:
                    checks.append('snapshot_source: store')
                for field_name, snap_value in (('fetched_wall', snap.fetched_wall), ('upstream_time', snap.upstream_time)):
                    if field_name in bundle and bundle[field_name] != snap_value:
                        raise _CheckFailed(f'bundle.{field_name} {bundle[field_name]!r} != snapshot {snap_value!r}')
                snap_holder['snap'] = snap
            else:
                if 'upstream_time' in bundle:
                    derived = extract_upstream_time(embedded['payload'])
                    if derived is None:
                        raise _CheckFailed('bundle claims upstream_time but embedded payload carries no parseable upstream timestamp')
                    if not isinstance(bundle['upstream_time'], (int, float)) or isinstance(bundle['upstream_time'], bool) or abs(bundle['upstream_time'] - derived) > 1.0:
                        raise _CheckFailed(f'bundle.upstream_time {bundle['upstream_time']!r} != payload upstream time {derived!r}')
                if 'fetched_wall' in bundle and 'upstream_time' in bundle:
                    if not isinstance(bundle['fetched_wall'], (int, float)) or isinstance(bundle['fetched_wall'], bool):
                        raise _CheckFailed('fetched_wall is not a number')
                    if bundle['fetched_wall'] < bundle['upstream_time'] - SKEW_TOLERANCE_S:
                        raise _CheckFailed(f'fetched_wall {bundle['fetched_wall']!r} precedes upstream_time {bundle['upstream_time']!r} beyond skew tolerance {SKEW_TOLERANCE_S:.0f}s')
                checks.append('snapshot_source: embedded (single-bundle offline; upstream time anchored to payload)')
                snap_holder['snap'] = _EmbeddedSnap(payload=embedded['payload'], key=embedded['key'], snapshot_id=bundle['snapshot_id'])
        run('snapshot_binding', snapshot_binding)
        if 'snap' not in snap_holder:
            return {'ok': False, 'failures': failures, 'checks': checks}
        snap = snap_holder['snap']
        rederived: dict = {}

        def rederive():
            store = FactStore()
            missing = ingest_extended(snap.payload, store)
            decision = evaluate_rubric(store, missing, snap.key, snap.snapshot_id)
            store.add_raw('coverage_pct', decision.coverage * 100.0, 'pct', f'rubric:{RUBRIC_VERSION}')
            if decision.composite is not None:
                store.add_raw('risk_composite', decision.composite, 'score', f'rubric:{RUBRIC_VERSION}')
            rederived['store'] = store
            rederived['decision'] = decision
            expected = decision.to_record()
            actual = bundle['decision']
            for field_name in ('decision_id', 'rubric_version', 'snapshot_id', 'key', 'missing_facts', 'coverage', 'composite', 'verdict', 'verdict_label', 'rule_fired', 'extreme_scored', 'intermediate_results'):
                if field_name not in actual:
                    raise _CheckFailed(f'decision.{field_name} missing; omission is not equality even when the re-derived value is None')
                if actual[field_name] != expected[field_name]:
                    raise _CheckFailed(f'decision.{field_name} mismatch: bundle has {actual[field_name]!r}, re-derived {expected[field_name]!r}')
        run('rederive_decision', rederive)
        if 'store' not in rederived:
            return {'ok': False, 'failures': failures, 'checks': checks}
        store = rederived['store']
        if not bundle['abstained']:

            def narrative():
                anchors = []
                for a in bundle['anchors']:
                    if not isinstance(a, dict):
                        raise _CheckFailed(f'anchor is not an object: {a!r}')
                    for field_name in ('fact_id', 'exact', 'start', 'end', 'prefix', 'suffix'):
                        if field_name not in a:
                            raise _CheckFailed(f'anchor missing field {field_name!r}')
                    if not isinstance(a['start'], int) or not isinstance(a['end'], int) or isinstance(a['start'], bool) or isinstance(a['end'], bool):
                        raise _CheckFailed(f'anchor offsets must be integers: {a!r}')
                    if a.get('spec', '') != '':
                        raise _CheckFailed(f'anchor {a['fact_id']!r} carries format spec {a.get('spec')!r}; specs are forbidden')
                    anchors.append(Anchor(a['fact_id'], a['exact'], a['start'], a['end'], a['prefix'], a['suffix'], ''))
                violations = verify_anchored(bundle['text'], anchors, store)
                if violations:
                    named = '; '.join((f'{v.get('fact_id') or v.get('token')!r}: {v['reason']}' for v in violations))
                    raise _CheckFailed(f'anchored verification failed: {named}')
                decision = rederived['decision']
                label = VERDICT_LABELS[decision.verdict]
                if not bundle['text'].startswith(f'Diligence verdict: {label}'):
                    raise _CheckFailed(f"text does not start with the code-rendered header 'Diligence verdict: {label}'")
                template = _reconstruct_template(bundle['text'], anchors)
                reward, reward_violations = narrative_reward(template, store, decision)
                if reward < 1.0 or reward_violations:
                    named = '; '.join((v['reason'] for v in reward_violations))
                    raise _CheckFailed(f'narrative reward re-check failed (reward={reward}): {named}')
                if _canonical_bytes(bundle['provenance']) != _canonical_bytes(store.provenance_table()):
                    raise _CheckFailed('provenance table does not match re-derived fact store')
            run('narrative_anchors', narrative)
        else:
            checks.append('narrative_anchors(skipped: abstention bundle verifies decision only)')
        return {'ok': not failures, 'failures': failures, 'checks': checks}
    return bundle_digest, verify_bundle


@app.cell
def _(base64, json, zlib):
    _BUNDLE_B64 = (
        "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"
    )
    bundle_clean = json.loads(zlib.decompress(base64.b64decode(_BUNDLE_B64)))
    return (bundle_clean,)


@app.cell
def _(bundle_clean, mo):
    _price = bundle_clean["snapshot_material"]["payload"]["market_data"][
        "current_price"
    ]["usd"]
    mo.md(
        f"""
        **Shipped bundle** — verdict
        `{bundle_clean["decision"]["verdict"]}`, snapshot
        `{bundle_clean["snapshot_id"][:16]}…`, payload price
        `market_data.current_price.usd = {_price}` (the field the
        report's `$0.00000166` anchor traces to).
        """
    )
    return


@app.cell
def _(mo, result, tamper_choice):
    if result["ok"]:
        _banner = mo.callout(
            mo.md(
                f"**VERIFIED** — `{tamper_choice.value}` bundle passes "
                f"all {len(result['checks'])} checks; render allowed."
            ),
            kind="success",
        )
    else:
        _rows = "\n".join(
            f"| `{f['check']}` | {f['detail'][:180]} |"
            for f in result["failures"]
        )
        _banner = mo.callout(
            mo.md(
                f"**REFUSED (HTTP 422)** — `{tamper_choice.value}` "
                f"caught by {len(result['failures'])} check(s):\n\n"
                f"| check | detail |\n|---|---|\n{_rows}"
            ),
            kind="danger",
        )
    _banner
    return


@app.cell
def _(mo):
    tamper_choice = mo.ui.dropdown(
        options=[
            "clean",
            "text_digit_flip",
            "verdict_flip",
            "anchor_swap",
            "material_flip",
        ],
        value="clean",
        label="Tamper class",
    )
    forged_price = mo.ui.slider(
        start=0.00000166,
        stop=999.0,
        step=0.5,
        value=999.0,
        label="Forged payload price (material_flip)",
        show_value=True,
    )
    rehash = mo.ui.checkbox(
        value=True,
        label="Recompute bundle_digest after tampering (rehash)",
    )
    mo.vstack([tamper_choice, forged_price, rehash])
    return forged_price, rehash, tamper_choice


@app.cell
def _(bundle_clean, bundle_digest, copy, forged_price, rehash,
      tamper_choice, verify_bundle):
    def apply_tamper(bundle, kind, price, do_rehash):
        b = copy.deepcopy(bundle)
        if kind == "text_digit_flip":
            exact = next(
                a["exact"] for a in b["anchors"] if a["fact_id"] == "price_usd"
            )
            flipped = exact[:-1] + ("9" if exact[-1] != "9" else "8")
            b["text"] = b["text"].replace(exact, flipped, 1)
        elif kind == "verdict_flip":
            b["decision"]["verdict"] = "RELATIVELY_HEALTHY"
            b["decision"]["verdict_label"] = "相对健康"
        elif kind == "anchor_swap":
            b["anchors"][0]["fact_id"], b["anchors"][1]["fact_id"] = (
                b["anchors"][1]["fact_id"],
                b["anchors"][0]["fact_id"],
            )
        elif kind == "material_flip":
            b["snapshot_material"]["payload"]["market_data"][
                "current_price"
            ]["usd"] = float(price)
        if kind != "clean" and do_rehash:
            b["bundle_digest"] = bundle_digest(b)
        return b

    attacked = apply_tamper(
        bundle_clean, tamper_choice.value, forged_price.value, rehash.value
    )
    result = verify_bundle(attacked)
    return attacked, result


@app.cell
def _(bundle_clean, bundle_digest, copy, mo, verify_bundle):
    # Self-test: clean + the four tamper classes of
    # scripts/tamper_repro.py (rehash defaults mirror that script).
    def _tampers(bundle):
        out = {}
        t1 = copy.deepcopy(bundle)
        exact = next(
            a["exact"] for a in t1["anchors"] if a["fact_id"] == "price_usd"
        )
        flipped = exact[:-1] + ("9" if exact[-1] != "9" else "8")
        t1["text"] = t1["text"].replace(exact, flipped, 1)
        out["text_digit_flip"] = t1
        t2 = copy.deepcopy(bundle)
        t2["decision"]["verdict"] = "RELATIVELY_HEALTHY"
        t2["decision"]["verdict_label"] = "相对健康"
        t2["bundle_digest"] = bundle_digest(t2)
        out["verdict_flip_rehashed"] = t2
        t3 = copy.deepcopy(bundle)
        t3["anchors"][0]["fact_id"], t3["anchors"][1]["fact_id"] = (
            t3["anchors"][1]["fact_id"],
            t3["anchors"][0]["fact_id"],
        )
        t3["bundle_digest"] = bundle_digest(t3)
        out["anchor_swap_rehashed"] = t3
        t4 = copy.deepcopy(bundle)
        t4["snapshot_material"]["payload"]["market_data"][
            "current_price"
        ]["usd"] = 999.0
        t4["bundle_digest"] = bundle_digest(t4)
        out["material_flip_rehashed"] = t4
        return out

    _lines = ["| case | ok | failed checks |", "|---|---|---|"]
    _cases = {"clean": bundle_clean}
    _cases.update(_tampers(bundle_clean))
    for _name, _b in _cases.items():
        _r = verify_bundle(copy.deepcopy(_b))
        _failed = ", ".join(f["check"] for f in _r["failures"]) or "—"
        _lines.append(f"| {_name} | {_r['ok']} | {_failed} |")
        print(f"SELFTEST {_name}: ok={_r['ok']} failed={_failed}")
    mo.md("## Self-test (mirrors `scripts/tamper_repro.py`)\n\n"
          + "\n".join(_lines))
    return


if __name__ == "__main__":
    app.run()
