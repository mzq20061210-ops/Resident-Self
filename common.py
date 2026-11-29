"""各模块共用：常量、日志（带问题记录）、OpenAI 兼容的 HTTP。不依赖插件实例。

v5.5 由这些文件合成（按顺序）：common.py、llm.py
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import OrderedDict
from typing import Any, Dict, List, Optional


# ══════════════════════════════════════════════════════════════ 各模块共用的常量和小工具。不依赖插件实例。（v5.4 及以前是 common.py）

try:
    from astrbot.api import logger as _base_logger  # AstrBot 的日志
except Exception:  # pragma: no cover  测试 / 脱离 AstrBot 单独跑时
    import logging
    _base_logger = logging.getLogger("self_block")


# ══════════════════════════════════════════════ v5.5 问题记录（坏了好查）
# 插件里所有 logger.warning / error 照常进 AstrBot 的日志，另外在这里留一份：
# 出在哪个文件哪一行哪个函数、第一次 / 最近一次是什么时候、一共几次。同一个地方同一种问题只记一条（数字不算）。
# /自检 和后台面板直接看；/自检 导出 写成一个文件，发给别人帮你看。
class Journal:
    MAX = 60

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.items: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
        self.dirty = False

    @staticmethod
    def _where() -> str:
        """调用 logger.warning 的那一行（跳过这个文件自己）。在 except 里时，再带上真正出错的那一行。"""
        here = os.path.abspath(__file__)
        loc = ""
        try:
            import traceback
            for fs in reversed(traceback.extract_stack()[:-1]):
                if os.path.abspath(fs.filename) != here:
                    loc = f"{os.path.basename(fs.filename)}:{fs.lineno} {fs.name}"
                    break
        except Exception:
            loc = ""
        try:
            import traceback
            tb = sys.exc_info()[2]
            if tb is not None:
                fs = traceback.extract_tb(tb)[-1]
                err = f"{os.path.basename(fs.filename)}:{fs.lineno} {fs.name}"
                if not loc.startswith(err.split(" ")[0]):
                    loc = (loc + " ← " if loc else "") + err
        except Exception:
            pass
        return loc or "?"

    def add(self, level: str, msg: str, where: str = "", now: Optional[float] = None) -> None:
        now = now if now is not None else time.time()
        msg = re.sub(r"^\[self_block\]\s*", "", str(msg))[:300]
        key = (where.split(" ← ")[0] + "|" + re.sub(r"\d+(\.\d+)?", "#", msg)[:120])
        with self._lock:
            it = self.items.get(key)
            if it:
                it["n"] += 1
                it["last"] = now
                it["msg"] = msg
                self.items.move_to_end(key)
            else:
                self.items[key] = {"level": level, "where": where, "msg": msg, "n": 1, "first": now, "last": now}
                while len(self.items) > self.MAX:
                    self.items.popitem(last=False)
            self.dirty = True

    def recent(self, n: int = 10, since: float = 0.0) -> List[Dict[str, Any]]:
        with self._lock:
            rows = [dict(v) for v in self.items.values() if v["last"] >= since]
        rows.sort(key=lambda r: -r["last"])
        return rows[:n]

    def dump(self) -> List[Dict[str, Any]]:
        with self._lock:
            self.dirty = False
            return [dict(v) for v in self.items.values()]

    def load(self, rows: List[Dict[str, Any]]) -> None:
        with self._lock:
            for r in rows or []:
                if isinstance(r, dict) and r.get("msg"):
                    key = str(r.get("where", "")).split(" ← ")[0] + "|" + re.sub(r"\d+(\.\d+)?", "#", r["msg"])[:120]
                    if key not in self.items:
                        self.items[key] = {"level": r.get("level", "warning"), "where": r.get("where", ""),
                                           "msg": r["msg"], "n": int(r.get("n", 1)), "first": float(r.get("first", 0)),
                                           "last": float(r.get("last", 0))}
            while len(self.items) > self.MAX:
                self.items.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self.items.clear()
            self.dirty = True


JOURNAL = Journal()


class _JLogger:
    """包一层：照常转给 AstrBot 的 logger，warning 以上另外记进 JOURNAL。"""

    def __init__(self, base) -> None:
        self._base = base

    def _rec(self, level: str, msg: Any, args: tuple) -> None:
        try:
            text = (str(msg) % args) if args else str(msg)
        except Exception:
            text = str(msg)
        try:
            JOURNAL.add(level, text, Journal._where())
        except Exception:
            pass

    def debug(self, msg, *a, **k):
        return self._base.debug(msg, *a, **k)

    def info(self, msg, *a, **k):
        return self._base.info(msg, *a, **k)

    def warning(self, msg, *a, **k):
        self._rec("warning", msg, a)
        return self._base.warning(msg, *a, **k)

    warn = warning

    def error(self, msg, *a, **k):
        self._rec("error", msg, a)
        return self._base.error(msg, *a, **k)

    def exception(self, msg, *a, **k):
        self._rec("error", msg, a)
        return self._base.exception(msg, *a, **k)

    def __getattr__(self, name):
        return getattr(self._base, name)


logger = _JLogger(_base_logger)


def report_exc(what: str, exc: BaseException) -> None:
    """不在 except 里、手上只有一个异常对象时（比如后台任务的 Future）：照样记下真正出错的那一行。"""
    where = what
    try:
        import traceback
        raw_tb = getattr(exc, "__traceback__", None)
        tb = traceback.extract_tb(raw_tb) if raw_tb else []
        if tb:
            fs = tb[-1]
            where = f"{os.path.basename(fs.filename)}:{fs.lineno} {fs.name}"
    except Exception:
        pass
    msg = f"{what}失败：{type(exc).__name__}: {exc}"
    JOURNAL.add("error", msg, where)
    try:
        _base_logger.warning("[self_block] %s", msg)
    except Exception:
        pass

PLUGIN_NAME = "astrbot_plugin_self_block"
DISPLAY_NAME = "常驻自我块"
VERSION = "v5.17.2.11"

CADENCE_FULL_EVERY = 5          # 每 5 次注入一次完整版
MAX_FILE_BYTES = 256 * 1024     # 单文件读取上限

KIND_ALIAS = {"事": "episodic", "经": "episodic", "性": "core", "底": "core",
              "实": "semantic", "好": "preference", "偏": "preference", "忌": "taboo",
              "称": "address", "口": "catchphrase", "惯": "habit"}
KIND_NAME = {"episodic": "经历", "core": "底线", "semantic": "事实",
             "preference": "偏好", "taboo": "忌讳", "address": "称呼",
             "catchphrase": "口头禅", "habit": "习惯", "reflection": "体会"}

SUMMARY_PROMPT = (
    "下面是一段用第一人称写的自我描述，要被压短。\n"
    "要求：\n"
    "1. 用第一人称，不许出现「指出」「表示」「认为」这种第三方句式；\n"
    "2. 保住动作和语气，不许写成报告体，不许列编号；\n"
    "3. 最多两句，说清是什么事、怎么说的；\n"
    "4. 不要加任何自己的解释。\n\n"
    "要压的内容：\n"
)


def _default_importance(kind: str) -> float:
    """底线/忌讳不衰减档 0.75，偏好类 0.6，其余 0.5。"""
    if kind in ("core", "taboo"):
        return 0.75
    if kind in ("preference", "address", "catchphrase", "habit"):
        return 0.6
    return 0.5


def _strip_cmd(text: str, names) -> str:
    """剥掉命令前缀。/记忆 记 x -> 记 x"""
    t = (text or "").strip()
    for n in names:
        for pre in ("/", ""):
            tok = pre + n
            if t.startswith(tok):
                return t[len(tok):].strip()
    return t


# ══════════════════════════════════════════════════════════════ HTTP 客户端 · OpenAI 兼容的 chat / embeddings。（v5.4 及以前是 llm.py）
#
# 全部是同步函数，只在 runtime 的 net 车道里调用，绝不在回话路径上直接跑。
# 失败一律返回空（"" / None），由调用方降级，不抛异常。

def post_json(url: str, key: str, payload: Dict[str, Any], timeout: float) -> Dict[str, Any]:
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def chat(url: str, key: str, model: str, system: str, user: str,
         max_tokens: int = 700, temperature: float = 0.2, timeout: float = 40,
         what: str = "模型") -> str:
    if not key:
        return ""
    try:
        data = post_json(url, key, {
            "model": model,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}],
            "temperature": temperature, "max_tokens": max_tokens,
        }, timeout)
        # choices 可能是 []（限流、内容审核拒绝时返回空数组）
        choices = data.get("choices") or []
        return (choices[0].get("message", {}).get("content") or "").strip() if choices else ""
    except urllib.error.HTTPError as e:
        logger.warning("[self_block] %s HTTP %d：%s", what, e.code, e.reason)
        return ""
    except Exception as exc:
        logger.warning("[self_block] %s请求失败：%s", what, exc)
        return ""


_NO_DIMS: set = set()      # v5.17.2.2 不认 dimensions 参数的 (地址, 模型)：硅基流动的 BAAI/bge-m3 带了就 400


def embed(url: str, key: str, model: str, text: str, dims: int,
          timeout: float = 20) -> Optional[List[float]]:
    """返回向量；失败抛异常（调用方要据此打开熔断）。
    v5.17.2.2：带 dimensions 被拒（400 / 422）就去掉它重试一次，记住这家这个模型以后都不带。"""
    payload: Dict[str, Any] = {"model": model, "input": (text or "")[:2000]}
    k = (url, model)
    if dims and k not in _NO_DIMS:
        try:
            data = post_json(url, key, dict(payload, dimensions=dims), timeout)
            return data["data"][0]["embedding"]
        except urllib.error.HTTPError as e:
            if e.code not in (400, 422):
                raise
        # v5.17.2.4 不带再试一次：成了才记住「这家不认 dimensions」（以前一次 400 就永久不带——
        # 内容太长、审核拒绝这类 400 也算进去了，之后拿到的是模型原生维度，跟库里的 512 维对不上）
        data = post_json(url, key, payload, timeout)
        _NO_DIMS.add(k)
        return data["data"][0]["embedding"]
    data = post_json(url, key, payload, timeout)
    return data["data"][0]["embedding"]


def embed_native(url: str, model: str) -> bool:
    """这家这个模型是不是不认 dimensions、按自己的原生维度出向量（签名要跟带维度的区分开）。"""
    return (url, model) in _NO_DIMS
