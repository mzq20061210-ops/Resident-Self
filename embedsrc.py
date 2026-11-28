"""v5.15.1.1 向量从哪来：用 AstrBot 里已经存好的嵌入模型。v5.15.1.2 后台模型（整理、反思、读心、改写）也能用 AstrBot 里存好的聊天模型（AstrChat）。

向量：用 AstrBot 里已经存好的嵌入模型（「模型提供商 → 嵌入」，本地的 Ollama / 自己写的离线模型、
或者硅基流动、OpenAI 这类接口都行）。

只管三件事：找到那个 provider、把计算交回 AstrBot 的事件循环（provider 的网络客户端绑在它上面）、把结果带回来。
不碰数据库、不读插件配置，纯标准库，测试里拿假的 context / provider 就能跑。

用法：
    ae = AstrEmbed(context, "openai_embedding")   # ID 留空 = 用 AstrBot 里第一个嵌入模型
    ae.bind_loop()                                # 在 AstrBot 的协程里调一次（插件的钩子里）
    vec = ae.embed_sync("他芒果过敏")              # 在插件自己的线程里调：等结果（最多 timeout 秒）
    vec = await ae.embed_async("他芒果过敏")       # 在协程里调
失败抛异常（调用方据此打开熔断）；还没拿到事件循环、或者在事件循环线程里同步调（会卡死）时返回 None，不抛。
"""

from __future__ import annotations

import asyncio
import math
import threading
import time
from typing import Any, List, Optional


class AstrEmbed:
    def __init__(self, context: Any, provider_id: str = "", timeout: float = 20.0):
        self.context = context
        self.pid = (provider_id or "").strip()
        self.timeout = float(timeout)
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self.loop_tid: Optional[int] = None
        # /自检 看的
        self.ok = 0
        self.fail = 0
        self.last_err = ""       # 上一次真失败的原因（接口报错、超时、空向量）
        self.note = ""           # 这会儿为什么没算（还没拿到事件循环、找不到模型），算成一次就清掉
        self.dim = 0
        self.ms_total = 0.0
        self.resolved_id = ""
        self.model = ""

    # ───────────────────────── 事件循环
    def bind_loop(self, loop: Optional[asyncio.AbstractEventLoop] = None) -> None:
        """在 AstrBot 的协程里调：记下事件循环和它所在的线程。拿不到正在跑的循环就什么都不做。"""
        if loop is None:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return
        if loop is not self.loop:
            self.loop = loop
            self.loop_tid = threading.get_ident()

    def _loop_ready(self) -> bool:
        lp = self.loop
        return lp is not None and not lp.is_closed() and lp.is_running()

    # ───────────────────────── 找 provider
    @staticmethod
    def is_embedding(p: Any) -> bool:
        return p is not None and callable(getattr(p, "get_embedding", None))

    def candidates(self) -> List[Any]:
        """AstrBot 里所有能用的嵌入模型。新版有 get_all_embedding_providers，老一点的从 provider_manager 拿。"""
        out: List[Any] = []
        fn = getattr(self.context, "get_all_embedding_providers", None)
        if callable(fn):
            try:
                out = list(fn() or [])
            except Exception:
                out = []
        if not out:
            pm = getattr(self.context, "provider_manager", None)
            try:
                out = list(getattr(pm, "embedding_provider_insts", None) or [])
            except Exception:
                out = []
        return [p for p in out if self.is_embedding(p)]

    @staticmethod
    def id_of(p: Any) -> str:
        meta = getattr(p, "meta", None)
        if callable(meta):
            try:
                i = getattr(meta(), "id", None)
                if i:
                    return str(i)
            except Exception:
                pass
        cfg = getattr(p, "provider_config", None)
        if isinstance(cfg, dict) and cfg.get("id"):
            return str(cfg["id"])
        return ""

    @staticmethod
    def model_of(p: Any) -> str:
        fn = getattr(p, "get_model", None)
        if callable(fn):
            try:
                m = fn()
                if m:
                    return str(m)
            except Exception:
                pass
        cfg = getattr(p, "provider_config", None)
        if isinstance(cfg, dict):
            return str(cfg.get("embedding_model") or cfg.get("model") or "")
        return ""

    @staticmethod
    def dim_of(p: Any) -> int:
        fn = getattr(p, "get_dim", None)
        if callable(fn):
            try:
                return int(fn() or 0)
            except Exception:
                return 0
        return 0

    def provider(self) -> Any:
        """填了 ID 就按 ID 找（找不到返回 None，不偷偷换成别的）；没填用第一个。每次现找：AstrBot 里改了配置会换实例。"""
        p = None
        if self.pid:
            fn = getattr(self.context, "get_provider_by_id", None)
            if callable(fn):
                try:
                    p = fn(self.pid)
                except Exception:
                    p = None
            if not self.is_embedding(p):
                p = next((c for c in self.candidates() if self.id_of(c) == self.pid), None)
        else:
            cs = self.candidates()
            p = cs[0] if cs else None
        if p is not None:
            self.resolved_id = self.id_of(p) or self.pid
            self.model = self.model_of(p)
        return p

    def signature(self) -> str:
        """存进每条记忆的 embedding_model：换了 provider 或模型，旧向量就不跟新的混着比。还没找到 provider 时是空串。"""
        pid = self.resolved_id or self.pid
        if not pid:
            return ""
        return "astrbot:" + pid + (":" + self.model if self.model else "")

    # ───────────────────────── 算
    @staticmethod
    def _clean(v: Any) -> Optional[List[float]]:
        if v is None:
            return None
        try:
            if hasattr(v, "tolist"):
                v = v.tolist()
            if v and isinstance(v[0], (list, tuple)):      # 有的 provider 单条也包一层
                v = v[0]
            out = [float(x) for x in v]
        except (TypeError, ValueError, IndexError):
            return None
        if not out or any(math.isnan(x) or math.isinf(x) for x in out):
            return None
        if not any(out):
            return None
        return out

    async def _call(self, p: Any, text: str) -> Any:
        r = p.get_embedding(text)
        if asyncio.iscoroutine(r) or isinstance(r, asyncio.Future):
            r = await r
        return r

    def _done(self, v: Optional[List[float]], t0: float) -> List[float]:
        if v is None:
            self.fail += 1
            self.last_err = "嵌入模型返回了空的 / 认不出的向量"
            raise ValueError(self.last_err)
        self.ok += 1
        self.note = ""
        self.dim = len(v)
        self.ms_total += (time.perf_counter() - t0) * 1000.0
        return v

    def _failed(self, exc: BaseException) -> None:
        self.fail += 1
        self.last_err = (type(exc).__name__ + "：" + str(exc))[:160] if str(exc) else type(exc).__name__

    def embed_sync(self, text: str) -> Optional[List[float]]:
        """在插件自己的线程里调。还没拿到事件循环、在事件循环线程里调、AstrBot 里没有嵌入模型：返回 None。"""
        if not (text or "").strip():
            return None
        if not self._loop_ready():
            self.note = "还没拿到 AstrBot 的事件循环（聊一句就有了）"
            return None
        if threading.get_ident() == self.loop_tid:
            return None          # 在事件循环线程里同步等它自己 = 卡死；这一次就不用向量
        p = self.provider()
        if p is None:
            self.note = ("AstrBot 里找不到 ID 是「%s」的嵌入模型" % self.pid) if self.pid else "AstrBot 里还没有嵌入模型"
            return None
        t0 = time.perf_counter()
        fut = asyncio.run_coroutine_threadsafe(self._call(p, text), self.loop)
        try:
            raw = fut.result(self.timeout)
        except Exception as exc:
            fut.cancel()
            self._failed(exc)
            raise
        return self._done(self._clean(raw), t0)

    async def embed_async(self, text: str) -> Optional[List[float]]:
        if not (text or "").strip():
            return None
        self.bind_loop()
        p = self.provider()
        if p is None:
            self.note = ("AstrBot 里找不到 ID 是「%s」的嵌入模型" % self.pid) if self.pid else "AstrBot 里还没有嵌入模型"
            return None
        t0 = time.perf_counter()
        try:
            raw = await asyncio.wait_for(self._call(p, text), self.timeout)
        except Exception as exc:
            self._failed(exc)
            raise
        return self._done(self._clean(raw), t0)

    # ───────────────────────── /自检
    def status(self) -> dict:
        n = self.ok
        return {"id": self.resolved_id or self.pid, "model": self.model, "ok": self.ok, "fail": self.fail,
                "dim": self.dim, "avg_ms": round(self.ms_total / n, 1) if n else 0.0, "err": self.last_err,
                "note": self.note,
                "loop": self._loop_ready()}

    def listing(self) -> List[str]:
        """AstrBot 里能选的嵌入模型：「ID（模型，维度）」。"""
        out = []
        for p in self.candidates():
            i, m, d = self.id_of(p) or "?", self.model_of(p), self.dim_of(p)
            out.append(i + ("（" + "，".join(x for x in (m, f"{d} 维" if d else "") if x) + "）" if (m or d) else ""))
        return out


class AstrChat:
    """v5.15.1.2 后台那一路模型（整理、反思、读心、出戏改写、压缩）用 AstrBot 里存好的聊天模型。
    跟 AstrEmbed 共用事件循环（loop_of 传 AstrEmbed，它在插件钩子里记下 AstrBot 的循环）。
    优先 context.llm_generate(chat_provider_id=…)（AstrBot v4.5.7+），老版本退回 provider.text_chat。
    失败抛异常；没拿到事件循环 / 在事件循环线程里同步调 / 找不到模型时返回 None。"""

    def __init__(self, context: Any, provider_id: str = "", loop_of: Any = None):
        self.context = context
        self.pid = (provider_id or "").strip()
        self.loop_of = loop_of
        self.ok = 0
        self.fail = 0
        self.last_err = ""
        self.note = ""
        self.ms_total = 0.0
        self.model = ""
        self.resolved_id = ""

    def provider(self) -> Any:
        """填了 ID 按 ID 找；没填用 AstrBot 当前的聊天模型（她聊天用的那个）。找不到返回 None。"""
        p = None
        if self.pid:
            fn = getattr(self.context, "get_provider_by_id", None)
            if callable(fn):
                try:
                    p = fn(self.pid)
                except Exception:
                    p = None
        else:
            fn = getattr(self.context, "get_using_provider", None)
            if callable(fn):
                try:
                    p = fn()
                except Exception:
                    p = None
        if p is None or not (callable(getattr(p, "text_chat", None)) or hasattr(self.context, "llm_generate")):
            return None
        if callable(getattr(p, "get_embedding", None)) and not callable(getattr(p, "text_chat", None)):
            return None            # 选成了嵌入模型
        try:
            gm = getattr(p, "get_model", None)
            self.model = str(gm() if callable(gm) else "") or self.model
        except Exception:
            pass
        self.resolved_id = self.pid or AstrEmbed.id_of(p)
        return p

    @staticmethod
    def _text_of(r: Any) -> str:
        if r is None:
            return ""
        if isinstance(r, str):
            return r
        t = getattr(r, "completion_text", None)
        if t is None:
            t = getattr(r, "text", None)
        return str(t or "")

    async def _call(self, p: Any, system: str, user: str) -> str:
        ctx = self.context
        pid = self.resolved_id or self.pid
        if pid and callable(getattr(ctx, "llm_generate", None)):
            try:
                r = await ctx.llm_generate(chat_provider_id=pid, prompt=user, system_prompt=system)
            except TypeError:       # 不认 system_prompt 的版本：拼到前面
                r = await ctx.llm_generate(chat_provider_id=pid, prompt=f"{system}\n\n{user}")
            return self._text_of(r)
        r = p.text_chat(prompt=user, system_prompt=system, contexts=[])
        if asyncio.iscoroutine(r):
            r = await r
        return self._text_of(r)

    def chat_sync(self, system: str, user: str, timeout: float = 40.0) -> Optional[str]:
        lo = self.loop_of
        lp = getattr(lo, "loop", None)
        if lp is None or lp.is_closed() or not lp.is_running():
            self.note = "还没拿到 AstrBot 的事件循环（聊一句就有了）"
            return None
        if threading.get_ident() == getattr(lo, "loop_tid", None):
            return None
        p = self.provider()
        if p is None:
            self.note = (f"AstrBot 里找不到 ID 是「{self.pid}」的聊天模型" if self.pid
                         else "AstrBot 里还没有聊天模型")
            return None
        t0 = time.perf_counter()
        fut = asyncio.run_coroutine_threadsafe(self._call(p, system, user), lp)
        try:
            out = fut.result(timeout)
        except Exception as exc:
            fut.cancel()
            self.fail += 1
            self.last_err = (type(exc).__name__ + "：" + str(exc))[:160] if str(exc) else type(exc).__name__
            raise
        out = (out or "").strip()
        if not out:
            self.fail += 1
            self.last_err = "模型回了空的"
            return ""
        self.ok += 1
        self.note = ""
        self.ms_total += (time.perf_counter() - t0) * 1000.0
        return out

    def status(self) -> dict:
        return {"id": self.resolved_id or self.pid, "model": self.model, "chosen": bool(self.pid), "ok": self.ok, "fail": self.fail,
                "avg_ms": round(self.ms_total / self.ok) if self.ok else 0, "err": self.last_err, "note": self.note}
