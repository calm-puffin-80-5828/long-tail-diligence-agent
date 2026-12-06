"""持久快照 + 双时钟新鲜度 + 单写者服务骨架 — Long Tail v4 (2026-12-04 21:30 轮)。

模式来源 (只学方法论, 代码原创, 标准库实现):
  - simonw/sqlite-utils (2,297 stars, Apache-2.0, 2026-11-30 有推送;
    sqlite_utils/db.py): atomic() 用 savepoint 嵌套事务、异常回滚不
    掩盖原异常; upsert 走 INSERT ... ON CONFLICT DO UPDATE; WAL 用
    PRAGMA journal_mode=wal 且不能在事务内执行。
  - simonw/datasette (datasette/database.py): 全部写入经单一写线程 +
    队列串行化 ("protects the single write connection"), 写线程吞
    任务异常并回传调用方、自身永不死; 关停用哨兵排空队列后关连接;
    读走独立连接, WAL 下读写并发。
  - fastapi/fastapi (~105k stars, MIT; fastapi/applications.py):
    lifespan 上下文管理器取代 startup/shutdown 两段式, 共享资源
    (连接池/客户端) 在 lifespan 内创建、挂 app.state、退出时释放。

本模块闭合今早 11:00 轮自评的两个缺口:
  1. 快照存内存单进程 -> SQLite WAL 落盘。内容寻址 upsert: 同内容
     重取只刷新观测时间、first_fetched 永不改写; latest 指针与快照
     行在同一事务内更新, 读者永远看不到半成品。
  2. 上游 payload 自带 last_updated 未核对 -> 双时钟门禁。发布须同时
     过: 本地观测年龄 (单调时钟, 防墙钟跳变) 与上游数据年龄
     (墙钟 now - upstream last_updated)。上游滞后超限、上游时间
     超前 (时钟偏移/脏数据)、价格类缺上游时间, 一律点名拒绝。

重启语义 (单调时钟跨进程无意义): 每行存 boot_id; 同 boot 用单调
差, 跨 boot 用墙钟差; 墙钟倒退超容差视为过期 (fail-closed), 小
倒退钳到 0。重放 (replay) 不查新鲜度, 与 v3 一致。

服务骨架: 标准库 ThreadingHTTPServer + lifespan 式上下文管理器
(开店 -> 起写线程 -> 服务 -> 排空关停)。端点: GET /health,
POST /report, GET /replay, GET /snapshot/<id>, GET /report.html
(锚点 <mark> 高亮 + 溯源表, 全文转义防注入)。

适用: Long Tail 主体服务 (多请求并发、进程重启后仍可审计重放、
上游数据本身可能滞后)。不适用: 多机部署 (SQLite 单文件须换
Postgres 等共享存储); 上游不提供事件时间且业务要求强新鲜的场景
(只能退回本地时钟并显式披露, 本模块对价格类拒绝这种退回)。
"""
from __future__ import annotations

import contextlib
import html
import json
import os
import queue
import sqlite3
import sys
import threading
import time
import uuid
from concurrent.futures import Future
from dataclasses import dataclass
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

_HERE = os.path.dirname(os.path.abspath(__file__))
from snapshot_plane import (  # noqa: E402
    LeakyBucket, SingleFlight, StaleSnapshotError, UnknownDataClassError,
    canonical_json, snapshot_id_for)
from span_anchoring import build_report_v2  # noqa: E402
from grounded_report import DataError, GroundingError  # noqa: E402


class UpstreamStaleError(RuntimeError):
    """上游数据本身滞后超限: 取到了, 但数据是旧的。"""


class ClockSkewError(RuntimeError):
    """上游时间超前于本地墙钟超容差: 时钟偏移或脏数据, 拒绝。"""


class MissingUpstreamTimeError(RuntimeError):
    """该数据类要求上游事件时间而 payload 没有: 拒绝猜新鲜度。"""


# 数据类策略: ttl=本地观测最大年龄; max_upstream_lag=上游数据最大年龄
# (now_wall - upstream_time); require_upstream_time=缺上游时间是否拒绝。
DEFAULT_POLICIES = {
    "price": {"ttl": 120.0, "max_upstream_lag": 600.0,
              "require_upstream_time": True},
    "metadata": {"ttl": 3600.0, "max_upstream_lag": 86400.0,
                 "require_upstream_time": False},
}
SKEW_TOLERANCE_S = 120.0  # 上游时间允许超前本地墙钟的秒数 (NTP 抖动)


# ---------------------------------------------------------------- 上游时间

_UPSTREAM_PATHS = (("market_data", "last_updated"), ("last_updated",),
                   ("updated_at",), ("timestamp",))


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


def _parse_time(value) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        v = float(value)
        return v / 1000.0 if v > 1e12 else v  # 毫秒 epoch 归一到秒
    if isinstance(value, str):
        text = value.strip()
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    return None


# ---------------------------------------------------------------- 持久快照

@dataclass(frozen=True)
class DurableSnapshot:
    snapshot_id: str
    key: str
    data_class: str
    fetched_mono: float
    first_fetched_mono: float
    fetched_wall: float
    first_fetched_wall: float
    upstream_time: float | None
    boot_id: str
    payload_json: str

    @property
    def payload(self) -> dict:
        return json.loads(self.payload_json)


_SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (
    snapshot_id TEXT PRIMARY KEY,
    key TEXT NOT NULL,
    data_class TEXT NOT NULL,
    fetched_mono REAL NOT NULL,
    first_fetched_mono REAL NOT NULL,
    fetched_wall REAL NOT NULL,
    first_fetched_wall REAL NOT NULL,
    upstream_time REAL,
    boot_id TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS latest (
    key TEXT NOT NULL,
    data_class TEXT NOT NULL,
    snapshot_id TEXT NOT NULL,
    PRIMARY KEY (key, data_class)
);
"""

_UPSERT = """
INSERT INTO snapshots (snapshot_id, key, data_class, fetched_mono,
    first_fetched_mono, fetched_wall, first_fetched_wall, upstream_time,
    boot_id, payload_json)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(snapshot_id) DO UPDATE SET
    fetched_mono = excluded.fetched_mono,
    fetched_wall = excluded.fetched_wall,
    upstream_time = excluded.upstream_time,
    boot_id = excluded.boot_id
"""
# 注意: first_fetched_* 不在 UPDATE 列表里 — 首次观测时间永不改写。


class DurableSnapshotStore:
    """SQLite WAL 快照仓: 单写者线程串行写, 独立连接读。

    写路径学 Datasette: 任务进队列、单线程持唯一写连接执行、结果经
    Future 回传; 写任务抛错只回传该任务, 写线程继续服务。关停学
    sqlite-utils/Datasette: 哨兵入队, 排空在队写入后关连接。
    """

    def __init__(self, path: str):
        self.path = path
        self.boot_id = uuid.uuid4().hex
        self._queue: queue.Queue = queue.Queue()
        self._closed = False
        self._writer = threading.Thread(target=self._write_loop,
                                        name="snapshot-writer", daemon=True)
        self._writer.start()
        # 建表走写线程, 保证 schema 与后续写同序
        self._submit(lambda conn: conn.executescript(_SCHEMA)).result()

    # -- 连接 ---------------------------------------------------------
    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10.0,
                               check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=10000")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    # -- 写线程 ---------------------------------------------------------
    def _write_loop(self) -> None:
        conn = self._connect()
        try:
            while True:
                item = self._queue.get()
                if item is None:  # 关停哨兵: 在队任务已排空 (FIFO)
                    return
                fn, fut = item
                try:
                    with conn:  # 事务: 全成或全滚, 原异常不被掩盖
                        result = fn(conn)
                    fut.set_result(result)
                except BaseException as exc:  # 写线程永不死 (Datasette)
                    fut.set_exception(exc)
        finally:
            conn.close()

    def _submit(self, fn) -> Future:
        if self._closed:
            raise RuntimeError("store is closed")
        fut: Future = Future()
        self._queue.put((fn, fut))
        return fut

    def put(self, snap: DurableSnapshot) -> DurableSnapshot:
        """upsert 快照行 + latest 指针, 同一事务原子完成。"""
        def _do(conn):
            conn.execute(_UPSERT, (
                snap.snapshot_id, snap.key, snap.data_class,
                snap.fetched_mono, snap.first_fetched_mono, snap.fetched_wall,
                snap.first_fetched_wall, snap.upstream_time, snap.boot_id,
                snap.payload_json))
            conn.execute(
                "INSERT INTO latest (key, data_class, snapshot_id) "
                "VALUES (?, ?, ?) ON CONFLICT(key, data_class) "
                "DO UPDATE SET snapshot_id = excluded.snapshot_id",
                (snap.key, snap.data_class, snap.snapshot_id))
            row = conn.execute(
                "SELECT * FROM snapshots WHERE snapshot_id = ?",
                (snap.snapshot_id,)).fetchone()
            return _row_to_snap(row)
        return self._submit(_do).result()

    # -- 读 (独立连接, WAL 并发读) ---------------------------------------
    def get(self, snapshot_id: str) -> DurableSnapshot:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM snapshots WHERE snapshot_id = ?",
                (snapshot_id,)).fetchone()
        finally:
            conn.close()
        if row is None:
            raise KeyError(f"unknown snapshot {snapshot_id!r}")
        return _row_to_snap(row)

    def latest(self, key: str, data_class: str) -> DurableSnapshot | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT s.* FROM latest l JOIN snapshots s "
                "ON s.snapshot_id = l.snapshot_id "
                "WHERE l.key = ? AND l.data_class = ?",
                (key, data_class)).fetchone()
        finally:
            conn.close()
        return _row_to_snap(row) if row else None

    def __len__(self) -> int:
        conn = self._connect()
        try:
            return conn.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0]
        finally:
            conn.close()

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._queue.put(None)
            self._writer.join(timeout=10)


def _row_to_snap(row: sqlite3.Row) -> DurableSnapshot:
    return DurableSnapshot(
        snapshot_id=row["snapshot_id"], key=row["key"],
        data_class=row["data_class"], fetched_mono=row["fetched_mono"],
        first_fetched_mono=row["first_fetched_mono"],
        fetched_wall=row["fetched_wall"],
        first_fetched_wall=row["first_fetched_wall"],
        upstream_time=row["upstream_time"], boot_id=row["boot_id"],
        payload_json=row["payload_json"])


# ---------------------------------------------------------------- 双时钟门禁

class DurablePlane:
    """取数面 v4: 单飞 -> 限流 -> 上游 -> 持久快照 -> 双时钟发布门禁。"""

    def __init__(self, fetcher, store: DurableSnapshotStore,
                 policies: dict | None = None,
                 capacity: float = 5.0, refill_rate: float = 1.0,
                 clock=time.monotonic, sleeper=time.sleep,
                 wall_clock=time.time):
        self._fetcher = fetcher
        self.store = store
        self._policies = dict(DEFAULT_POLICIES if policies is None else policies)
        self._clock = clock
        self._wall_clock = wall_clock
        self.bucket = LeakyBucket(capacity, refill_rate, clock, sleeper)
        self.flight = SingleFlight()

    def _policy(self, data_class: str) -> dict:
        policy = self._policies.get(data_class)
        if policy is None:
            raise UnknownDataClassError(
                f"data class {data_class!r} has no registered policy; "
                f"refusing to guess freshness")
        return policy

    def local_age(self, snap: DurableSnapshot) -> float:
        """本地观测年龄: 同 boot 用单调差, 跨 boot 用墙钟差。

        跨 boot 且墙钟倒退超容差 -> 返回 +inf (过期, fail-closed);
        小倒退钳到 0 (NTP 微调不误杀)。
        """
        if snap.boot_id == self.store.boot_id:
            return max(0.0, self._clock() - snap.fetched_mono)
        wall_age = self._wall_clock() - snap.fetched_wall
        if wall_age < -SKEW_TOLERANCE_S:
            return float("inf")
        return max(0.0, wall_age)

    def upstream_age(self, snap: DurableSnapshot) -> float | None:
        """上游数据年龄 = now_wall - upstream_time; 无上游时间返回 None。"""
        if snap.upstream_time is None:
            return None
        return self._wall_clock() - snap.upstream_time

    def fetch(self, key: str, data_class: str, cost: float = 1.0,
              force: bool = False) -> DurableSnapshot:
        policy = self._policy(data_class)
        if not force:
            cached = self.store.latest(key, data_class)
            if cached is not None and self.local_age(cached) <= policy["ttl"]:
                return cached

        def _once() -> DurableSnapshot:
            if not force:
                cached = self.store.latest(key, data_class)
                if cached is not None and \
                        self.local_age(cached) <= policy["ttl"]:
                    return cached
            self.bucket.acquire(cost)
            payload = self._fetcher(key)
            if not isinstance(payload, dict):
                raise TypeError(f"fetcher for {key!r} returned "
                                f"{type(payload).__name__}, expected dict")
            now_mono, now_wall = self._clock(), self._wall_clock()
            snap = DurableSnapshot(
                snapshot_id=snapshot_id_for(key, data_class, payload),
                key=key, data_class=data_class,
                fetched_mono=now_mono, first_fetched_mono=now_mono,
                fetched_wall=now_wall, first_fetched_wall=now_wall,
                upstream_time=extract_upstream_time(payload),
                boot_id=self.store.boot_id,
                payload_json=canonical_json(payload))
            return self.store.put(snap)

        return self.flight.do(f"{key}|{data_class}|force={force}", _once)

    def require_fresh(self, snap: DurableSnapshot) -> DurableSnapshot:
        """双时钟发布门禁: 本地年龄与上游年龄须同时过线。"""
        policy = self._policy(snap.data_class)
        age = self.local_age(snap)
        if age > policy["ttl"]:
            raise StaleSnapshotError(
                f"snapshot {snap.snapshot_id[:12]} ({snap.key}) local age "
                f"{age:.1f}s exceeds {snap.data_class} TTL "
                f"{policy['ttl']:.0f}s; re-fetch required")
        up_age = self.upstream_age(snap)
        if up_age is None:
            if policy["require_upstream_time"]:
                raise MissingUpstreamTimeError(
                    f"snapshot {snap.snapshot_id[:12]} ({snap.key}) has no "
                    f"upstream event time; {snap.data_class} class requires "
                    f"one, refusing to guess freshness")
            return snap  # 元数据类: 放行但报告须披露 (见 report 包字段)
        if up_age < -SKEW_TOLERANCE_S:
            raise ClockSkewError(
                f"snapshot {snap.snapshot_id[:12]} ({snap.key}) upstream "
                f"time is {-up_age:.1f}s ahead of local wall clock "
                f"(tolerance {SKEW_TOLERANCE_S:.0f}s); clock skew or "
                f"corrupt payload, refusing")
        if up_age > policy["max_upstream_lag"]:
            raise UpstreamStaleError(
                f"snapshot {snap.snapshot_id[:12]} ({snap.key}) upstream "
                f"data is {up_age:.1f}s old, exceeds {snap.data_class} "
                f"max upstream lag {policy['max_upstream_lag']:.0f}s; "
                f"upstream itself is lagging")
        return snap

    def get(self, snapshot_id: str) -> DurableSnapshot:
        return self.store.get(snapshot_id)


# ---------------------------------------------------------------- 报告 v4

def build_report_v4(plane: DurablePlane, key: str, template: str,
                    data_class: str = "price", cost: float = 1.0,
                    allowlist: dict | None = None) -> dict:
    """取数 -> 双时钟门禁 -> v2 锚定报告 -> 可交付报告包。

    门禁因上游滞后失败且快照来自缓存时, 强制重取一次再过门禁
    (上游可能刚更新); 重取后仍失败则如实上抛, 不循环重试。
    """
    snap = plane.fetch(key, data_class, cost)
    try:
        plane.require_fresh(snap)
    except (UpstreamStaleError, MissingUpstreamTimeError):
        snap = plane.fetch(key, data_class, cost, force=True)
        plane.require_fresh(snap)
    return _report_from_snapshot(plane, snap, template, allowlist)


def replay_report_v4(plane: DurablePlane, snapshot_id: str, template: str,
                     allowlist: dict | None = None) -> dict:
    """凭 snapshot_id 离线重放: 不打上游、不查新鲜度 (审计语义同 v3)。"""
    return _report_from_snapshot(plane, plane.get(snapshot_id),
                                 template, allowlist)


def _report_from_snapshot(plane: DurablePlane, snap: DurableSnapshot,
                          template: str, allowlist: dict | None) -> dict:
    built = build_report_v2(snap.payload, template, allowlist)
    up_age = plane.upstream_age(snap)
    return {
        "snapshot_id": snap.snapshot_id,
        "key": snap.key,
        "data_class": snap.data_class,
        "fetched_wall": snap.fetched_wall,
        "first_fetched_wall": snap.first_fetched_wall,
        "upstream_time": snap.upstream_time,
        "upstream_age_s": None if up_age is None else round(up_age, 1),
        "upstream_time_missing": snap.upstream_time is None,
        "text": built["text"],
        "anchors": [
            {"fact_id": a.fact_id, "exact": a.exact, "start": a.start,
             "end": a.end, "prefix": a.prefix, "suffix": a.suffix,
             "spec": a.spec}
            for a in built["anchors"]
        ],
        "provenance": built["provenance"],
    }


# ---------------------------------------------------------------- HTML 高亮

def render_report_html(report: dict) -> str:
    """报告页: 锚点数字 <mark> 高亮 + 溯源表。全文转义, 锚点切片先校验。

    偏移是纯文本偏移: 按锚点顺序逐段转义拼接 (不用原偏移切已转义串),
    转义改变长度也不错位。锚点 exact 与 text 切片不一致直接拒绝渲染
    (锚点与文本已脱节, 高亮会撒谎)。
    """
    text = report["text"]
    anchors = sorted(report["anchors"], key=lambda a: a["start"])
    parts: list[str] = []
    cursor = 0
    for a in anchors:
        if text[a["start"]:a["end"]] != a["exact"]:
            raise GroundingError(
                f"anchor {a['fact_id']!r} slice mismatch: text has "
                f"{text[a['start']:a['end']]!r}, anchor says {a['exact']!r}")
        if a["start"] < cursor:
            raise GroundingError(f"anchor {a['fact_id']!r} overlaps previous")
        parts.append(html.escape(text[cursor:a["start"]]))
        parts.append(
            f'<mark data-fact="{html.escape(a["fact_id"], quote=True)}">'
            f'{html.escape(a["exact"])}</mark>')
        cursor = a["end"]
    parts.append(html.escape(text[cursor:]))
    rows = "".join(
        f"<tr><td>{html.escape(str(p.get('fact_id', '')))}</td>"
        f"<td>{html.escape(str(p.get('value', '')))}</td>"
        f"<td>{html.escape(str(p.get('origin', '')))}</td></tr>"
        for p in report["provenance"])
    missing = ("<p>注意: 上游未提供事件时间, 新鲜度仅按本地观测时钟判定。</p>"
               if report.get("upstream_time_missing") else "")
    return (
        "<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
        f"<title>Long Tail 报告 {html.escape(report['snapshot_id'][:12])}</title>"
        "</head><body>"
        f"<p>快照 {html.escape(report['snapshot_id'][:12])} · "
        f"数据截至上游时间戳 {html.escape(str(report.get('upstream_time')))}</p>"
        f"{missing}<p>{''.join(parts)}</p>"
        f"<table><tr><th>事实</th><th>值</th><th>来源</th></tr>{rows}</table>"
        "</body></html>")


# ---------------------------------------------------------------- HTTP 服务

_STATUS = {
    StaleSnapshotError: 409, UpstreamStaleError: 409, ClockSkewError: 409,
    MissingUpstreamTimeError: 409, UnknownDataClassError: 422,
    DataError: 422, GroundingError: 422, KeyError: 404, TypeError: 422,
}


def _make_handler(plane: DurablePlane):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # 测试与演示保持安静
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

        def do_GET(self):
            try:
                parsed = urlparse(self.path)
                qs = parse_qs(parsed.query)
                if parsed.path == "/health":
                    self._send_json(200, {"ok": True,
                                          "snapshots": len(plane.store)})
                elif parsed.path.startswith("/snapshot/"):
                    snap = plane.get(parsed.path[len("/snapshot/"):])
                    self._send_json(200, {
                        "snapshot_id": snap.snapshot_id, "key": snap.key,
                        "data_class": snap.data_class,
                        "fetched_wall": snap.fetched_wall,
                        "upstream_time": snap.upstream_time,
                        "payload": snap.payload})
                elif parsed.path in ("/replay", "/report.html"):
                    report = replay_report_v4(
                        plane, qs["snapshot_id"][0], qs["template"][0])
                    if parsed.path == "/replay":
                        self._send_json(200, report)
                    else:
                        self._send(200, render_report_html(report).encode(),
                                   "text/html; charset=utf-8")
                else:
                    self._send_json(404, {"error": "NotFound",
                                          "detail": parsed.path})
            except BaseException as exc:
                self._fail(exc)

        def do_POST(self):
            try:
                if urlparse(self.path).path != "/report":
                    self._send_json(404, {"error": "NotFound",
                                          "detail": self.path})
                    return
                length = int(self.headers.get("Content-Length", 0))
                try:
                    body = json.loads(self.rfile.read(length) or b"{}")
                except json.JSONDecodeError as exc:
                    self._send_json(400, {"error": "BadJSON",
                                          "detail": str(exc)})
                    return
                report = build_report_v4(
                    plane, body["key"], body["template"],
                    body.get("data_class", "price"))
                self._send_json(200, report)
            except BaseException as exc:
                self._fail(exc)

    return Handler


@contextlib.contextmanager
def serve(plane: DurablePlane, host: str = "127.0.0.1", port: int = 0):
    """lifespan 式服务上下文 (FastAPI 模式): 进门起服务, 出门先停服务
    再排空写队列关仓 — 顺序不可反, 否则在途请求写进已关的仓。"""
    server = ThreadingHTTPServer((host, port), _make_handler(plane))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        plane.store.close()
