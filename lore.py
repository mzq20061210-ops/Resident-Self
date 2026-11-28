"""v5.7 设定书 + 角色卡导入。纯标准库，不调模型。

设定书参考 SillyTavern 的 World Info / Lorebook（docs.sillytavern.app/usage/core-concepts/worldinfo）：
一条设定 = 几个关键词 + 一段内容。聊到关键词时才把内容放进这一轮，平时一个字不占。
- 关键词：普通词按包含算（中文）；纯英文 / 数字按整词算（「AI」不会命中「said」）；`/正则/i` 按正则
- 第二组关键词（可选）：任一 / 全部 / 都没有 / 不全有——「猫」+「都没有：玩偶」= 说真猫才放
- 常驻：不看关键词，一直在（放系统提示里，两轮之间不变，提示缓存照样命中）
- 余温（sticky）：命中以后接下来几轮也留着，「那它后来呢」也接得上
- 递归一层：放进来的设定里提到别的关键词，那条也带上
- 预算：超了先丢优先级低的
存在数据目录的 lore.json 里，能直接手改，改了存一下就生效。

角色卡：TavernAI / SillyTavern 的 V1 / V2 / V3（PNG 里的 chara / ccv3 文字块，或者 json）。
读出名字、描述、性格、场景、开场白、示例对话 → 写一份 self.md 草稿；卡里带的设定书（character_book）并进 lore.json。
"""

from __future__ import annotations

import base64
import json
import os
import random
import re
import struct
import threading
import time
import zlib
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

LOGICS = ("任一", "全部", "都没有", "不全有")
# SillyTavern 的 selectiveLogic：0 AND ANY · 1 NOT ALL · 2 NOT ANY · 3 AND ALL
_ST_LOGIC = {0: "任一", 1: "不全有", 2: "都没有", 3: "全部"}
_ST_LOGIC_BACK = {v: k for k, v in _ST_LOGIC.items()}

MAX_ENTRIES = 500
MAX_CONTENT = 2000
MAX_KEYS = 20
SCAN_CHARS = 4000            # 一轮最多扫多少字（防超长消息 + 正则太慢）
_WORDISH = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_ '\-]*$")
_REGEX_KEY = re.compile(r"^/(.+)/([imsu]*)$", re.S)


def macros(text: str, char: str = "", user: str = "他") -> str:
    """{{char}} {{user}} <BOT> <USER> 换成名字（没有名字的 char 换成「我」）。"""
    if not text:
        return ""
    c = char or "我"
    t = re.sub(r"\{\{\s*char\s*\}\}|<BOT>|<CHAR>", c, text, flags=re.I)
    t = re.sub(r"\{\{\s*user\s*\}\}|<USER>", user or "他", t, flags=re.I)
    t = re.sub(r"\{\{\s*(?:original|random[^}]*|roll[^}]*|//[^}]*)\s*\}\}", "", t, flags=re.I)
    return t


def _clean_keys(keys: Any) -> List[str]:
    if isinstance(keys, str):
        keys = re.split(r"[,，、\n]+", keys)
    out: List[str] = []
    for k in keys or []:
        k = str(k).strip()
        if k and k not in out and len(k) <= 200:
            out.append(k)
    return out[:MAX_KEYS]


def new_entry(keys: Any, content: str, **kw) -> Dict[str, Any]:
    e = {
        "id": 0,
        "keys": _clean_keys(keys),
        "secondary": _clean_keys(kw.get("secondary") or []),
        "logic": kw.get("logic") if kw.get("logic") in LOGICS else "任一",
        "content": str(content or "").strip()[:MAX_CONTENT],
        "constant": bool(kw.get("constant", False)),
        "enabled": bool(kw.get("enabled", True)),
        "order": int(kw.get("order", 100) or 100),
        "priority": int(kw.get("priority", 10) or 10),
        "sticky": int(kw.get("sticky", -1) if kw.get("sticky") is not None else -1),
        "probability": max(0, min(int(kw.get("probability", 100) if kw.get("probability") is not None else 100), 100)),
        "case_sensitive": bool(kw.get("case_sensitive", False)),
        "comment": str(kw.get("comment") or "")[:60],
        "source": str(kw.get("source") or "")[:40],
    }
    return e


def _entry_from_dict(x: Dict[str, Any]) -> Dict[str, Any]:
    kw = {k: v for k, v in x.items() if k not in ("keys", "content", "id")}
    e = new_entry(x.get("keys"), x.get("content"), **kw)
    e["id"] = int(x.get("id") or 0) if str(x.get("id") or "0").isdigit() else 0
    return e


# ─────────────────────────────── 匹配
_RX_CACHE: Dict[str, Any] = {}


def _rx(key: str):
    if key in _RX_CACHE:
        return _RX_CACHE[key]
    m = _REGEX_KEY.match(key)
    rx = None
    if m:
        flags = 0
        for ch in m.group(2):
            flags |= {"i": re.I, "m": re.M, "s": re.S, "u": 0}.get(ch, 0)
        try:
            rx = re.compile(m.group(1), flags)
        except re.error:
            rx = False
    if len(_RX_CACHE) > 2000:
        _RX_CACHE.clear()
    _RX_CACHE[key] = rx
    return rx


def key_hit(key: str, text: str, case: bool = False) -> bool:
    if not key or not text:
        return False
    rx = _rx(key)
    if rx is False:
        return False
    if rx is not None:
        return bool(rx.search(text))
    if _WORDISH.match(key):
        return bool(re.search(r"(?<![A-Za-z0-9_])" + re.escape(key) + r"(?![A-Za-z0-9_])", text,
                              0 if case else re.I))
    return (key in text) if case else (key.lower() in text.lower())


def entry_hit(e: Dict[str, Any], text: str) -> Optional[str]:
    """这条设定被 text 触发了吗？触发了返回命中的那个关键词。"""
    case = bool(e.get("case_sensitive"))
    prim = next((k for k in e.get("keys") or [] if key_hit(k, text, case)), None)
    if prim is None:
        return None
    sec = e.get("secondary") or []
    if not sec:
        return prim
    hits = [k for k in sec if key_hit(k, text, case)]
    logic = e.get("logic") or "任一"
    ok = {"任一": bool(hits), "全部": len(hits) == len(sec), "都没有": not hits,
          "不全有": len(hits) < len(sec)}.get(logic, bool(hits))
    return prim if ok else None


class LoreBook:
    """lore.json 的内存副本。读写都在调用方线程里（main.py 放在 hot / cmd 车道）。"""

    def __init__(self, path: Path, sticky: int = 1, scan_depth: int = 2):
        self.path = Path(path)
        self.default_sticky = max(0, int(sticky))
        self.scan_depth = max(0, int(scan_depth))
        self.char_name = ""
        self.entries: List[Dict[str, Any]] = []
        self.next_id = 1
        self.error = ""
        self._sig: Tuple[float, int] = (-1.0, -1)
        self._lock = threading.Lock()

    # ---- 文件
    def reload(self) -> bool:
        """文件改了就重读。返回现在有没有设定。坏 json 不丢已有的，记在 error 里。"""
        try:
            st = self.path.stat()
            sig = (st.st_mtime, st.st_size)
        except OSError:
            if self._sig != (0.0, 0):
                with self._lock:
                    self.entries, self._sig, self.error = [], (0.0, 0), ""
            return False
        if sig == self._sig:
            return bool(self.entries)
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8-sig") or "{}")
            ents, nxt, name = self._parse(raw)
            with self._lock:
                self.entries, self.next_id, self.char_name = ents, nxt, name
                self.error = ""
        except Exception as exc:
            self.error = f"lore.json 读不了（{type(exc).__name__}），先用上次读到的"
        self._sig = sig
        return bool(self.entries)

    @staticmethod
    def _parse(raw: Any) -> Tuple[List[Dict[str, Any]], int, str]:
        if not isinstance(raw, dict):
            raise ValueError("不是对象")
        if raw.get("format") != "self_block_lore":
            ents = [dict(e, source=e.get("source") or "导入") for e in from_any(raw)]
            name = str(raw.get("name") or "")
        else:
            ents = [_entry_from_dict(x) for x in raw.get("entries") or [] if isinstance(x, dict)]
            name = str(raw.get("char_name") or "")
        nxt = max([int(e.get("id") or 0) for e in ents] or [0]) + 1
        for e in ents:
            if not e.get("id"):
                e["id"] = nxt
                nxt += 1
        return ents[:MAX_ENTRIES], nxt, name

    def save(self) -> None:
        with self._lock:
            data = {"format": "self_block_lore", "version": 1, "char_name": self.char_name,
                    "说明": "每条：keys 关键词、secondary 第二组（logic：任一/全部/都没有/不全有）、content 内容、"
                            "constant 常驻、enabled 开关、priority 预算不够时越小越先丢、sticky 命中后再留几轮（-1 用默认）",
                    "entries": self.entries}
            txt = json.dumps(data, ensure_ascii=False, indent=1)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.parent / f"{self.path.name}.{threading.get_ident()}.tmp"
        tmp.write_text(txt, encoding="utf-8")
        os.replace(str(tmp), str(self.path))
        try:
            st = self.path.stat()
            self._sig = (st.st_mtime, st.st_size)
        except OSError:
            pass

    # ---- 增删改
    def add(self, e: Dict[str, Any]) -> Optional[int]:
        if not e.get("content") or (not e.get("keys") and not e.get("constant")):
            return None
        with self._lock:
            for x in self.entries:
                if x.get("content") == e["content"]:
                    return None
            if len(self.entries) >= MAX_ENTRIES:
                return None
            e = dict(e, id=self.next_id)
            self.next_id += 1
            self.entries.append(e)
            return e["id"]

    def get(self, i: int) -> Optional[Dict[str, Any]]:
        return next((x for x in self.entries if int(x.get("id") or 0) == int(i)), None)

    def remove(self, i: int) -> bool:
        with self._lock:
            n = len(self.entries)
            self.entries = [x for x in self.entries if int(x.get("id") or 0) != int(i)]
            return len(self.entries) != n

    def set(self, i: int, **kw) -> bool:
        with self._lock:
            e = self.get(i)
            if e is None:
                return False
            for k, v in kw.items():
                if k == "keys":
                    e["keys"] = _clean_keys(v)
                elif k == "content":
                    e["content"] = str(v or "").strip()[:MAX_CONTENT]
                else:
                    e[k] = v
            return True

    def merge(self, ents: Iterable[Dict[str, Any]]) -> Tuple[int, int]:
        """导入一批。返回 (新加的, 跳过的)。"""
        added = skipped = 0
        for e in ents:
            if self.add(e):
                added += 1
            else:
                skipped += 1
        return added, skipped

    # ---- 每轮
    def constant_entries(self) -> List[Dict[str, Any]]:
        return sorted([e for e in self.entries if e.get("enabled", True) and e.get("constant")],
                      key=lambda e: (int(e.get("order") or 100), int(e.get("id") or 0)))

    def match(self, text: str, ctx: Optional[List[str]] = None, sticky_state: Optional[Dict[int, int]] = None,
              rng: Optional[random.Random] = None, recursive: bool = True
              ) -> List[Tuple[Dict[str, Any], str]]:
        """这一轮该放哪些（不含常驻）。sticky_state：{id: 还留几轮}，会被改（预览时传副本）。
        返回 [(设定, 为什么)]，为什么 = 命中的关键词 / 「余温」/ 「跟着 #3」。"""
        rng = rng or random
        scan = "\n".join(list(ctx or [])[-self.scan_depth:] + [text or ""]) if self.scan_depth else (text or "")
        scan = scan[-SCAN_CHARS:]
        live = [e for e in self.entries if e.get("enabled", True) and not e.get("constant")]
        got: Dict[int, Tuple[Dict[str, Any], str]] = {}
        for e in live:
            k = entry_hit(e, scan)
            if k is None:
                continue
            p = int(e.get("probability", 100) if e.get("probability") is not None else 100)
            if p < 100 and rng.random() * 100 >= p:
                continue
            got[int(e["id"])] = (e, k)
        if recursive and got:
            extra = "\n".join(e.get("content") or "" for e, _ in got.values())[:SCAN_CHARS]
            for e in live:
                i = int(e["id"])
                if i in got:
                    continue
                k = entry_hit(e, extra)
                if k is not None:
                    src = next((g["id"] for g, _ in got.values() if entry_hit(e, g.get("content") or "")), "")
                    got[i] = (e, f"跟着 #{src}" if src else k)
        if sticky_state is not None:
            for i, (e, why) in got.items():
                if why.startswith("跟着"):
                    continue            # 递归带进来的不留余温，免得越滚越多
                s = int(e.get("sticky", -1))
                s = self.default_sticky if s < 0 else s
                if s > 0:
                    sticky_state[i] = s
            for i in list(sticky_state):
                if i in got:
                    continue
                e = self.get(i)
                left = int(sticky_state.get(i) or 0)
                if e is None or not e.get("enabled", True) or left <= 0:
                    sticky_state.pop(i, None)
                    continue
                got[i] = (e, "余温")
                sticky_state[i] = left - 1
                if sticky_state[i] <= 0:
                    sticky_state.pop(i, None)
        return sorted(got.values(), key=lambda r: (int(r[0].get("order") or 100), int(r[0]["id"])))


def render(entries: List[Dict[str, Any]], budget: int, char: str = "", user: str = "他",
           head: str = "【我知道的设定】") -> Tuple[str, int, int]:
    """拼成一块，超预算先丢 priority 小的（同样的丢后面的）。返回 (文本, 留下几条, 丢了几条)。"""
    its = [e for e in entries if (e.get("content") or "").strip()]

    def _txt(xs):
        if not xs:
            return ""
        body = "\n".join("· " + macros(x["content"], char, user).strip() for x in xs)
        return head + "\n" + body

    out = _txt(its)
    cut = 0
    while its and budget > 0 and len(out) > budget:
        worst = min(range(len(its)), key=lambda i: (int(its[i].get("priority") or 10), -i))
        its.pop(worst)
        cut += 1
        out = _txt(its)
    return out, len(its), cut


# ─────────────────────────────── 导入：SillyTavern 世界书 / 角色卡里的设定书
def _from_st_world(raw: Dict[str, Any]) -> List[Dict[str, Any]]:
    ents = raw.get("entries")
    vals = list(ents.values()) if isinstance(ents, dict) else list(ents or [])
    out = []
    for x in vals:
        if not isinstance(x, dict):
            continue
        keys = x.get("key") if "key" in x else x.get("keys")
        sec = x.get("keysecondary") if "keysecondary" in x else x.get("secondary_keys")
        logic = x.get("selectiveLogic")
        if isinstance(logic, (int, float)):
            logic = _ST_LOGIC.get(int(logic), "任一")
        elif not isinstance(logic, str) or logic not in LOGICS:
            logic = "任一"
        if x.get("selective") is False:
            sec = []
        enabled = not bool(x.get("disable")) if "disable" in x else bool(x.get("enabled", True))
        prob = x.get("probability")
        if x.get("useProbability") is False:
            prob = 100
        ext = x.get("extensions") if isinstance(x.get("extensions"), dict) else {}
        sticky = x.get("sticky", ext.get("sticky"))
        out.append(new_entry(
            keys, x.get("content") or "",
            secondary=sec or [], logic=logic, constant=bool(x.get("constant")), enabled=enabled,
            order=int(x.get("order", x.get("insertion_order", 100)) or 100),
            priority=int(x.get("priority", 10) or 10),
            sticky=int(sticky) if isinstance(sticky, (int, float)) and sticky else -1,
            probability=int(prob) if isinstance(prob, (int, float)) else 100,
            case_sensitive=bool(x.get("caseSensitive", x.get("case_sensitive")) or False),
            comment=x.get("comment") or x.get("name") or "",
            source="世界书"))
    return [e for e in out if e["content"] and (e["keys"] or e["constant"])]


def from_any(raw: Any) -> List[Dict[str, Any]]:
    """认得：SillyTavern 世界书导出（entries 是字典）、角色卡里的 character_book、整张角色卡、本插件的 lore.json。"""
    if not isinstance(raw, dict):
        return []
    if raw.get("format") == "self_block_lore":
        return [dict(_entry_from_dict(x), id=0) for x in raw.get("entries") or [] if isinstance(x, dict)]
    card = normalize_card(raw)
    if card and isinstance(card.get("character_book"), dict):
        return _from_st_world(card["character_book"])
    if "entries" in raw:
        return _from_st_world(raw)
    return []


# ─────────────────────────────── 角色卡
PNG_SIG = b"\x89PNG\r\n\x1a\n"


def png_text_chunks(data: bytes) -> Dict[str, str]:
    """PNG 里的 tEXt / zTXt / iTXt 文字块：{关键字: 文本}。"""
    out: Dict[str, str] = {}
    if not data.startswith(PNG_SIG):
        return out
    pos = 8
    n = len(data)
    while pos + 8 <= n:
        ln, typ = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + ln]
        pos += 12 + ln
        try:
            if typ == b"tEXt":
                k, _, v = body.partition(b"\x00")
                out[k.decode("latin-1")] = v.decode("latin-1")
            elif typ == b"zTXt":
                k, _, rest = body.partition(b"\x00")
                out[k.decode("latin-1")] = zlib.decompress(rest[1:]).decode("latin-1")
            elif typ == b"iTXt":
                k, _, rest = body.partition(b"\x00")
                comp, rest = rest[0], rest[2:]
                _lang, _, rest = rest.partition(b"\x00")
                _tr, _, txt = rest.partition(b"\x00")
                out[k.decode("latin-1")] = (zlib.decompress(txt) if comp else txt).decode("utf-8", "replace")
            elif typ == b"IEND":
                break
        except Exception:
            continue
    return out


def _b64json(s: str) -> Optional[Dict[str, Any]]:
    try:
        s = s.strip()
        return json.loads(base64.b64decode(s + "=" * (-len(s) % 4)).decode("utf-8"))
    except Exception:
        try:
            return json.loads(s)
        except Exception:
            return None


def read_card(data: bytes) -> Optional[Dict[str, Any]]:
    """PNG（ccv3 优先，其次 chara）或 json → 卡的原始对象。认不出返回 None。"""
    if data.startswith(PNG_SIG):
        ch = png_text_chunks(data)
        for k in ("ccv3", "chara"):
            for kk, v in ch.items():
                if kk.lower() == k:
                    obj = _b64json(v)
                    if isinstance(obj, dict):
                        return obj
        return None
    try:
        obj = json.loads(data.decode("utf-8-sig"))
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


_CARD_FIELDS = ("name", "description", "personality", "scenario", "first_mes", "mes_example", "system_prompt",
                "post_history_instructions", "creator_notes", "alternate_greetings", "character_book", "tags",
                "creator", "character_version")


def normalize_card(raw: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """V1 / V2 / V3 → 统一的字段。不像角色卡返回 None。"""
    if not isinstance(raw, dict):
        return None
    src = raw.get("data") if isinstance(raw.get("data"), dict) and str(raw.get("spec", "")).startswith("chara_card") \
        else raw
    # 很老的格式
    if "char_name" in src and "name" not in src:
        src = {"name": src.get("char_name"), "description": src.get("char_persona", ""),
               "scenario": src.get("world_scenario", ""), "first_mes": src.get("char_greeting", ""),
               "mes_example": src.get("example_dialogue", ""), "personality": ""}
    if not src.get("name") or not any(src.get(k) for k in ("description", "personality", "first_mes", "scenario")):
        return None
    card = {k: src.get(k) for k in _CARD_FIELDS}
    for k in ("name", "description", "personality", "scenario", "first_mes", "mes_example", "system_prompt",
              "post_history_instructions", "creator_notes", "creator", "character_version"):
        card[k] = str(card.get(k) or "").replace("\r\n", "\n").strip()
    # v5.15 角色卡 V2 的 {{original}}：SillyTavern 里表示「这里放用户自己原来的系统提示 / 尾部指令」。
    # 插件没有那份原来的，就去掉占位符（不然会把「{{original}}」原样写进人设）
    for k in ("system_prompt", "post_history_instructions"):
        card[k] = re.sub(r"\{\{\s*original\s*\}\}", "", card[k], flags=re.I).strip()
    # v5.15 extensions.depth_prompt（SillyTavern 的 Character's Note：按 depth 插在聊天记录里、靠近结尾）。
    # 插件没有「插到第几条消息之前」，最接近的是结尾提醒：没有 post_history_instructions 时用它
    ext = src.get("extensions") if isinstance(src.get("extensions"), dict) else {}
    dp = ext.get("depth_prompt") if isinstance(ext.get("depth_prompt"), dict) else {}
    card["depth_prompt"] = str(dp.get("prompt") or "").replace("\r\n", "\n").strip()
    if not card["post_history_instructions"] and card["depth_prompt"]:
        card["post_history_instructions"] = card["depth_prompt"]
    card["alternate_greetings"] = [str(x) for x in (card.get("alternate_greetings") or []) if str(x).strip()]
    card["tags"] = [str(x) for x in (card.get("tags") or [])][:20]
    card["spec"] = str(raw.get("spec") or "v1")
    return card


def _examples(mes_example: str, char: str, user: str, limit: int = 600) -> str:
    t = re.sub(r"<START>\s*", "\n", mes_example or "", flags=re.I)
    t = re.sub(r"\{\{\s*user\s*\}\}\s*[:：]\s*", f"{user}：", t, flags=re.I)
    t = re.sub(r"\{\{\s*char\s*\}\}\s*[:：]\s*", "我：", t, flags=re.I)
    t = macros(t, char, user)
    lines = [l.strip() for l in t.split("\n") if l.strip()]
    out, n = [], 0
    for l in lines:
        if n + len(l) > limit:
            break
        out.append(l)
        n += len(l) + 1
    return "\n".join(out)


def card_to_self(card: Dict[str, Any], user: str = "他", day: Optional[str] = None) -> str:
    """一份 self.md 草稿。最要紧的放前面（self.md 超过 max_chars 的部分不会每轮注入）。"""
    name = card["name"]
    m = lambda s: macros(s, name, user).strip()   # noqa: E731
    parts = [f"我是{name}。"]
    if card.get("personality"):
        parts.append("我的性格：" + m(card["personality"]))
    if card.get("description"):
        parts.append(m(card["description"]))
    if card.get("scenario"):
        parts.append("我们现在的处境：" + m(card["scenario"]))
    if card.get("system_prompt"):
        parts.append("（角色卡作者写的要求）" + m(card["system_prompt"]))
    if card.get("post_history_instructions"):
        parts.append("（角色卡作者写的，每轮都要记得）" + m(card["post_history_instructions"]))
    ex = _examples(card.get("mes_example") or "", name, user)
    if ex:
        parts.append("我说话大概是这样的：\n" + ex)
    if card.get("first_mes"):
        parts.append("第一次见面时我会这样开口：" + m(card["first_mes"])[:300])
    return "\n\n".join(parts) + "\n"


def card_warnings(card: Dict[str, Any], looks_like_instruction=None) -> List[str]:
    """导入前提醒：哪些字段很长、哪些像越狱指令。"""
    w = []
    total = sum(len(card.get(k) or "") for k in ("description", "personality", "scenario", "mes_example"))
    if total > 1500:
        w.append(f"卡的正文有 {total} 字，self.md 默认每轮只放前 300 字（max_chars），要的话把它调大")
    if card.get("system_prompt"):
        w.append("卡里带了 system_prompt，已经放进草稿，记得看一眼是不是你想要的")
    if looks_like_instruction:
        for k in ("description", "system_prompt", "post_history_instructions"):
            if card.get(k) and looks_like_instruction(card[k]):
                w.append(f"「{k}」里有像在给模型下指令的话（比如让它忽略设定），看一眼再用")
    return w
