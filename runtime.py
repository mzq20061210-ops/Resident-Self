"""v4.3 运行时 · 把「回话」和「杂活」分开跑。

v4.2 的问题：每一轮回话路径上，衰减、备份、检索、写心情、写日志、读心、向量，
全用 asyncio.to_thread 塞进 asyncio 默认线程池，再在里面跑同步 SQLite 和同步 HTTP。
群聊一热闹，默认线程池被这些杂活占满，回话排在后面——慢的不是哪一步，是排队。

v4.3 的做法：四条车道，各自有界，谁也不碰 asyncio 默认线程池。

  hot   回话要等的读（检索、组注入）。2 条线程。只读 SQLite，几毫秒。
  cmd   指令和工具要等的读写（/记忆 体检、瘦身这种慢活）。2 条线程，慢也不挡回话。
  net   所有 HTTP（向量、读心、整理、反思、压缩）。3 条线程，按种类限流：
        超过并发上限的可选活（读心、整理）直接丢掉，不排队——宁可这一轮少读一次心，
        也不让网络把线程占住。
  bg    单线程后台：所有写入（心情流水、心的状态、加固、日志、auto.md、计数器）
        和定时维护（衰减、备份、反思调度）。写入合并去重，日志批量落盘。

回话路径只剩：心跳（纯内存计算）→ 一次 hot 车道的读 → 拼注入。
"""

from __future__ import annotations

import asyncio
import queue
import threading
import time

try:
    import weakref
except ImportError:  # pragma: no cover  受限环境没有 weakref 就退回强引用
    weakref = None  # type: ignore
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, Callable, Dict, List, Optional, Tuple

try:
    from .common import logger, report_exc
except ImportError:  # pragma: no cover
    from common import logger, report_exc  # type: ignore


class Lane:
    """一条专用线程车道。run() 一定执行；try_submit() 按种类限流，超限返回 None。"""

    def __init__(self, name: str, workers: int, caps: Optional[Dict[str, int]] = None,
                 low_priority: Optional[set] = None):
        self.name = name
        self.workers = max(1, int(workers))
        self.ex = ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix=f"sb-{name}")
        self.caps = dict(caps or {})
        self.low_priority = frozenset(low_priority or ())
        self.inflight: Dict[str, int] = {}
        self.dropped: Dict[str, int] = {}
        self.submitted = 0
        self._lock = threading.Lock()
        self._pending: set = set()
        self.closed = False

    async def run(self, fn: Callable, *a, **k):
        """等它做完。用于回话 / 指令必须要结果的读。"""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self.ex, _call(fn, a, k))

    def try_submit(self, kind: str, fn: Callable, *a, **k) -> Optional[Future]:
        """不等。超过这个种类的并发上限就丢掉（计数），返回 None。
        v5.17.2.8：车道的 worker 数不一定够各 kind 的上限之和——整理/压缩/补图谱这类
        本来就不紧急的活（low_priority），车道里已跑满的线程数够了就直接丢，不去挤线程池的
        队列，给读心 / 反思这类要快的让出位置。"""
        if self.closed:
            return None
        with self._lock:
            cap = self.caps.get(kind)
            cur = self.inflight.get(kind, 0)
            if cap is not None and cur >= cap:
                self.dropped[kind] = self.dropped.get(kind, 0) + 1
                return None
            if kind in self.low_priority and sum(self.inflight.values()) >= self.workers:
                self.dropped[kind] = self.dropped.get(kind, 0) + 1
                return None
            self.inflight[kind] = cur + 1
            self.submitted += 1
        try:
            fut = self.ex.submit(_call(fn, a, k))
        except RuntimeError:  # 已关闭
            with self._lock:
                self.inflight[kind] -= 1
            return None

        with self._lock:
            self._pending.add(fut)

        def _done(_f, kind=kind):
            with self._lock:
                self.inflight[kind] = max(0, self.inflight.get(kind, 1) - 1)
                self._pending.discard(_f)
            # v5.5：后台任务自己没接住的异常，以前就悄悄没了；现在记下来（/自检 能看到出在哪一行）
            try:
                if not _f.cancelled() and _f.exception() is not None:
                    report_exc(f"{self.name} 车道的「{kind}」", _f.exception())
            except Exception:
                pass
        fut.add_done_callback(_done)
        return fut

    def pending(self) -> List[Future]:
        """还没做完的（try_submit 投进来的）。卸载、测试时用来等。"""
        with self._lock:
            return list(self._pending)

    def busy(self, kind: str) -> int:
        with self._lock:
            return self.inflight.get(kind, 0)

    def stats(self) -> Dict[str, Any]:
        with self._lock:
            return {"workers": self.workers, "inflight": dict(self.inflight),
                    "dropped": dict(self.dropped), "submitted": self.submitted}

    def shutdown(self, wait: bool = False) -> None:
        self.closed = True
        try:
            self.ex.shutdown(wait=wait, cancel_futures=True)
        except TypeError:  # Python < 3.9
            self.ex.shutdown(wait=wait)


def _call(fn, a, k):
    if not a and not k:
        return fn
    return lambda: fn(*a, **k)


class Background:
    """单线程后台：写入队列 + 定时任务。

    - put(fn)                 按顺序执行（auto.md 追加这种不能合并的）
    - put(fn, key="x")        同 key 还没执行的会被新的替换（心的状态、计数器：只要最新的）
    - put(fn, droppable=True) 队列太长时直接丢（日志）
    - every(秒, fn)           定时任务（衰减、备份、刷盘）
    - flush()                 等队列清空（测试、卸载时用）
    """

    MAX_QUEUE = 2000

    def __init__(self, name: str = "bg"):
        self.name = name
        self.q: "queue.Queue[Tuple[Optional[str], Any]]" = queue.Queue()
        self._keyed: Dict[str, Callable] = {}
        self._lock = threading.Lock()
        self._jobs: List[List[Any]] = []   # [间隔, 下次时间, fn, 名字]
        self.dropped = 0
        self.done = 0
        self.errors = 0
        self.last_error = ""
        self._stop = threading.Event()
        self._t: Optional[threading.Thread] = None   # 第一次有活才起线程

    def _ensure(self) -> None:
        if self._t is None and not self._stop.is_set():
            with self._lock:
                if self._t is None:
                    self._t = threading.Thread(target=self._loop, name=f"sb-{self.name}", daemon=True)
                    self._t.start()

    # ── 投递
    def put(self, fn: Callable, *a, key: Optional[str] = None, droppable: bool = False, **k) -> bool:
        if self._stop.is_set():
            return False
        self._ensure()
        job = _call(fn, a, k)
        if droppable and self.q.qsize() >= self.MAX_QUEUE:
            self.dropped += 1
            return False
        if key is not None:
            with self._lock:
                fresh = key not in self._keyed
                self._keyed[key] = job
            if fresh:
                self.q.put((key, None))
            return True
        self.q.put((None, job))
        return True

    def every(self, seconds: float, fn: Callable, name: str = "", first_in: Optional[float] = None) -> None:
        """定时任务。绑定方法只存弱引用：插件被回收后任务自动作废，不会把插件钉在内存里。
        第一次 put() 时才起线程——一直没人说话的实例不占线程。"""
        nxt = time.monotonic() + (seconds if first_in is None else first_in)
        if weakref is not None and hasattr(fn, "__self__"):
            ref = weakref.WeakMethod(fn)
        else:
            ref = (lambda f=fn: f)
        with self._lock:
            self._jobs.append([float(seconds), nxt, ref, name or getattr(fn, "__name__", "job")])

    def flush(self, timeout: float = 10.0) -> bool:
        """等前面投进来的全部做完（包括合并的）。"""
        if self._stop.is_set():
            return False
        if self._t is None:
            if self.q.empty():
                return True
            self._ensure()
        if threading.current_thread() is self._t:
            return False   # 在后台线程里等自己会死锁
        ev = threading.Event()
        self.q.put((None, ev.set))
        return ev.wait(timeout)

    def run_due_now(self) -> None:
        """测试用：让所有定时任务立刻跑一次。"""
        with self._lock:
            for j in self._jobs:
                j[1] = 0.0
        self.q.put((None, lambda: None))

    def stop(self, timeout: float = 3.0) -> None:
        if self._stop.is_set():
            return
        inside = threading.current_thread() is self._t
        if not inside:
            self.flush(timeout)
        self._stop.set()
        self.q.put((None, lambda: None))
        if self._t is not None and not inside:
            self._t.join(timeout)

    def stats(self) -> Dict[str, Any]:
        return {"running": bool(self._t and self._t.is_alive()),
                "queued": self.q.qsize(), "done": self.done, "dropped": self.dropped,
                "errors": self.errors, "last_error": self.last_error,
                "jobs": [j[3] for j in self._jobs]}

    # ── 线程
    def _loop(self) -> None:
        while not self._stop.is_set():
            wait = 1.0
            now = time.monotonic()
            with self._lock:
                due = [j for j in self._jobs if j[1] <= now]
                for j in due:
                    j[1] = now + j[0]
                if self._jobs:
                    wait = max(0.05, min(1.0, min(j[1] for j in self._jobs) - now))
            dead = []
            for j in due:
                f = j[2]()
                if f is None:
                    dead.append(j)
                else:
                    self._exec(f, j[3])
            if dead:
                with self._lock:
                    self._jobs = [j for j in self._jobs if j not in dead]
            try:
                key, job = self.q.get(timeout=wait)
            except queue.Empty:
                continue
            if key is not None:
                with self._lock:
                    job = self._keyed.pop(key, None)
            if job is not None:
                self._exec(job, key or "")

    def _exec(self, job: Callable, name: str) -> None:
        try:
            job()
            self.done += 1
        except (KeyboardInterrupt, SystemExit):
            raise
        except BaseException as exc:  # 后台任何失败都只记日志，不影响回话（v5.17.2.4 BaseException 也接住，别让写线程悄悄退出）
            self.errors += 1
            self.last_error = f"{name}: {exc!r}"
            logger.warning("[self_block] 后台任务失败（%s）：%r", name or "?", exc)


class Runtime:
    def __init__(self, hot: int = 2, cmd: int = 2, net: int = 3,
                 net_caps: Optional[Dict[str, int]] = None):
        caps = {"embed": 2, "mind": 2, "extract": 1, "reflect": 1, "summarize": 1, "graph": 1, "react": 1}
        caps.update(net_caps or {})
        self.hot = Lane("hot", hot)
        self.cmd = Lane("cmd", cmd)
        # v5.17.2.8：整理 / 压缩摘要 / 补图谱不紧急，车道忙满时先丢它们，
        # 别让它们挤占读心（mind）/ 反思（react）这类要快的任务的线程
        self.net = Lane("net", net, caps, low_priority={"extract", "summarize", "graph"})
        self.bg = Background("bg")

    def stats(self) -> Dict[str, Any]:
        return {"hot": self.hot.stats(), "cmd": self.cmd.stats(), "net": self.net.stats(),
                "bg": self.bg.stats()}

    def close(self) -> None:
        self.bg.stop()
        for lane in (self.hot, self.cmd, self.net):
            lane.shutdown(wait=False)


async def wait_future(fut: Optional[Future], timeout: float):
    """在 timeout 内等一个线程 Future；超时返回 None（Future 照常在后台跑完）。"""
    if fut is None or fut.cancelled():
        return None
    if timeout <= 0:
        try:
            return fut.result() if fut.done() and not fut.exception() else None
        except BaseException:          # v5.17.2.4 被取消的（插件重载时）
            return None
    try:
        return await asyncio.wait_for(asyncio.shield(asyncio.wrap_future(fut)), timeout)
    except asyncio.TimeoutError:
        return None
    except asyncio.CancelledError:
        if fut.cancelled():
            return None               # 是那个线程任务被取消了，不是我们这个协程
        raise
    except Exception:
        return None
