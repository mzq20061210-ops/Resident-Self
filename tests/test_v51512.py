"""v5.15.1.2 回归测试：后台模型用 AstrBot 里存好的聊天模型（embedsrc.AstrChat）、每条记忆多长（brain.extract_system）。

跑法（在插件目录里）：python -m pytest tests/test_v51512.py -q
"""
import asyncio
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

if "M" not in globals():
    sys.path.insert(0, str(ROOT))
    import brain as _brain        # noqa: E402
    import embedsrc as _embedsrc  # noqa: E402
    M = dict(vars(_embedsrc))
    M.update(vars(_brain))

_LOOP = None


def _loop():
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        threading.Thread(target=_LOOP.run_forever, daemon=True).start()
    return _LOOP


class _Meta:
    def __init__(self, i):
        self.id = i


class _Resp:
    def __init__(self, t):
        self.completion_text = t


class _Chat:
    def __init__(self, pid, model="m"):
        self.pid, self.m = pid, model
        self.provider_config = {"id": pid}

    def meta(self):
        return _Meta(self.pid)

    def get_model(self):
        return self.m

    async def text_chat(self, prompt, system_prompt="", contexts=None):
        return _Resp("old:" + self.pid)


class _Emb:
    async def get_embedding(self, t):
        return [1.0]


class _Ctx:
    def __init__(self, provs, using=None, llm=True, fail=False):
        self._p, self._using, self.fail, self.gen = provs, using, fail, []
        if not llm:
            self.llm_generate = None

    def get_provider_by_id(self, i):
        return self._p.get(i)

    def get_using_provider(self):
        return self._using

    async def llm_generate(self, chat_provider_id, prompt, system_prompt=""):
        self.gen.append((chat_provider_id, system_prompt, prompt))
        if self.fail:
            raise RuntimeError("429 rate limit")
        return _Resp("astr:" + chat_provider_id)


def _chat(ctx, pid=""):
    lp = _loop()
    ae = M["AstrEmbed"](ctx, "", 2.0)

    async def b():
        ae.bind_loop()
    asyncio.run_coroutine_threadsafe(b(), lp).result(5)
    return M["AstrChat"](ctx, pid, ae)


def test_chosen_model():
    ctx = _Ctx({"free": _Chat("free", "Qwen3-8B")}, using=_Chat("main"))
    ac = _chat(ctx, "free")
    assert ac.chat_sync("系统", "整理这段") == "astr:free"
    assert ctx.gen[-1] == ("free", "系统", "整理这段")
    st = ac.status()
    assert st["id"] == "free" and st["chosen"] and st["ok"] == 1 and st["model"] == "Qwen3-8B"


def test_empty_id_uses_current_chat_model():
    ctx = _Ctx({}, using=_Chat("deepseek_chat"))
    ac = _chat(ctx, "")
    assert ac.chat_sync("s", "u") == "astr:deepseek_chat"
    assert ac.status()["id"] == "deepseek_chat" and not ac.status()["chosen"]


def test_missing_model_and_no_model():
    ac = _chat(_Ctx({}, using=_Chat("main")), "gone")
    assert ac.provider() is None and ac.chat_sync("s", "u") is None and "gone" in ac.note
    ac2 = _chat(_Ctx({}, using=None), "")
    assert ac2.chat_sync("s", "u") is None and "还没有" in ac2.note


def test_old_astrbot_and_embedding_model():
    ac = _chat(_Ctx({}, using=_Chat("main"), llm=False), "")
    assert ac.chat_sync("s", "u") == "old:main"
    ac2 = _chat(_Ctx({"emb": _Emb()}), "emb")
    assert ac2.provider() is None


def test_failure_counts():
    ac = _chat(_Ctx({"free": _Chat("free")}, fail=True), "free")
    try:
        ac.chat_sync("s", "u")
        assert False, "should raise"
    except RuntimeError:
        pass
    assert ac.fail == 1 and "429" in ac.last_err


def test_no_loop_and_loop_thread():
    ac = M["AstrChat"](_Ctx({"free": _Chat("free")}), "free", M["AstrEmbed"](None, "", 1.0))
    assert ac.chat_sync("s", "u") is None and "事件循环" in ac.note
    ac2 = _chat(_Ctx({"free": _Chat("free")}), "free")

    async def on_loop():
        return ac2.chat_sync("s", "u")
    assert asyncio.run_coroutine_threadsafe(on_loop(), _loop()).result(3) is None


def test_memory_length_in_prompt():
    es = M["extract_system"]
    assert "不超过 40 字" in es("他")                          # 老写法不变
    s80 = es("他", 80)
    assert "不超过 80 字" in s80 and "怎么说起的" in s80 and "不超过 40 字" not in s80
    assert "不超过 30 字" in es("他", 30) and "怎么说起的" not in es("他", 30)
    assert "不超过 300 字" in es("他", 300)                     # 不钉死上限
