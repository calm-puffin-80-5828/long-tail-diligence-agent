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

        Every number in this diligence report traces to a raw CoinGecko
        payload field. This page runs the **same verifier** that ships
        in `src/diligence_service.py` (extracted mechanically by
        `demo/build_interactive.py`, agreement-tested against the core)
        entirely in your browser — no server, no API key.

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


    RUBRIC_VERSION = 'longtail-rubric-1.1.0'


    SKEW_TOLERANCE_S = 120.0


    VERDICT_LABELS = {'INSUFFICIENT_DATA': '数据不足, 无法尽调', 'HIGH_RISK': '高风险', 'CAUTION': '谨慎', 'WATCH': '观察', 'RELATIVELY_HEALTHY': '相对健康'}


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
        ratio = _fact(store, 'mcap_to_fdv')
        if ratio is None:
            return DimensionResult('dilution', 3.0, 'undefined', reason='缺 fdv_usd 或 market_cap_usd, 稀释/解锁压力不可判定 (长尾代币常见, 不当低稀释处理)')
        band, pts = _band(ratio, [(0.5, '稀释压力高', 85.0), (0.8, '稀释压力中等', 45.0), (float('inf'), '稀释压力低', 10.0)])
        return DimensionResult('dilution', 3.0, 'scored', band, pts, ['mcap_to_fdv'], f'市值/FDV {ratio:.4f}', severe=pts >= 85.0)


    def _dim_drawdown(store: FactStore) -> DimensionResult:
        ath = _fact(store, 'ath_change_pct')
        if ath is None:
            return DimensionResult('drawdown', 2.0, 'undefined', reason='缺 ath_change_pct, 距高点回撤不可判定')
        band, pts = _band(-ath, [(50.0, '回撤浅', 20.0), (80.0, '回撤中等', 50.0), (95.0, '回撤深', 75.0), (float('inf'), '回撤极深', 90.0)])
        return DimensionResult('drawdown', 2.0, 'scored', band, pts, ['ath_change_pct'], f'距 ATH {ath:.2f}%', severe=pts >= 90.0)


    def _dim_liquidity(store: FactStore) -> DimensionResult:
        ratio = _fact(store, 'volume_to_mcap')
        if ratio is None:
            return DimensionResult('liquidity', 3.0, 'undefined', reason='缺 volume_24h_usd 或 market_cap_usd (或市值为 0), 流动性不可判定')
        band, pts = _band(ratio, [(0.03, '流动性薄弱', 85.0), (0.1, '流动性一般', 45.0), (1.0, '流动性充足', 10.0), (float('inf'), '量市比异常', 85.0)])
        return DimensionResult('liquidity', 3.0, 'scored', band, pts, ['volume_to_mcap'], f'量市比 {ratio:.4f}', severe=pts >= 85.0)


    def _dim_size(store: FactStore) -> DimensionResult:
        mcap = _fact(store, 'market_cap_usd')
        if mcap is None:
            return DimensionResult('size', 2.0, 'undefined', reason='缺 market_cap_usd, 规模不可判定')
        band, pts = _band(mcap, [(10000000.0, '微盘', 80.0), (100000000.0, '小盘', 55.0), (1000000000.0, '中盘', 30.0), (float('inf'), '大盘', 10.0)])
        return DimensionResult('size', 2.0, 'scored', band, pts, ['market_cap_usd'], f'市值 ${mcap:,.0f}', severe=pts >= 80.0)


    def _dim_volatility(store: FactStore) -> DimensionResult:
        cands = []
        c24 = _fact(store, 'change_24h_pct')
        if c24 is not None:
            band, pts = _band(abs(c24), [(5.0, '波动低', 15.0), (15.0, '波动中等', 40.0), (30.0, '波动高', 65.0), (float('inf'), '波动极高', 90.0)])
            cands.append((pts, band, ['change_24h_pct'], f'|24h| {abs(c24):.2f}%'))
        c7 = _fact(store, 'change_7d_pct')
        if c7 is not None:
            band, pts = _band(abs(c7), [(10.0, '波动低', 15.0), (30.0, '波动中等', 40.0), (60.0, '波动高', 65.0), (float('inf'), '波动极高', 90.0)])
            cands.append((pts, band, ['change_7d_pct'], f'|7d| {abs(c7):.2f}%'))
        if not cands:
            return DimensionResult('volatility', 2.0, 'undefined', reason='缺 change_24h_pct 与 change_7d_pct, 波动不可判定')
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
        if verdict == 'HIGH_RISK' and coverage < 0.75:
            verdict = 'CAUTION'
            rule += ' -> coverage<0.75 downgrades HIGH_RISK to CAUTION'
        extreme = verdict == 'INSUFFICIENT_DATA' and composite is not None and (composite >= 65.0)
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
        v = float(value)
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
        fields = [('price_usd', _nested('current_price').get('usd'), 'usd', f'{src}.current_price.usd', True), ('market_cap_usd', _nested('market_cap').get('usd'), 'usd', f'{src}.market_cap.usd', False), ('fdv_usd', _nested('fully_diluted_valuation').get('usd'), 'usd', f'{src}.fully_diluted_valuation.usd', False), ('volume_24h_usd', _nested('total_volume').get('usd'), 'usd', f'{src}.total_volume.usd', False), ('change_24h_pct', md.get('price_change_percentage_24h'), 'pct', f'{src}.price_change_percentage_24h', False), ('change_7d_pct', md.get('price_change_percentage_7d'), 'pct', f'{src}.price_change_percentage_7d', False), ('ath_change_pct', _nested('ath_change_percentage').get('usd'), 'pct', f'{src}.ath_change_percentage.usd', False), ('circulating_supply', md.get('circulating_supply'), 'count', f'{src}.circulating_supply', False), ('total_supply', md.get('total_supply'), 'count', f'{src}.total_supply', False), ('market_cap_rank', md.get('market_cap_rank', payload.get('market_cap_rank')), 'count', f'{src}.market_cap_rank', False)]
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
        if {'circulating_supply', 'total_supply'} <= have and store.get('total_supply').value > 0:
            store.derive('supply_ratio', 'ratio', 'circulating_supply / total_supply', ('circulating_supply', 'total_supply'), lambda c, t: c / t)
        return missing


    DIM_BAND_VOCAB = {'liquidity': ['流动性薄弱', '流动性一般', '流动性充足', '量市比异常'], 'dilution': ['稀释压力高', '稀释压力中等', '稀释压力低'], 'volatility': ['波动低', '波动中等', '波动高', '波动极高'], 'size': ['微盘', '小盘', '中盘', '大盘'], 'drawdown': ['回撤浅', '回撤中等', '回撤深', '回撤极深']}


    VERDICT_FORBIDDEN = {'HIGH_RISK': ['低风险', '相对健康', '放心', '安全'], 'CAUTION': ['低风险', '相对健康', '放心'], 'WATCH': ['低风险', '相对健康', '高风险', '危险'], 'RELATIVELY_HEALTHY': ['高风险', '危险', '远离', '谨慎'], 'INSUFFICIENT_DATA': ['低风险', '高风险', '相对健康', '危险', '安全', '放心']}


    _CN_NUMERAL_RE = re.compile('[一二两三四五六七八九十百千万亿]{2,}|[一二两三四五六七八九十百千万亿](?:倍|成|番)|翻了|腰斩|过亿|上亿')


    _PLACEHOLDER_RE = re.compile('\\{\\{\\s*([a-zA-Z0-9_]+)(?::([^}]+))?\\}\\}')


    _NEGATIONS = '不未无非没'


    def _asserted(prose: str, word: str) -> bool:
        """word 是否以断言形式出现: 前 4 字内带否定字 (并不薄弱) 不算断言。"""
        for m in re.finditer(re.escape(word), prose):
            prefix = prose[max(0, m.start() - 4):m.start()]
            if any((c in prefix for c in _NEGATIONS)):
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
            violations.append({'kind': 'grounding', 'token': m.group(0), 'pos': m.start(), 'reason': f'畸形占位符 {m.group(0)!r}, 应为 {{{{{m.group(1)}}}}}'})
        if '{{{' in template or '}}}' in template:
            violations.append({'kind': 'grounding', 'token': '{{{', 'pos': template.find('{{{'), 'reason': '三花括号占位符不会被渲染'})
        for m in _PLACEHOLDER_RE.finditer(template):
            if m.group(2):
                violations.append({'kind': 'grounding', 'token': m.group(0), 'pos': m.start(), 'reason': f'占位符 {m.group(0)!r} 带格式 spec, 不允许 (格式由代码统一渲染)'})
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
            violations.append({'kind': 'evidence_refs', 'pos': 0, 'reason': f'叙述只引用 {len(refs)} 个证据占位符, 至少需要 3 个'})
        evidence_union = {e for d in decision.dimensions if d.state == 'scored' for e in d.evidence}
        if refs and evidence_union and (not refs & evidence_union):
            violations.append({'kind': 'evidence_refs', 'pos': 0, 'reason': '引用占位符未包含任何已评分维度的证据 (凑数引用不算)'})
        prose = _prose_only(template)
        for word in VERDICT_FORBIDDEN.get(decision.verdict, []):
            if _asserted(prose, word):
                violations.append({'kind': 'verdict_contradiction', 'pos': prose.find(word), 'reason': f'措辞 {word!r} 与代码结论 {VERDICT_LABELS[decision.verdict]!r} 矛盾'})
        for d in decision.dimensions:
            for word in DIM_BAND_VOCAB[d.name]:
                if d.state == 'scored' and word == d.band:
                    continue
                if _asserted(prose, word):
                    reason = f'措辞 {word!r} 与 {d.name} 实际档位 {d.band!r} 矛盾' if d.state == 'scored' else f'{d.name} 维度数据不足, 措辞 {word!r} 属无据断言'
                    violations.append({'kind': 'band_contradiction', 'pos': prose.find(word), 'reason': reason})
        cn = _CN_NUMERAL_RE.search(re.sub('万一|二十四小时|三十天|一百天', '', prose))
        if cn:
            violations.append({'kind': 'grounding', 'token': cn.group(0), 'pos': cn.start(), 'reason': f'中文数字/量词 {cn.group(0)!r} 属无据定量断言, 数字只能用占位符'})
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
                if not bundle['text'].startswith(f'尽调结论:{label}'):
                    raise _CheckFailed(f"text does not start with the code-rendered header '尽调结论:{label}'")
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
