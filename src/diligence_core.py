"""Long Tail diligence core (English submission build, rubric 1.2.0).

Reconstructed 2026-12-08: English strings recovered from the shipped
interactive verifier extraction, cassette and report; v6.2 adversarial
fixes applied (negation false-friends, severe-downgrade removal,
zero-supply anomaly, refs subset rule, overflow guard).
"""
from __future__ import annotations

import math
import re
import time
import uuid
from dataclasses import dataclass, field

from durable_plane import DurablePlane, MissingUpstreamTimeError, UpstreamStaleError
from grounded_report import DataError, FactStore, GroundingError
from span_anchoring import render_with_anchors, verify_anchored


RUBRIC_VERSION = 'longtail-rubric-1.2.0'


VERDICT_LABELS = {'INSUFFICIENT_DATA': 'Insufficient data', 'HIGH_RISK': 'High risk', 'CAUTION': 'Caution', 'WATCH': 'Watch', 'RELATIVELY_HEALTHY': 'Relatively healthy'}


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
    if verdict == 'HIGH_RISK' and coverage < 0.75 and not severe:
        verdict = 'CAUTION'
        rule += ' -> coverage<0.75 downgrades HIGH_RISK to CAUTION'
    extreme = coverage < 0.75 and composite is not None and (composite >= 65.0 or bool(severe))
    decision_id = uuid.uuid5(uuid.NAMESPACE_URL, f'longtail|{snapshot_id}|{key}|{RUBRIC_VERSION}|{verdict}|{rule}|{composite}').hex
    return Decision(decision_id, RUBRIC_VERSION, snapshot_id, key, dims, list(missing_facts), coverage, composite, verdict, rule, clock(), extreme)


def _num(value, fact_id: str) -> float | None:
    """数值字段归一: None/缺失 -> None (undefined 证据); 非数值/负数 -> DataError。"""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DataError(f'field for {fact_id!r} is not numeric: {value!r}')
    try:
        v = float(value)
    except OverflowError:
        raise DataError(f"field for {fact_id!r} overflows float: {value!r}")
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


_NEGATION_WORDS = ('not ', 'no ', 'never ', "n't ", 'without ')


_NEGATION_FALSE_FRIENDS = ('not only', 'no doubt', 'notably', 'nonetheless', 'notwithstanding', 'no wonder')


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
        hits = sum(wide.count(w) for w in _NEGATION_WORDS)
        hits += sum(1 for c in wide[-4:] if c in _NEGATIONS)
        if hits == 1:
            continue
        return True
    return False


def _prose_only(template: str) -> str:
    """去掉占位符后的散文 (矛盾检查只看 LLM 自由措辞)。"""
    return _PLACEHOLDER_RE.sub('', template)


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


def _feedback(violations: list, store: FactStore, decision: Decision) -> str:
    """(see git history for original notes)"""
    named = '; '.join((f'[{v['kind']}] {v['reason']}' for v in violations))
    ids = ', '.join((f.fact_id for f in store.all()))
    bands = '; '.join((f'{d.name}={d.band}' if d.state == 'scored' else f'{d.name}=insufficient data (do not assert a band)' for d in decision.dimensions))
    return f'Previous draft violations: {named}. Numbers may only use placeholders: {ids}. Dimension bands (wording must agree): {bands}. The verdict is fixed by code as {VERDICT_LABELS[decision.verdict]!r}, the narrative must not assert the opposite.'


def refine_narrative(llm_fn, store: FactStore, decision: Decision, max_attempts: int=3, fail_count: int=2) -> dict:
    """(see git history for original notes)"""
    context = {'verdict_label': VERDICT_LABELS[decision.verdict], 'dimensions': [{'name': d.name, 'state': d.state, 'band': d.band, 'evidence': d.evidence} for d in decision.dimensions], 'fact_ids': [f.fact_id for f in store.all()], 'missing_facts': decision.missing_facts}
    feedback, attempts, best = ('', [], None)
    llm_errors = 0
    for n in range(1, max_attempts + 1):
        try:
            template = llm_fn(feedback, context)
        except Exception as exc:
            llm_errors += 1
            attempts.append({'attempt': n, 'error': f'{type(exc).__name__}: {exc}'})
            if llm_errors >= fail_count:
                return {'abstained': True, 'reason': 'llm_unavailable', 'failed_attempts': attempts}
            feedback = 'Previous generation failed; regenerate the full narrative template.'
            continue
        try:
            reward, violations = narrative_reward(template, store, decision)
        except Exception as exc:
            attempts.append({'attempt': n, 'error': f'reward {type(exc).__name__}: {exc}'})
            feedback = 'Previous validation errored; regenerate the full narrative template.'
            continue
        attempts.append({'attempt': n, 'reward': round(reward, 3), 'violations': violations})
        if best is None or reward > best[0]:
            best = (reward, template)
        if reward >= 1.0:
            return {'abstained': False, 'template': template, 'reward': reward, 'attempts': attempts}
        feedback = _feedback(violations, store, decision)
    best_txt = f'{best[0]:.2f}' if best is not None else 'none'
    return {'abstained': True, 'reason': f'narrative reward <1.0 after {max_attempts} attempts (best {best_txt}); best sub-threshold draft is not published', 'failed_attempts': attempts}


def _header(decision: Decision) -> str:
    """(see git history for original notes)"""
    if decision.verdict == 'INSUFFICIENT_DATA':
        note = ' Scored dimensions are extreme; do not treat as low risk until evidence is complete.' if decision.extreme_scored else ''
        return f'Diligence verdict: {VERDICT_LABELS[decision.verdict]} (evidence coverage {{{{coverage_pct}}}}).{note}'
    return f'Diligence verdict: {VERDICT_LABELS[decision.verdict]} (composite risk score {{{{risk_composite}}}}, evidence coverage {{{{coverage_pct}}}}).'


def build_diligence(payload: dict, key: str, llm_fn, snapshot_id: str | None=None) -> dict:
    """(see git history for original notes)"""
    store = FactStore()
    missing = ingest_extended(payload, store)
    decision = evaluate_rubric(store, missing, key, snapshot_id)
    store.add_raw('coverage_pct', decision.coverage * 100.0, 'pct', f'rubric:{RUBRIC_VERSION}')
    if decision.composite is not None:
        store.add_raw('risk_composite', decision.composite, 'score', f'rubric:{RUBRIC_VERSION}')
    refined = refine_narrative(llm_fn, store, decision)
    record = decision.to_record()
    if refined['abstained']:
        return {'abstained': True, 'reason': refined['reason'], 'decision': record, 'failed_attempts': refined['failed_attempts']}
    template = _header(decision) + refined['template']
    text, anchors = render_with_anchors(template, store)
    violations = verify_anchored(text, anchors, store)
    if violations:
        named = '; '.join((f'{v.get('fact_id') or v.get('token')!r}: {v['reason']}' for v in violations))
        return {'abstained': True, 'reason': f'final anchored verification failed: {named}', 'decision': record, 'failed_attempts': refined['attempts']}
    return {'abstained': False, 'snapshot_id': snapshot_id, 'key': key, 'text': text, 'anchors': [{'fact_id': a.fact_id, 'exact': a.exact, 'start': a.start, 'end': a.end, 'prefix': a.prefix, 'suffix': a.suffix, 'spec': a.spec} for a in anchors], 'provenance': store.provenance_table(), 'decision': record, 'narrative_attempts': refined['attempts']}


def build_diligence_v5(plane: DurablePlane, key: str, llm_fn, data_class: str='price') -> dict:
    """(see git history for original notes)"""
    snap = plane.fetch(key, data_class)
    try:
        plane.require_fresh(snap)
    except (UpstreamStaleError, MissingUpstreamTimeError):
        snap = plane.fetch(key, data_class, force=True)
        plane.require_fresh(snap)
    result = build_diligence(snap.payload, key, llm_fn, snap.snapshot_id)
    result['fetched_wall'] = snap.fetched_wall
    result['upstream_time'] = snap.upstream_time
    return result


def replay_diligence_v5(plane: DurablePlane, snapshot_id: str, llm_fn) -> dict:
    """(see git history for original notes)"""
    snap = plane.get(snapshot_id)
    return build_diligence(snap.payload, snap.key, llm_fn, snap.snapshot_id)
