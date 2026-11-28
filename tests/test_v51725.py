"""v5.17.2.5 回归测试：剩下的优化项（通配符、导入去重、单字钩子、导出轮换、老 SQLite 全文索引）。

跑法（在插件目录里）：python -m pytest tests/test_v51725.py -q
"""
import json
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

if "ROOT" not in globals():
    ROOT = Path(__file__).resolve().parents[1]

if "M" not in globals():
    sys.path.insert(0, str(ROOT))
    import store as _store        # noqa: E402
    M = dict(vars(_store))


def _store():
    return M["MemoryStore"](str(Path(tempfile.mkdtemp()) / "m.db"))


def test_percent_and_underscore_are_literal():
    st = _store()
    st.add("这次考试我考了100%满分", "u")
    st.add("今天一切顺利，考了90分", "u")
    st.add("文件名叫a_b.txt", "u")
    st.add("文件名叫axb.txt", "u")
    got = [r["text"] for r in st.search_time("u", 0, time.time() + 10, "100%", 10)]
    assert got == ["这次考试我考了100%满分"]
    got = [r["text"] for r in st.search_time("u", 0, time.time() + 10, "a_b", 10)]
    assert got == ["文件名叫a_b.txt"]
    hits = st.search('"100%"', "u", 5)
    assert all("100%" in h["text"] for h in hits)


def test_import_emotions_not_doubled():
    st = _store()
    st.mood_add("开心", "u", 0.6, None, "他说升职了")
    data = st.export_all("u")
    st2 = _store()
    a = st2.import_all(data, "u")
    b = st2.import_all(data, "u")
    assert a["emotions"] >= 1 and b["emotions"] == 0


def test_single_char_hook_still_works():
    st = _store()
    mid = st.add("他下周要去拔智齿", "u")
    st.set_hooks(mid, ["牙"], "u")
    assert any(h["id"] == mid for h in st.search("牙好疼，后天就要拔了", "u", 5))


def test_fts_missing_tokenizer_drops_triggers():
    st = _store()
    st.add("一条记忆", "u")
    # 模拟换到不认 trigram 的环境：把全文表换成一个读不了的
    c = sqlite3.connect(str(st.path))
    try:
        c.execute("DROP TABLE memories_fts")
        c.execute("CREATE TABLE memories_fts (x)")          # 名字在，但不是 FTS 表：MATCH / 'rebuild' 都会出错
        c.commit()
    finally:
        c.close()
    st.close()
    st2 = M["MemoryStore"](str(st.path))
    # 不管全文索引能不能用，记、删都不能失败
    m = st2.add("又一条", "u")
    assert m and st2.delete(m, "u") is not False
