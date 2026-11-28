"""v5.15.1.1 回归测试：向量用 AstrBot 里存好的嵌入模型（embedsrc.AstrEmbed）。
拿假的 context / provider 和一个跑在别的线程里的事件循环（代替 AstrBot 的）测：按 ID 找、留空用第一个、填错不乱换、
失败和超时抛异常、在事件循环线程里同步要不会卡死、同步写法的 provider、空向量当失败、并发。

跑法（在插件目录里）：python -m pytest tests/test_v51511.py -q
"""
import asyncio
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

if "M" not in globals():
    sys.path.insert(0, str(ROOT))
    import embedsrc as _embedsrc  # noqa: E402
    M = dict(vars(_embedsrc))


class _Meta:
    def __init__(self, i):
        self.id = i


class _Prov:
    def __init__(self, pid, model, dim=8, fail=False, delay=0.0):
        self.pid, self.dim, self.fail, self.delay, self.calls = pid, dim, fail, delay, 0
        self.provider_config = {"id": pid, "embedding_model": model}

    def meta(self):
        return _Meta(self.pid)

    def get_model(self):
        return self.provider_config["embedding_model"]

    def get_dim(self):
        return self.dim

    async def get_embedding(self, text):
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail:
            raise RuntimeError("401 bad key")
        return [float((ord(c) % 5) + 1) for c in (text * self.dim)[:self.dim]]


class _Ctx:
    def __init__(self, provs, new_api=True):
        self._p = {p.pid: p for p in provs}
        self.new_api = new_api

        class PM:
            pass
        self.provider_manager = PM()
        self.provider_manager.embedding_provider_insts = list(provs)

    def get_provider_by_id(self, i):
        return self._p.get(i)

    def get_all_embedding_providers(self):
        if not self.new_api:
            raise AttributeError("old AstrBot")
        return list(self._p.values())


_LOOP = None


def _loop():
    """整个文件共用一个事件循环（代替 AstrBot 的），别每个测试开一个线程。"""
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        threading.Thread(target=_LOOP.run_forever, daemon=True).start()
    return _LOOP


def _bound(ctx, pid="", timeout=2.0):
    lp = _loop()
    ae = M["AstrEmbed"](ctx, pid, timeout)

    async def b():
        ae.bind_loop()
    asyncio.run_coroutine_threadsafe(b(), lp).result(5)
    return ae, lp


def test_no_loop_returns_none():
    ae = M["AstrEmbed"](_Ctx([_Prov("a", "m")]), "a")
    assert ae.embed_sync("你好") is None
    assert "事件循环" in ae.note


def test_by_id_and_signature():
    api = _Prov("openai_embedding", "BAAI/bge-m3", 16)
    ae, _ = _bound(_Ctx([_Prov("ollama", "bge-small-zh"), api]), "openai_embedding")
    v = ae.embed_sync("他芒果过敏")
    assert len(v) == 16 and api.calls == 1
    assert ae.signature() == "astrbot:openai_embedding:BAAI/bge-m3"


def test_empty_id_uses_first_and_old_api():
    ae, _ = _bound(_Ctx([_Prov("ollama", "bge-small-zh")], new_api=False), "")
    assert len(ae.embed_sync("x")) == 8
    assert ae.signature() == "astrbot:ollama:bge-small-zh"


def test_wrong_id_does_not_fall_back():
    p = _Prov("ollama", "m")
    ae, _ = _bound(_Ctx([p]), "nope")
    assert ae.embed_sync("x") is None and p.calls == 0
    assert "nope" in ae.note


def test_failure_and_timeout_raise():
    ae, _ = _bound(_Ctx([_Prov("bad", "m", fail=True)]), "bad")
    try:
        ae.embed_sync("x")
        assert False, "should raise"
    except RuntimeError:
        pass
    assert ae.fail == 1 and "401" in ae.last_err
    ae2, _ = _bound(_Ctx([_Prov("slow", "m", delay=1.0)]), "slow", 0.2)
    t0 = time.time()
    try:
        ae2.embed_sync("x")
        assert False, "should time out"
    except Exception:
        pass
    assert time.time() - t0 < 0.9 and ae2.fail == 1


def test_sync_call_on_loop_thread_does_not_deadlock():
    ae, lp = _bound(_Ctx([_Prov("a", "m")]), "a")

    async def on_loop():
        return ae.embed_sync("在事件循环线程里")
    assert asyncio.run_coroutine_threadsafe(on_loop(), lp).result(3) is None


def test_async_path():
    ae, lp = _bound(_Ctx([_Prov("a", "m", 12)]), "a")
    assert len(asyncio.run_coroutine_threadsafe(ae.embed_async("协程里"), lp).result(3)) == 12


def test_sync_provider_and_bad_vectors():
    class SyncP(_Prov):
        def get_embedding(self, text):
            return [[1.0, 2.0, 3.0]]          # 单条也包了一层

    class ZeroP(_Prov):
        async def get_embedding(self, text):
            return [0.0, 0.0]
    ae, _ = _bound(_Ctx([SyncP("s", "m")]))
    assert ae.embed_sync("x") == [1.0, 2.0, 3.0]
    ae2, _ = _bound(_Ctx([ZeroP("z", "m")]))
    try:
        ae2.embed_sync("x")
        assert False, "zero vector should fail"
    except ValueError:
        pass


def test_concurrent_and_listing():
    ae, _ = _bound(_Ctx([_Prov("a", "bge-small-zh", 8), _Prov("b", "bge-m3", 1024)]), "a")
    with ThreadPoolExecutor(4) as ex:
        outs = list(ex.map(lambda i: len(ae.embed_sync(f"句子{i}")), range(20)))
    assert set(outs) == {8} and ae.ok == 20
    assert ae.listing() == ["a（bge-small-zh，8 维）", "b（bge-m3，1024 维）"]
    st = ae.status()
    assert st["ok"] == 20 and st["dim"] == 8 and st["loop"]
