"""叙述磁带: 真实 LLM 叙述录制一次, 确定性回放 (2026-12-06 21:30 轮)。

学 kevin1024/vcrpy (3,027★, MIT; vcr/record_mode.py 四种录制
模式、vcr/cassette.py play_response 未命中抛
UnhandledHTTPRequestError、vcr/matchers.py requests_match) 与
promptfoo/promptfoo (28,057★, MIT;
src/providers/agentic-utils.ts generateCacheKey: provider 前缀
+ 全输入 SHA-256, 错误/空响应不缓存, 缓存命中可标记) 的方法,
只取机制不抄代码。

问题: 叙述由真实 LLM 生成 (不可复现), 但录屏日与评委冷启动
不能依赖实时免费链 (429/超时即弃权, 演示翻车); 旧方案用脚本
替身叙述, 演示的不是真实 agent 行为。

模式 (vcrpy RecordMode 同构):
  none         只回放; 未命中抛 CassetteMiss 点名键前缀, 绝不
               静默落实时调用 (录屏/CI/冷启动用此模式)。
  once         磁带文件不存在时录制; 已存在则同 none。
  new_episodes 命中回放, 未命中录制并追加 (补录新轨迹用)。
  all          永远实时调用并覆盖条目 (重录用)。

键绑定 (promptfoo 式, 且比 vcrpy 默认 matchers 更严 —— vcrpy
默认不匹配 body/headers, 是经典假命中来源): key = SHA-256
(规范 JSON{feedback, context, model_label, prompt_version}),
任一输入变化即不同键; context 键序无关 (规范 JSON)。

两处故意偏离来源:
  - 回放允许重复命中同一条目 (vcrpy play_counts 默认每条只
    播一次): 叙述调用在回放语义下是 prompt 的纯函数, 无
    HTTP 副作用排序问题; refine 轨迹靠 feedback 区分步次。
  - 无 TTL (promptfoo 14 天): 磁带是出厂工件不是缓存, 过期
    靠键绑定处理 (prompt/context 变化即未命中 fail-closed),
    任意晚的日期都必须能离线回放。

录制边界即过滤边界 (vcrpy before_record 过滤的对应物):
llm_fn 接口只见 feedback/context, 凭证永不进入磁带; 录制
只存成功字符串响应 —— 内层异常原样上抛不录制, 空/空白
响应抛 ValueError 不录制 (毒化回放的空条目不入带); 内容
未过 reward 的草稿照常录制, 它是 refine 轨迹的一部分
(promptfoo 同理: 缓存成功响应, 不按评测分数过滤)。

完整性: 每条响应带 SHA-256, 加载时逐条重算响应哈希与键
绑定, 任一不符抛 CassetteCorrupt fail-closed; 磁带版本与
model_label/prompt_version 钉死, 不符即拒绝。

适用: 叙述输入 (feedback/context) 可规范序列化、演示须
离线确定性复现; 不适用: 叙述须反映实时上游状态 (应重录
新磁带而非回放旧带)、多进程并发录制同一文件 (无锁,
录制为单进程离线动作)。
"""
from __future__ import annotations

import hashlib
import json
import os

from snapshot_plane import canonical_json

CASSETTE_VERSION = "narrative-cassette-1"
_MODES = ("none", "once", "new_episodes", "all")


class CassetteMiss(Exception):
    """回放未命中: 磁带里没有这个 (feedback, context) 的录制。"""


class CassetteCorrupt(Exception):
    """磁带损坏/不符: 版本、模型钉扎、响应哈希或键绑定校验失败。"""


def cassette_key(feedback: str, context: dict, model_label: str,
                 prompt_version: str) -> str:
    """全输入绑定键: 任一输入变化即不同键, context 键序无关。"""
    material = {"feedback": feedback, "context": context,
                "model_label": model_label,
                "prompt_version": prompt_version}
    return hashlib.sha256(canonical_json(material).encode()).hexdigest()


def _response_hash(response: str) -> str:
    return hashlib.sha256(response.encode()).hexdigest()


class NarrativeCassette:
    """录制/回放 llm_fn(feedback, context) -> 模板字符串。"""

    def __init__(self, path: str, mode: str = "none",
                 model_label: str | None = None,
                 prompt_version: str | None = None):
        if mode not in _MODES:
            raise ValueError(f"unknown cassette mode {mode!r}, "
                             f"expected one of {_MODES}")
        self.path = path
        self.mode = mode
        self.stats = {"hits": 0, "misses": 0, "recorded": 0}
        self._existed_at_open = os.path.exists(path)
        self._entries: dict = {}
        self.recorded_at = None
        if self._existed_at_open:
            self._load(model_label, prompt_version)
        else:
            if model_label is None or prompt_version is None:
                raise ValueError(
                    "new cassette needs model_label and prompt_version "
                    "(they are bound into every key)")
            self.model_label = model_label
            self.prompt_version = prompt_version

    # ---------------------------------------------------------- 加载校验
    def _load(self, model_label, prompt_version):
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError) as exc:
            raise CassetteCorrupt(f"cassette unreadable: {exc}") from exc
        if data.get("cassette_version") != CASSETTE_VERSION:
            raise CassetteCorrupt(
                f"cassette_version {data.get('cassette_version')!r} != "
                f"{CASSETTE_VERSION!r}")
        self.model_label = data.get("model_label")
        self.prompt_version = data.get("prompt_version")
        self.recorded_at = data.get("recorded_at")
        if model_label is not None and model_label != self.model_label:
            raise CassetteCorrupt(
                f"model_label {model_label!r} != cassette "
                f"{self.model_label!r}; refusing cross-model replay")
        if (prompt_version is not None
                and prompt_version != self.prompt_version):
            raise CassetteCorrupt(
                f"prompt_version {prompt_version!r} != cassette "
                f"{self.prompt_version!r}")
        entries = data.get("entries")
        if not isinstance(entries, dict):
            raise CassetteCorrupt("cassette entries is not an object")
        for key, entry in entries.items():
            self._validate_entry(key, entry)
        self._entries = entries

    def _validate_entry(self, key, entry):
        if not isinstance(entry, dict):
            raise CassetteCorrupt(f"entry {key[:12]}… is not an object")
        response = entry.get("response")
        if not isinstance(response, str) or not response.strip():
            raise CassetteCorrupt(f"entry {key[:12]}… has empty response")
        if _response_hash(response) != entry.get("response_sha256"):
            raise CassetteCorrupt(
                f"entry {key[:12]}… response hash mismatch "
                f"(tampered or truncated cassette)")
        recomputed = cassette_key(entry.get("feedback"), entry.get("context"),
                                  self.model_label, self.prompt_version)
        if recomputed != key:
            raise CassetteCorrupt(
                f"entry {key[:12]}… key binding broken: stored "
                f"feedback/context hash to {recomputed[:12]}…")

    # ---------------------------------------------------------- 录制/回放
    def wrap(self, llm_fn):
        """返回同签名的 llm_fn: 按模式回放或录制。"""

        def wrapped(feedback, context):
            key = cassette_key(feedback, context, self.model_label,
                               self.prompt_version)
            if self.mode != "all" and key in self._entries:
                self.stats["hits"] += 1
                return self._entries[key]["response"]
            self.stats["misses"] += 1
            may_record = (self.mode in ("new_episodes", "all")
                          or (self.mode == "once"
                              and not self._existed_at_open))
            if not may_record:
                raise CassetteMiss(
                    f"cassette miss {key[:12]}… (mode={self.mode}, "
                    f"path={self.path}); replay never falls through "
                    f"to a live call")
            response = llm_fn(feedback, context)
            if not isinstance(response, str) or not response.strip():
                raise ValueError(
                    "empty narrative response not recorded "
                    f"(key {key[:12]}…); refusing to poison the cassette")
            self._entries[key] = {
                "feedback": feedback,
                "context": json.loads(canonical_json(context)),
                "response": response,
                "response_sha256": _response_hash(response),
            }
            self._save()
            self.stats["recorded"] += 1
            return response

        return wrapped

    def _save(self):
        data = {"cassette_version": CASSETTE_VERSION,
                "model_label": self.model_label,
                "prompt_version": self.prompt_version,
                "entries": self._entries}
        if self.recorded_at is not None:
            data["recorded_at"] = self.recorded_at
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1, sort_keys=True)
        os.replace(tmp, self.path)


def replay_only(cassette: NarrativeCassette):
    """纯回放 llm_fn: 内层是必抛的哨兵, 命中与否都证明无实时调用。

    须与 mode="none" (或已有磁带的 "once") 搭配: 未命中先抛
    CassetteMiss, 哨兵只会在录制模式被误用时触发。"""

    def _raiser(feedback, context):
        raise AssertionError(
            "replay_only inner llm called: cassette is in a record mode")

    return cassette.wrap(_raiser)
