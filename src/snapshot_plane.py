"""快照数据面 — Long Tail 数字溯源 v3 的取数层 (2026-12-04 11:00 轮)。

模式来源 (只学方法论, 代码原创):
  - ccxt/ccxt (45,078 stars, MIT, 2026-12-03 有推送;
    python/ccxt/async_support/base/throttler.py 88 行): 成本感知漏桶
    —— tokens 按 refillRate 回填并封顶 capacity, 每个请求带 cost
    (不同端点权重不同), FIFO 队列只放行队首 (保公平、保顺序);
    tokens 可为负 = 欠账模型, 大 cost 请求先欠账、后续请求等回填。
    另有 rollingWindow 算法 (窗口内 cost 总和封顶) 作对照。
  - golang/sync singleflight (939 stars, BSD-3, 2026-11-09 有推送;
    低于 1,000 优先线如实标注; singleflight/singleflight.go 214 行):
    同 key 在飞调用只执行一次, 后来者等同一结果并标记 shared;
    调用结束即从在飞表删除 (合并 != 缓存); panic/错误同样广播给
    全部等待者; Forget 可主动失效在飞条目。

本模块把两者合成 Long Tail 的取数层, 并加第三件 (与 v1/v2 同一
fail-closed 哲学): 不可变内容寻址快照。

  fetch(key, cost, data_class) =
      单飞合并(同 key 并发只打一次上游)
      -> 漏桶限流(按 cost 扣账, 假时钟可测)
      -> 上游取数(注入的 fetcher, 本模块不绑传输)
      -> 落快照: canonical JSON 的 sha256 = snapshot_id, 连同
         endpoint/params/fetched_at/data_class 一并冻结保存;
         报告只从快照渲染, 快照 id 随报告 JSON 交付 -> 任何人事后
         可用同一快照离线重放出逐字相同的报告。

  新鲜度门禁按数据类分级: 价格类 max_age 短 (默认 120s), 元数据类
  长 (默认 3600s)。过期快照喂"当前价"类声明 -> 点名拒绝
  (StaleSnapshotError), 绝不静默拿旧价充现价; 未知数据类同样拒绝
  (不猜 TTL)。重取产生新快照, 旧快照保留供审计/重放。

适用: 上游有共享限额 (CoinGecko 匿名 MCP 层)、多 agent/多报告并
发取同一代币、每个数字须可重放审计的尽调报告。
不适用: 毫秒级行情 (快照+门禁的开销与粒度都不对); 上游本身提供
强一致版本向量时应直接用其版本而非自造哈希; 单进程原型 —— 多进
程时单飞表与漏桶须换共享存储/原子计数 (与 12-02 两轮同一差距)。
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import sys
import threading
import time
from dataclasses import dataclass, field

from span_anchoring import build_report_v2  # noqa: E402


class StaleSnapshotError(RuntimeError):
    """快照超过其数据类的 max_age: 拒绝用旧数据支撑当前声明。"""


class UnknownDataClassError(RuntimeError):
    """数据类未登记 TTL: 拒绝猜测新鲜度。"""


# ---------------------------------------------------------------- 漏桶限流

class LeakyBucket:
    """ccxt 漏桶的同步可测版: tokens 回填封顶, cost 可欠账, FIFO 队首放行。

    与 ccxt 的一处分歧: ccxt 在 tokens>=0 时放行并扣 cost (欠账隐含
    在负 tokens 里); 本实现把"放行后 tokens 可为负"写成显式语义并
    用假时钟驱动, 使欠账量可断言。等待用条件变量而非轮询 sleep。
    """

    def __init__(self, capacity: float = 1.0, refill_rate: float = 1.0,
                 clock=time.monotonic, sleeper=time.sleep):
        if capacity <= 0 or refill_rate <= 0:
            raise ValueError("capacity and refill_rate must be positive")
        self.capacity = float(capacity)
        self.refill_rate = float(refill_rate)  # tokens / 秒
        self._clock = clock
        self._sleeper = sleeper
        self._tokens = float(capacity)
        self._last = clock()
        self._lock = threading.Lock()
        self._queue: list[int] = []      # FIFO 票号队列, 只放行队首
        self._next_ticket = 0
        self._cond = threading.Condition(self._lock)

    _EPS = 1e-9  # tokens 在此量级内视为 0 (见下)

    def _refill_locked(self) -> None:
        now = self._clock()
        elapsed = max(0.0, now - self._last)
        self._last = now
        self._tokens = min(self.capacity,
                           self._tokens + elapsed * self.refill_rate)
        # 浮点吸附: tokens=-9e-13 这类残差若按字面 <0 处理, need=
        # 9e-15 小于大纪元时钟的 ULP (now=1000 时约 1.1e-13), 睡眠
        # 推进不了时钟 -> 活锁 (并发测试实测抓到)。|tokens|<EPS 即 0。
        if abs(self._tokens) < self._EPS:
            self._tokens = 0.0

    @property
    def tokens(self) -> float:
        with self._lock:
            self._refill_locked()
            return self._tokens

    def acquire(self, cost: float = 1.0) -> float:
        """按 FIFO 顺序扣账放行; 返回实际等待秒数 (假时钟下为推进量)。

        放行条件 (ccxt 语义): 轮到队首且 tokens >= 0; 扣 cost 后
        tokens 可为负 (欠账), 后续请求须等回填到 >= 0 才放行。
        """
        if cost <= 0:
            raise ValueError("cost must be positive")
        with self._cond:
            ticket = self._next_ticket
            self._next_ticket += 1
            self._queue.append(ticket)
            waited = 0.0
            while True:
                self._refill_locked()
                if self._queue[0] == ticket and self._tokens >= 0:
                    self._tokens -= cost
                    self._queue.pop(0)
                    self._cond.notify_all()
                    return waited
                if self._queue[0] == ticket:
                    # 队首但欠账中: 睡到回填至 0 为止 (sleeper 推进假时钟)
                    need = -self._tokens / self.refill_rate
                    waited += need
                    self._cond.release()
                    try:
                        self._sleeper(need)
                    finally:
                        self._cond.acquire()
                else:
                    self._cond.wait(timeout=0.05)


# ---------------------------------------------------------------- 单飞合并

class SingleFlight:
    """singleflight 的线程版: 同 key 在飞只执行一次, 等待者共享结果。

    语义对齐 golang/sync: 成功与异常都广播给全部等待者; 执行结束
    立即从在飞表删除 (下一次调用重新执行 —— 合并不是缓存, 缓存是
    快照层的职责); forget(key) 失效在飞条目, 后续调用另起执行。
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._inflight: dict[str, dict] = {}
        self.shared_count = 0  # 被合并的等待者总数 (可观测性)

    def do(self, key: str, fn):
        with self._lock:
            entry = self._inflight.get(key)
            if entry is None:
                entry = {"event": threading.Event(), "value": None,
                         "error": None, "waiters": 0}
                self._inflight[key] = entry
                leader = True
            else:
                entry["waiters"] += 1
                self.shared_count += 1
                leader = False
        if not leader:
            entry["event"].wait()
            if entry["error"] is not None:
                raise entry["error"]
            return entry["value"]
        try:
            entry["value"] = fn()
            return entry["value"]
        except BaseException as exc:  # 广播给等待者, 与 Go 版 panic 广播同义
            entry["error"] = exc
            raise
        finally:
            with self._lock:
                if self._inflight.get(key) is entry:
                    del self._inflight[key]
            entry["event"].set()

    def forget(self, key: str) -> None:
        with self._lock:
            self._inflight.pop(key, None)


# ---------------------------------------------------------------- 不可变快照

def canonical_json(payload) -> str:
    """键排序 + 紧凑分隔的规范 JSON: 同内容必同串 (与键序无关)。"""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False)


def snapshot_id_for(key: str, data_class: str, payload) -> str:
    """内容寻址 id = hash(key + data_class + payload)。

    只 hash payload 会让"同内容、不同数据类"的两份快照撞同一 id 并
    在存储里互相覆盖 (测试实测抓到: price 与 metadata 同 payload 时
    新鲜度判断串类)。把逻辑流身份 (key+类) 纳入哈希: 同流同内容
    仍同 id (去重), 跨流永不相撞。fetched_at 不入哈希: 重取到逐字
    相同的内容应命中同一快照, 只刷新观测时间。
    """
    material = {"key": key, "data_class": data_class, "payload": payload}
    return hashlib.sha256(
        canonical_json(material).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Snapshot:
    snapshot_id: str
    key: str            # 逻辑取数键, 如 "coingecko:/coins/solana"
    data_class: str     # "price" / "metadata" / ...
    fetched_at: float   # 最近一次观测的单调时钟读数 (只供新鲜度计算)
    payload_json: str   # canonical JSON 原文, 冻结保存
    first_fetched_at: float = 0.0  # 该内容首次观测时间 (重取不改)
    fetched_wall: float = 0.0      # 墙钟 epoch 秒 (只供报告展示"数据截至")

    @property
    def payload(self) -> dict:
        # 每次返回新解析对象: 调用方改 payload 永远碰不到存档
        return json.loads(self.payload_json)


DEFAULT_TTLS = {"price": 120.0, "metadata": 3600.0}


class SnapshotPlane:
    """取数面: 单飞 -> 限流 -> fetcher -> 不可变快照 -> 新鲜度门禁。"""

    def __init__(self, fetcher, ttls: dict | None = None,
                 capacity: float = 5.0, refill_rate: float = 1.0,
                 clock=time.monotonic, sleeper=time.sleep,
                 wall_clock=time.time):
        self._fetcher = fetcher
        self._ttls = dict(DEFAULT_TTLS if ttls is None else ttls)
        self._clock = clock
        self._wall_clock = wall_clock
        self.bucket = LeakyBucket(capacity, refill_rate, clock, sleeper)
        self.flight = SingleFlight()
        self._store: dict[str, Snapshot] = {}
        self._by_key: dict[str, str] = {}   # key -> 最新 snapshot_id
        self._lock = threading.Lock()

    # -- 取数 ---------------------------------------------------------
    def fetch(self, key: str, data_class: str, cost: float = 1.0,
              force: bool = False) -> Snapshot:
        """取一份快照。

        未 force 时: key 已有未过期快照直接返回 (快照即缓存, TTL 按
        数据类); 否则经单飞+限流打上游并落新快照。force=True 跳过
        缓存重取 (仍经单飞合并并发的 force 调用)。
        """
        if data_class not in self._ttls:
            raise UnknownDataClassError(
                f"data class {data_class!r} has no registered TTL; "
                f"refusing to guess freshness")
        if not force:
            cached = self._fresh_cached(key, data_class)
            if cached is not None:
                return cached

        def _once() -> Snapshot:
            if not force:  # 双重检查: 等待期间可能已有人落了新鲜快照
                cached = self._fresh_cached(key, data_class)
                if cached is not None:
                    return cached
            self.bucket.acquire(cost)
            payload = self._fetcher(key)
            if not isinstance(payload, dict):
                raise TypeError(f"fetcher for {key!r} returned "
                                f"{type(payload).__name__}, expected dict")
            now = self._clock()
            sid = snapshot_id_for(key, data_class, payload)
            with self._lock:
                prior = self._store.get(sid)
                snap = Snapshot(
                    sid, key, data_class, now, canonical_json(payload),
                    first_fetched_at=prior.first_fetched_at if prior else now,
                    fetched_wall=self._wall_clock())
                self._store[sid] = snap
                self._by_key[(key, data_class)] = sid
            return snap

        return self.flight.do(f"{key}|{data_class}|force={force}", _once)

    def _fresh_cached(self, key: str, data_class: str) -> Snapshot | None:
        with self._lock:
            sid = self._by_key.get((key, data_class))
            snap = self._store.get(sid) if sid else None
        if snap is None:
            return None
        return snap if self._age(snap) <= self._ttls[data_class] else None

    # -- 新鲜度门禁 -----------------------------------------------------
    def _age(self, snap: Snapshot) -> float:
        return self._clock() - snap.fetched_at

    def require_fresh(self, snap: Snapshot) -> Snapshot:
        """发布门禁: 过期快照点名拒绝, 不静默充现价。"""
        ttl = self._ttls.get(snap.data_class)
        if ttl is None:
            raise UnknownDataClassError(
                f"snapshot {snap.snapshot_id[:12]} has unregistered "
                f"data class {snap.data_class!r}")
        age = self._age(snap)
        if age > ttl:
            raise StaleSnapshotError(
                f"snapshot {snap.snapshot_id[:12]} ({snap.key}) is "
                f"{age:.1f}s old, exceeds {snap.data_class} TTL {ttl:.0f}s; "
                f"re-fetch required")
        return snap

    def get(self, snapshot_id: str) -> Snapshot:
        with self._lock:
            snap = self._store.get(snapshot_id)
        if snap is None:
            raise KeyError(f"unknown snapshot {snapshot_id!r}")
        return snap

    def __len__(self) -> int:
        with self._lock:
            return len(self._store)


# ---------------------------------------------------------------- 报告 v3

def build_report_v3(plane: SnapshotPlane, key: str, template: str,
                    data_class: str = "price", cost: float = 1.0,
                    allowlist: dict | None = None) -> dict:
    """取数 -> 新鲜度门禁 -> v2 锚定报告 -> 可 JSON 交付的报告包。

    报告包带 snapshot_id/fetched_at 与序列化锚点: 前端可按锚点高亮
    溯源, 审计可凭 snapshot_id 离线重放 (replay_report) 得到逐字
    相同的 text, 全程不再打上游。
    """
    snap = plane.require_fresh(plane.fetch(key, data_class, cost))
    return _report_from_snapshot(snap, template, allowlist)


def replay_report(plane: SnapshotPlane, snapshot_id: str, template: str,
                  allowlist: dict | None = None) -> dict:
    """凭 snapshot_id 离线重放: 不打上游、不查新鲜度 (审计重放旧报告
    本就该复现当时的数, 新鲜度门禁只管新发布)。"""
    return _report_from_snapshot(plane.get(snapshot_id), template, allowlist)


def _report_from_snapshot(snap: Snapshot, template: str,
                          allowlist: dict | None) -> dict:
    built = build_report_v2(snap.payload, template, allowlist)
    return {
        "snapshot_id": snap.snapshot_id,
        "key": snap.key,
        "data_class": snap.data_class,
        "fetched_at": snap.fetched_at,
        "fetched_wall": snap.fetched_wall,
        "text": built["text"],
        "anchors": [
            {"fact_id": a.fact_id, "exact": a.exact, "start": a.start,
             "end": a.end, "prefix": a.prefix, "suffix": a.suffix,
             "spec": a.spec}
            for a in built["anchors"]
        ],
        "provenance": built["provenance"],
    }
