"""所有聊天指令的实现（/记忆 /心情 /约定 /图谱 /人物 /预览 /对比 /自我块 /自检 …）。注册留在 main.py 的插件类上，这里只有实现。

v5.5 由这些文件合成（按顺序）：cmd_memory.py、cmd_heart.py、cmd_misc.py、cmd_eval.py、cmd_guide.py、selfcheck.py
"""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from typing import Any, Optional

try:
    from .common import (KIND_ALIAS, KIND_NAME, _default_importance, _strip_cmd, logger,
                         CADENCE_FULL_EVERY, MAX_FILE_BYTES, VERSION, JOURNAL)
    from .store import (EMOTIONS, health_score, parse_due, phase_of, is_night, looks_like_instruction)
    from . import heart as heartmod
    from . import style as stylemod
    from .textutil import guess_kind
except ImportError:  # pragma: no cover
    from common import (KIND_ALIAS, KIND_NAME, _default_importance, _strip_cmd, logger,
                        CADENCE_FULL_EVERY, MAX_FILE_BYTES, VERSION, JOURNAL)  # type: ignore
    from store import (EMOTIONS, health_score, parse_due, phase_of, is_night, looks_like_instruction)  # type: ignore
    import heart as heartmod  # type: ignore
    import style as stylemod  # type: ignore
    from textutil import guess_kind  # type: ignore


# ══════════════════════════════════════════════════════════════ /记忆 指令。（v5.4 及以前是 cmd_memory.py）
#
# 手机友好：每条回复都是竖屏短行；慢活（体检、瘦身、重建索引）走 cmd 车道，不挡回话。

async def memory(self, event):
    if not (self.memory_enabled and self.store):
        yield event.plain_result("记忆层关了（配置里 memory_enabled）。")
        return
    arg = _strip_cmd(getattr(event, "message_str", ""), ("记忆",))
    parts = arg.split(maxsplit=1)
    sub = parts[0] if parts else ""
    rest = parts[1] if len(parts) > 1 else ""
    owner = self._owner(event)
    mood = await self._mood_of(owner)

    if sub in ("记", "删", "改", "取代", "恢复", "标签", "置顶", "收藏", "导入", "隐藏", "显示", "合并", "可信",
               "误记", "锁", "有效期", "权重", "批量", "提取", "反思", "瘦身", "重建索引", "补向量", "撤销整理",
               "撤销", "补图谱") and self._is_guest(event):
        yield event.plain_result("访客只读：可以查、看，不能记/改/删。")
        return

    _deny = self._private_denied(event)
    if _deny:
        yield event.plain_result(_deny + "\n想删掉插件存的你自己的数据：/忘掉我")
        return

    # v5.17.2.4 提取、反思也花模型额度：多人模式下普通群员能刷，挤掉主人的后台整理
    if sub in ("导入", "瘦身", "重建索引", "补向量", "评测", "补图谱", "提取", "反思") and not self._is_admin(event):
        yield event.plain_result("这个只有管理员能用（会动整个库，或者要花模型额度）。")
        return

    if not sub:
        yield event.plain_result(
            "/记忆 记 <内容> · 记一条\n"
            "/记忆 查 <词> · 找\n"
            "/记忆 翻 · 一页页看\n"
            "/记忆 删 <编号> · 改 <编号> <新说法>\n"
            "/记忆 体检 · 看看库的状态\n"
            "更多：/记忆 帮助（还有分组的三十来个，平时用不到）")
        return

    if sub == "帮助":
        groups = {
            "记": "记 [事|实|好|忌|性|称|口|惯] <内容> [也叫：别的说法]\n批量 <多行，一行一条>\n改 <id> <新> · 删 <id>\n取代 <旧id> <新说法> · 合并 <留> <并>",
            "找": "查 <词>（\"精确\" -排除 #标签）\n看 [条数] · 翻 [页] · 详情 <id>\n年表 [标签] · 关系 <id> · 搜过\n原话 [词]（聊过的原话，只查不注入）",
            "管": "隐藏/显示 <id> · 锁 <id> · 误记 <id>\n有效期 <id> <3天|11月30日|永久>\n权重 <id> <0~1> · 可信 <id> <亲口|推测|转述>\n标签 <id> <a,b> · 置顶/收藏 <id>\n回收站 · 恢复 <id> · 溯 <id>",
            "脑": "提取（立刻整理最近对话）\n补图谱（旧记忆补进图谱）· 补图谱 停 · 补图谱 重扫\n反思 · 认识（看归纳出的体会）\n实体（人/物列表）· /图谱 <名字>",
            "养": "体检 · 补向量 · 重建索引 · 瘦身 · 评测\n周报 · 月报 · 统计 · 导出 · 导入 <路径>",
        }
        pick = rest.strip()
        if pick in groups:
            yield event.plain_result(f"/记忆 · {pick}\n" + groups[pick])
        else:
            yield event.plain_result(
                "/记忆 帮助 <组>，组有：\n记｜找｜管｜脑｜养\n"
                "其他：/人物 /图谱 /同义 /别名 /安静 /约定 /心情 /预览 /对比\n"
                "不知道从哪开始：/自我块")
        return

    if sub == "记":
        w = rest.split(maxsplit=1)
        kind, txt = "", rest
        if len(w) == 2 and w[0] in KIND_ALIAS:
            kind, txt = KIND_ALIAS[w[0]], w[1]
        if not txt.strip():
            yield event.plain_result("记什么？/记忆 记 <内容>")
            return
        # v5.9.1：「/记忆 记 他在减肥 也叫：体重、瘦了、轻了」——后半截是他以后可能换的说法（钩子词）
        hooks = ""
        mh = re.search(r"\s*(?:也叫|别的说法|钩子)[：:]\s*(.+)$", txt)
        if mh:
            hooks, txt = mh.group(1), txt[:mh.start()].strip()
            if not txt:
                yield event.plain_result("记什么？/记忆 记 <内容> 也叫：<别的说法>")
                return
        if not kind:
            kind = guess_kind(txt)      # v5.10：没写类别就按句子猜（以前一律是「经历」）
        vec = await self._embed(txt)
        imp = _default_importance(kind)
        v = mood.get("valence")
        mid = await self.rt.cmd.run(
            self.store.add, txt, owner, kind, imp, "",
            ("positive" if (v or 0) > 0.15 else "negative" if (v or 0) < -0.15 else None),
            v, mood.get("arousal"), vec,
            self.emb_model if vec else "", "manual")
        if not mid:
            yield event.plain_result("内容不能为空，没记。")
            return
        await self.rt.cmd.run(self.store.set_confidence, mid, owner, "亲口")
        msg = [f"记下了 #{mid}（{phase_of(imp)}）"]
        if hooks:
            await self.rt.cmd.run(self.store.set_hooks, mid, hooks, owner, True)
            got = (await self.rt.cmd.run(self.store.get, mid) or {}).get("hooks") or ""
            if got:
                msg.append("他以后说「" + "」「".join(got.split(",")[:5]) + "」也会想起这条")
        msg += await self._write_hints(txt, owner, mid)
        yield event.plain_result("\n".join(msg))

    elif sub == "删":
        try:
            mid = int(rest.lstrip("#").split()[0])
        except (ValueError, IndexError):
            yield event.plain_result("删哪条？给数字 id，比如 /记忆 删 12")
            return
        ok = await self.rt.cmd.run(self.store.delete, mid, owner)
        yield event.plain_result(f"删掉了 #{mid}。" if ok else f"没有 #{mid}（或不是你的）。")

    elif sub == "改":
        w = rest.split(maxsplit=1)
        if len(w) < 2:
            yield event.plain_result("写法：/记忆 改 <id> <新内容>")
            return
        try:
            mid = int(w[0].lstrip("#"))
        except ValueError:
            yield event.plain_result("给数字 id，比如 /记忆 改 12 新内容")
            return
        new_txt = w[1].strip()
        if not new_txt:
            yield event.plain_result("新内容不能为空。")
            return
        vec = await self._embed(new_txt)
        ok = await self.rt.cmd.run(
            self.store.update_text, mid, owner, new_txt,
            vec, self.emb_model if vec else "")
        yield event.plain_result(f"改好了 #{mid}。" if ok else f"没有 #{mid}（或不是你的）。")

    elif sub == "查":
        if not rest.strip():
            yield event.plain_result("查什么？")
            return
        q = await self.rt.cmd.run(self.store.alias_expand, rest, owner)
        syn = await self.rt.cmd.run(self.store.synonym_expand, q, owner)
        qv = await self._embed(q)
        hits = await self.rt.cmd.run(
            lambda: self.store.search(q, owner, 8, qv, mood.get("valence"),
                                      extra_queries=syn))
        await self.rt.cmd.run(self.store.log_search, owner, rest, len(hits))
        if not hits:
            sug = await self.rt.cmd.run(self.store.suggest, rest, owner)
            tip = ("\n试试：" + "、".join(sug)) if sug else "\n换个短一点的词，或者 /记忆 年表 翻翻。"
            yield event.plain_result(f"没找到跟「{rest}」有关的。{tip}")
            return
        out = [f"#{h['id']} [{h['_phase']}·{h['_conf']}] {h['text'][:40]}"
               f"（{h['_age_days']:.0f}天前）" for h in hits]
        await self.rt.cmd.run(self.store.touch, [h["id"] for h in hits], self.freeze_below)
        yield event.plain_result("\n".join(out))

    elif sub == "原话":
        # v5.17.2 原话存档：按字面和按意思找聊过的原话（只查，不放进她的提示词）
        if not self.archive_enabled:
            yield event.plain_result("原话存档关着（配置 archive_enabled）。")
            return
        q = rest.strip()
        if not q:
            st = await self.rt.cmd.run(self.store.seg_stats, owner)
            if not st["n"]:
                yield event.plain_result("还没有存下的原话。聊几句就有了。")
                return
            since = time.strftime("%Y-%m-%d", time.localtime(st["since"])) if st["since"] else "?"
            yield event.plain_result(f"🗂 原话存档：{st['n']} 段（{st['chars'] // 1000} 千字），从 {since} 起\n"
                                     f"有摘要 {st['sum']} · 有向量 {st['vec']} · 记忆挂回原话 {st['linked']} 条\n"
                                     "找：/记忆 原话 <词>（可以带「上周」「11月20日」）")
            return
        qv = await self._embed(q)
        segs = await self.rt.cmd.run(self.store.seg_search, q, owner, qv, 4, self.emb_model if qv else "")
        if not segs:
            yield event.plain_result(f"原话里没翻到「{q}」。换个短一点的词试试。")
            return
        lines = []
        for s in segs:
            ts = time.strftime("%m-%d %H:%M", time.localtime(float(s["start_at"])))
            head = f"#段{s['id']} {ts}（{s['n']} 句）" + (f" {s['summary'][:50]}" if s.get("summary") else "")
            lines.append(head + "\n  " + self.store.seg_excerpt(s, q, 140).replace("\n", "\n  "))
        yield event.plain_result("\n".join(lines))

    elif sub == "看":
        try:
            n = int(rest) if rest else 10
        except ValueError:
            n = 10
        rows = await self.rt.cmd.run(self.store.list_by, owner, "", n)
        if not rows:
            yield event.plain_result("还没有记忆。")
            return
        yield event.plain_result("\n".join(
            f"#{r['id']} [{r['_phase']}] {r['text'][:60]}" for r in rows))

    elif sub == "统计":
        st = await self.rt.cmd.run(self.store.stats, owner)
        lines = [f"共 {st['total']} 条"]
        for ph, n in st["by_phase"].items():
            lines.append(f"  {ph}：{n}")
        yield event.plain_result("\n".join(lines))

    elif sub == "取代":
        w = rest.split(maxsplit=1)
        if len(w) < 2:
            yield event.plain_result("写法：/记忆 取代 <旧id> <新说法>")
            return
        try:
            old_id = int(w[0].lstrip("#"))
        except ValueError:
            yield event.plain_result("给数字 id，比如 /记忆 取代 12 我戒了咖啡")
            return
        new_txt = w[1].strip()
        vec = await self._embed(new_txt)
        new_id = await self.rt.cmd.run(
            self.store.add, new_txt, owner, "semantic", 0.5, "",
            None, None, None, vec, self.emb_model if vec else "", "supersede")
        if not new_id:
            yield event.plain_result("新说法不能为空。")
            return
        ok = await self.rt.cmd.run(self.store.supersede, old_id, new_id, owner)
        if ok:
            yield event.plain_result(
                f"新说法 #{new_id} 记下了，旧说法 #{old_id} 标记失效（不删除）。\n"
                f"/记忆 溯 {new_id} 可回溯。")
        else:
            yield event.plain_result(f"新说法 #{new_id} 记下了，但 #{old_id} 不存在或已失效。")

    elif sub == "溯":
        try:
            mid = int(rest.lstrip("#").split()[0])
        except (ValueError, IndexError):
            yield event.plain_result("溯哪条？给数字 id，比如 /记忆 溯 12")
            return
        mem = await self.rt.cmd.run(self.store.get, mid)
        if not mem or mem.get("owner") != owner:          # v5.17.2.4 别人的记忆按编号也看不到
            yield event.plain_result(f"没有 #{mid}。")
            return
        revs = await self.rt.cmd.run(self.store.revisions, mid)
        hist = await self.rt.cmd.run(self.store.history, mid)
        lines = [f"#{mid}「{mem['text'][:50]}」"]
        for r in revs[:5]:
            ts = time.strftime("%m-%d %H:%M", time.localtime(r["ts"]))
            lines.append(f"  修订 {ts}：{r['old_text'][:30]} → {r['new_text'][:30]}")
        for h in hist[:5]:
            ts = (time.strftime("%m-%d %H:%M", time.localtime(h["invalid_at"]))
                  if h.get("invalid_at") else "?")
            lines.append(f"  旧说法 #{h['id']}（{ts} 失效）：{h['text'][:40]}")
        if mem.get("seg_id"):
            seg = await self.rt.cmd.run(self.store.seg_get, int(mem["seg_id"]), owner)
            if seg:
                ts = time.strftime("%m-%d %H:%M", time.localtime(float(seg["start_at"])))
                lines.append(f"  出自 {ts} 那次聊天" + (f"（{seg['summary'][:40]}）" if seg.get("summary") else "") + "：")
                lines.append("    " + self.store.seg_excerpt(seg, mem.get("quote") or mem["text"], 160).replace("\n", "\n    "))
        elif mem.get("quote"):
            lines.append(f"  出处原话：{mem['quote'][:60]}")
        if not revs and not hist and not mem.get("seg_id") and not mem.get("quote"):
            lines.append("这条没有修订和取代记录。")
        yield event.plain_result("\n".join(lines))

    elif sub == "回收站":
        rows = await self.rt.cmd.run(self.store.trash, owner, 15)
        if not rows:
            yield event.plain_result("回收站是空的。")
            return
        out = [f"#{r['id']} {r['text'][:40]}" for r in rows]
        yield event.plain_result("回收站（/记忆 恢复 <id> 找回）：\n" + "\n".join(out))

    elif sub == "恢复":
        try:
            mid = int(rest.lstrip("#").split()[0])
        except (ValueError, IndexError):
            yield event.plain_result("恢复哪条？给数字 id")
            return
        ok = await self.rt.cmd.run(self.store.restore, mid, owner)
        yield event.plain_result(f"找回了 #{mid}。" if ok else f"#{mid} 不在回收站里。")

    elif sub == "标签":
        w = rest.split(maxsplit=1)
        if len(w) < 2:
            yield event.plain_result("写法：/记忆 标签 <id> <标签1,标签2>")
            return
        try:
            mid = int(w[0].lstrip("#"))
        except ValueError:
            yield event.plain_result("给数字 id")
            return
        ok = await self.rt.cmd.run(self.store.set_tags, mid, owner, w[1])
        yield event.plain_result(f"#{mid} 标签改好了。" if ok else f"没有 #{mid}。")

    elif sub in ("置顶", "收藏"):
        try:
            mid = int(rest.lstrip("#").split()[0])
        except (ValueError, IndexError):
            yield event.plain_result(f"写法：/记忆 {sub} <id>（再发一次取消）")
            return
        mem = await self.rt.cmd.run(self.store.get, mid)
        if not mem or mem.get("owner") != owner:
            yield event.plain_result(f"没有 #{mid}。")
            return
        col = "pinned" if sub == "置顶" else "favorite"
        on = not bool(mem.get(col))
        fn = self.store.set_pinned if sub == "置顶" else self.store.set_favorite
        ok_ = await self.rt.cmd.run(fn, mid, owner, on)
        if ok_ is False:
            yield event.plain_result(f"#{mid} 没改成（锁住了或者不是你的）。")
            return
        yield event.plain_result(f"#{mid} 已{sub}。" if on else f"#{mid} 取消{sub}了。")

    elif sub == "导出":
        data = await self.rt.cmd.run(self.store.export_all, owner)
        fp = self._data_dir / f"memory_export_{time.strftime('%Y%m%d_%H%M%S')}.json"

        def _write_export():
            fp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            # v5.17.2.5 只留最近 10 份（以前每次都多一份明文，多人模式下能把手机存储刷满）
            for old in sorted(self._data_dir.glob("memory_export_*.json"))[:-10]:
                try:
                    old.unlink()
                except OSError:
                    pass
        await self.rt.cmd.run(_write_export)
        yield event.plain_result(
            f"导出完成：记忆 {len(data['memories'])} · 心情 {len(data['emotions'])}"
            f" · 约定 {len(data['promises'])} · 别名 {len(data['aliases'])}"
            f" · 纪念日 {len(data.get('days') or [])} · 她说过的 {len(data.get('self_facts') or [])}\n{fp}")

    elif sub == "导入":
        # v4.6：只认数据目录里的文件（导出、backups），不接受任意路径——不然能拿聊天去读服务器上的文件
        name = Path(rest.strip()).name
        fp = None
        for d in (self._data_dir, self._data_dir / "backups"):
            c = d / name
            if name and c.is_file():
                fp = c
                break
        if fp is None:
            have = sorted(p.name for p in self._data_dir.glob("memory_export_*.json"))[-3:]
            yield event.plain_result("找不到这个文件。只能导入数据目录里的 json（/记忆 导出 生成的）。\n"
                                     "写法：/记忆 导入 <文件名>" + (("\n最近的：" + "、".join(have)) if have else ""))
            return
        try:
            # v5.17.2.5 读文件放到指令车道（导出文件可能很大，别卡住事件循环）
            data = json.loads(await self.rt.cmd.run(fp.read_text, encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("不是导出文件")
        except Exception:
            yield event.plain_result("读不了这个文件：不是 /记忆 导出 生成的 json。")
            return
        counts = await self.rt.cmd.run(self.store.import_all, data, owner)
        self._days_cache.pop(owner, None)                       # v5.9：导入了纪念日 / 她说过的，内存里的副本换新
        if counts.get("self_facts"):
            self._self_facts = type(self._self_facts)(await self.rt.cmd.run(self.store.state_get, "self_facts", ""))
        yield event.plain_result(
            f"导入完成：记忆 {counts['memories']} · 心情 {counts['emotions']}"
            f" · 约定 {counts['promises']} · 别名 {counts['aliases']}"
            f" · 纪念日 {counts.get('days', 0)} · 她说过的 {counts.get('self_facts', 0)}（重复的已跳过）")

    elif sub == "周报":
        stt = await self.rt.cmd.run(self.store.weekly_stats, owner, 7)
        score = health_score(stt)
        lines = [f"🫧 记忆周报（近7天）｜健康分 {score}",
                 f"新增 {stt['new']} · 被想起 {stt['recalled']} · 总量 {stt['total']}",
                 f"心情 {stt['moods']} 条 · 约定完成 {stt['promises_done']} · 未了 {stt['promises_open']}"]
        for ph, n in stt["by_phase"].items():
            lines.append(f"  {ph}：{n}")
        if stt["top"]:
            lines.append("高频回访：" + "、".join(
                f"#{r['id']}({r['access_count']}次)" for r in stt["top"][:3]))
        if stt["sunk"]:
            lines.append("沉底清单：" + "、".join(
                f"#{r['id']} {r['text'][:15]}" for r in stt["sunk"][:3]))
        yield event.plain_result("\n".join(lines))

    elif sub in ("隐藏", "显示"):
        try:
            mid = int(rest.lstrip("#").split()[0])
        except (ValueError, IndexError):
            yield event.plain_result(f"写法：/记忆 {sub} <id>")
            return
        ok = await self.rt.cmd.run(self.store.set_hidden, mid, owner, sub == "隐藏")
        if not ok:
            yield event.plain_result(f"没有 #{mid}。")
        elif sub == "隐藏":
            yield event.plain_result(f"#{mid} 藏起来了：不注入、不被翻到。/记忆 显示 {mid} 放回来。")
        else:
            yield event.plain_result(f"#{mid} 放回来了。")

    elif sub == "隐藏列表":
        rows = await self.rt.cmd.run(self.store.hidden_list, owner, 20)
        yield event.plain_result(
            ("藏起来的：\n" + "\n".join(f"#{r['id']} {r['text'][:30]}" for r in rows))
            if rows else "没有藏起来的记忆。")

    elif sub == "合并":
        w = rest.split(maxsplit=2)
        try:
            keep, drop = int(w[0].lstrip("#")), int(w[1].lstrip("#"))
        except (ValueError, IndexError):
            yield event.plain_result("写法：/记忆 合并 <留下的id> <并进去的id> [新说法]")
            return
        ok = await self.rt.cmd.run(
            self.store.merge, keep, drop, owner, w[2] if len(w) > 2 else "")
        if ok:
            mem = await self.rt.cmd.run(self.store.get, keep)
            yield event.plain_result(f"合好了 → #{keep}「{mem['text'][:40]}」\n#{drop} 进了回收站。")
        else:
            yield event.plain_result("合并不了：id 不存在、不是你的，或者两个一样。")

    elif sub == "关系":
        try:
            mid = int(rest.lstrip("#").split()[0])
        except (ValueError, IndexError):
            yield event.plain_result("写法：/记忆 关系 <id>")
            return
        mem = await self.rt.cmd.run(self.store.get, mid)
        if not mem or mem["owner"] != owner:
            yield event.plain_result(f"没有 #{mid}。")
            return
        rel = await self.rt.cmd.run(self.store.related, mid, owner, 6)
        lines = [f"🕸 #{mid}「{mem['text'][:24]}」"]
        if not rel:
            lines.append("  （还没有连着的）")
        for r in rel:
            lines.append(f"  └ #{r['id']} {r['text'][:18]}\n     {r['_why']}")
        yield event.plain_result("\n".join(lines))

    elif sub == "年表":
        tag = rest.strip()
        rows = await self.rt.cmd.run(self.store.timeline, owner, tag, "", 40)
        if not rows:
            yield event.plain_result("没有可排的记忆。" + (f"（标签：{tag}）" if tag else ""))
            return
        lines = [f"📜 年表{('·' + tag) if tag else ''}（{len(rows)} 条）"]
        last = ""
        for r in rows:
            mon = time.strftime("%Y-%m", time.localtime(r["t"]))
            if mon != last:
                lines.append(f"— {mon} —")
                last = mon
            lines.append(time.strftime("%d日 ", time.localtime(r["t"])) + r["text"][:26])
        yield event.plain_result("\n".join(lines))

    elif sub == "月报":
        stt = await self.rt.cmd.run(self.store.monthly_stats, owner)
        score = health_score(stt)
        lines = [f"🫧 记忆月报（近30天）",
                 f"健康分 {score}",
                 f"新增 {stt['new']} · 想起 {stt['recalled']}",
                 f"总量 {stt['total']}",
                 f"心情记了 {stt['mood_days']} 天"
                 + (f" · 平均 {stt['mood_avg']:+.2f}" if stt["mood_avg"] is not None else ""),
                 f"约定 完成 {stt['promises_done']} · 未了 {stt['promises_open']}"]
        if stt["best_day"]:
            lines.append(f"最好的一天 {stt['best_day'][1]}（{stt['best_day'][2]}）")
        if stt["worst_day"] and stt["worst_day"] != stt["best_day"]:
            lines.append(f"最低的一天 {stt['worst_day'][1]}（{stt['worst_day'][2]}）")
        if stt["top_tags"]:
            lines.append("常聊：" + "、".join(f"{t}×{n}" for t, n in stt["top_tags"]))
        if stt["top"]:
            lines.append("常想起：" + "、".join(f"#{r['id']}" for r in stt["top"][:3]))
        yield event.plain_result("\n".join(lines))

    elif sub == "翻":
        try:
            pg = int(rest) if rest.strip() else 1
        except ValueError:
            pg = 1
        rows, pages = await self.rt.cmd.run(self.store.page, owner, pg, 8)
        if not rows:
            yield event.plain_result("还没有记忆。")
            return
        pg = max(1, min(pg, pages))
        lines = [f"📖 第 {pg}/{pages} 页"]
        for r in rows:
            flag = ("📌" if r["pinned"] else "") + ("🔒" if r["locked"] else "")
            lines.append(f"#{r['id']}{flag} {r['text'][:26]}")
        if pg < pages:
            lines.append(f"下一页：/记忆 翻 {pg + 1}")
        yield event.plain_result("\n".join(lines))

    elif sub == "详情":
        try:
            mid = int(rest.lstrip("#").split()[0])
        except (ValueError, IndexError):
            yield event.plain_result("写法：/记忆 详情 <id>")
            return
        d = await self.rt.cmd.run(self.store.detail, mid, owner)
        if not d:
            yield event.plain_result(f"没有 #{mid}。")
            return
        state = {"active": "在", "deleted": "回收站", "mistaken": "误记"}.get(d["status"], d["status"])
        if d.get("invalid_at"):
            state = "已失效"
        lines = [f"🔎 #{mid}（{KIND_NAME.get(d['kind'], d['kind'])}·{state}）",
                 d["text"][:120],
                 f"记得：{d['_phase']}（强度 {float(d['importance']):.2f}）",
                 f"重要：{float(d['weight'] if d['weight'] is not None else d['importance']):.2f}"
                 f" · 想起 {d['access_count']} 次",
                 f"{d['_age_days']:.0f} 天前记 · {d['_idle_days']:.0f} 天没想起",
                 f"来源：{d.get('source') or '?'} · 可信：{d.get('confidence') or '-'}"]
        flags = [x for x, on in (("置顶", d.get("pinned")), ("收藏", d.get("favorite")),
                                 ("隐藏", d.get("hidden")), ("锁", d.get("locked"))) if on]
        if flags:
            lines.append("标记：" + "、".join(flags))
        if d.get("tags"):
            lines.append("标签：" + d["tags"])
        if d.get("hooks"):
            lines.append("也叫：" + "、".join(d["hooks"].split(",")))
        if d.get("expires_at"):
            lines.append("到期：" + time.strftime("%m-%d %H:%M", time.localtime(d["expires_at"])))
        if d["_entities"]:
            lines.append("提到：" + "、".join(d["_entities"][:6]))
        for r in d["_relations"][:3]:
            lines.append(f"关系：{r['src']}—{r['rel']}→{r['dst']}" + ("（旧）" if r["invalid_at"] else ""))
        if d.get("evidence"):
            lines.append("依据：#" + " #".join(d["evidence"].split(",")))
        if d.get("quote"):
            lines.append(f"原话：「{d['quote'][:60]}」")
        if d.get("rolled_into"):
            lines.append(f"已归纳进 #{d['rolled_into']}（原文还在）")
        if d["_revisions"]:
            lines.append(f"改过 {d['_revisions']} 次 · /记忆 溯 {mid}")
        if not d["_has_vec"]:
            lines.append("（没有向量，/记忆 补向量）")
        yield event.plain_result("\n".join(lines))

    elif sub in ("误记", "锁"):
        try:
            mid = int(rest.lstrip("#").split()[0])
        except (ValueError, IndexError):
            yield event.plain_result(f"写法：/记忆 {sub} <id>")
            return
        if sub == "误记":
            ok = await self.rt.cmd.run(self.store.mark_mistaken, mid, owner)
            yield event.plain_result(
                f"#{mid} 标成误记，不会再被想起。记错了就 /记忆 恢复 {mid}" if ok
                else f"没有 #{mid}，或者它被锁住了。")
        else:
            d = await self.rt.cmd.run(self.store.get, mid)
            if not d or d["owner"] != owner:
                yield event.plain_result(f"没有 #{mid}。")
                return
            on = not bool(d.get("locked"))
            await self.rt.cmd.run(self.store.set_locked, mid, owner, on)
            yield event.plain_result(f"#{mid} 锁上了：不能改、删、合并，自动整理也碰不到。"
                                     if on else f"#{mid} 解锁了。")

    elif sub == "误记列表":
        rows = await self.rt.cmd.run(self.store.mistaken_list, owner, 15)
        yield event.plain_result(("误记的：\n" + "\n".join(f"#{r['id']} {r['text'][:30]}" for r in rows))
                                 if rows else "没有标成误记的。")

    elif sub == "有效期":
        w = rest.split(maxsplit=1)
        try:
            mid = int(w[0].lstrip("#"))
        except (ValueError, IndexError):
            yield event.plain_result("写法：/记忆 有效期 <id> <3天|明天|11月30日|永久>")
            return
        spec = w[1].strip() if len(w) > 1 else ""
        if spec in ("永久", "取消", "无"):
            ts = None
        else:
            mt = re.match(r"(\d+)\s*(天|小时|周)", spec)
            if mt:
                ts = time.time() + int(mt.group(1)) * {"天": 86400, "小时": 3600, "周": 604800}[mt.group(2)]
            else:
                ts = parse_due(spec)
            if not ts:
                yield event.plain_result("没看懂日期。/记忆 有效期 12 3天")
                return
        ok = await self.rt.cmd.run(self.store.set_expiry, mid, owner, ts)
        if not ok:
            yield event.plain_result(f"没有 #{mid}。")
        elif ts:
            yield event.plain_result(f"#{mid} 到 {time.strftime('%m-%d %H:%M', time.localtime(ts))} 自动失效（不删，可溯）。")
        else:
            yield event.plain_result(f"#{mid} 改成永久有效。")

    elif sub == "权重":
        w = rest.split()
        try:
            mid, val = int(w[0].lstrip("#")), float(w[1])
        except (ValueError, IndexError):
            yield event.plain_result("写法：/记忆 权重 <id> <0~1>（≥0.7 永不遗忘）")
            return
        ok = await self.rt.cmd.run(self.store.set_weight, mid, owner, val)
        yield event.plain_result(f"#{mid} 重要度 {max(0, min(1, val)):.2f}" +
                                 ("，以后不会忘了。" if val >= 0.7 else "。") if ok else f"没有 #{mid}。")

    elif sub == "批量":
        lines = [x for x in rest.splitlines() if x.strip()]
        if not lines:
            yield event.plain_result("写法：/记忆 批量\n第一条\n第二条\n…（一行一条，最多 50 行）")
            return
        ids = await self.rt.cmd.run(self.store.add_many, lines[:50], owner)
        yield event.plain_result(f"记下 {len(ids)} 条（重复的已合并）。没有向量的可以 /记忆 补向量。")

    elif sub == "搜过":
        rows = await self.rt.cmd.run(self.store.search_history, owner, 10)
        yield event.plain_result(("最近查过：\n" + "\n".join(
            f"{time.strftime('%m-%d %H:%M', time.localtime(r['ts']))} {r['q'][:16]}"
            + ("" if r["hits"] else "（没找到）") for r in rows)) if rows else "还没查过。")

    elif sub == "体检":
        h = await self.rt.cmd.run(self.store.health_check, owner)
        stale_ = (await self.rt.cmd.run(self.store.stale_vectors, owner, self.emb_model)) if self._emb_mode() else 0
        lines = ["🩺 记忆体检",
                 f"在用 {h['active']} · 失效 {h['invalid']}",
                 f"回收站 {h['deleted']} · 误记 {h['mistaken']} · 隐藏 {h['hidden']}",
                 f"实体 {h['entities']} · 关系 {h['relations']} · 体会 {h['reflections']}",
                 f"全文索引：{h['fts']}",
                 f"没向量：{h['no_vec']}" + ("（/记忆 补向量）" if h["no_vec"] else ""),
                 *([f"⚠ 旧模型的向量 {stale} 条：换过向量模型，它们暂时不参与按意思找（/记忆 补向量 会换成新的）"]
                   if (stale := stale_) else []),
                 f"库 {h['db_mb']} MB · 剩余空间 {h['disk_free_mb']} MB"]
        if h["dups"]:
            lines.append(f"⚠ 重复文本 {h['dups']} 组")
        if 0 <= h["disk_free_mb"] < 200:
            lines.append("⚠ 手机空间快满了，/记忆 瘦身")
        if h["db_mb"] > 50:
            lines.append("⚠ 库偏大，/记忆 瘦身 可以清回收站")
        if h["deleted"] > 50:
            lines.append("回收站积压，/记忆 瘦身")
        if self.archive_enabled:
            try:
                st_ = await self.rt.cmd.run(self.store.seg_stats, owner)
                fz_ = 0
                if self.freeze_below > 0:
                    fz_ = await self.rt.cmd.run(self.store.count_frozen, owner, self.freeze_below)
                lines.append(f"原话存档 {st_['n']} 段 · 记忆挂回原话 {st_['linked']} 条"
                             + (f" · 淡到冻住 {fz_} 条（问起来还找得到）" if fz_ else ""))
            except Exception:
                pass
        if self.graph_extract:
            try:
                bl_ = await self.rt.cmd.run(self.store.graph_backlog, owner)
                if bl_["left"]:
                    lines.append(f"还没进图谱 {bl_['left']} 条" + ("（后台会慢慢补；急的话 /记忆 补图谱）"
                                 if (not self.basic and self._bg_llm_ok()) else "（补图谱要完整档和后台模型）"))
            except Exception:
                pass
        last = await self.rt.cmd.run(self.store.state_get, "last_extract:" + owner, "")
        if last:
            try:
                le = json.loads(last)
                lines.append(f"上次自动整理：{time.strftime('%m-%d %H:%M', time.localtime(le['ts']))}"
                             f" +{le.get('add', 0)} 改{le.get('update', 0)} 废{le.get('delete', 0)}")
            except Exception:
                pass
        elif self.auto_extract:
            lines.append("还没自动整理过（每 %d 轮一次，需要 key）" % self.extract_every)
        yield event.plain_result("\n".join(lines))

    elif sub == "重建索引":
        ok = await self.rt.cmd.run(self.store.rebuild_fts)
        yield event.plain_result("全文索引重建好了。" if ok else
                                 f"重建失败：{self.store.fts_error or 'SQLite 不支持 FTS5 trigram'}")

    elif sub == "补向量":
        self._astr_emb.bind_loop()
        mode = self._emb_mode()
        if not mode:
            lst = self._astr_emb.listing()
            yield event.plain_result(
                "现在没有能用的向量模型。在 AstrBot「模型提供商 → 嵌入」里加一个（本地的、接口的都行），"
                "把它的 ID 填进插件配置 embedding_provider_id 就能补"
                + (f"。现在能选的：{'、'.join(lst)}" if lst else "") + "。")
            return
        # v5.15.1.1 用 AstrBot 的嵌入模型时一次补多点（本地模型不花钱；换了模型要整库重算）
        batch = 200 if mode == "astrbot" else 30
        rows = await self.rt.cmd.run(self.store.missing_vectors, owner, batch, self.emb_model)
        if not rows:
            yield event.plain_result("都有向量了。")
            return
        n = 0
        for r in rows:
            # v5.17.2.5 批量补的不进回话用的缓存（64 条，补 200 条会把它冲掉）
            vec = await self.rt.net.run(self._embed_sync, r["text"])
            if not vec:
                break
            await self.rt.cmd.run(self.store.set_vector, r["id"], vec, self.emb_model)
            n += 1
        left = len(rows) - n
        yield event.plain_result(f"补了 {n} 条向量。" + ("向量模型没回结果，剩下的过会儿再补（/自检 看向量那一行）。" if left else
                                                     f"还有的话再发一次（每次 {batch} 条）。"))

    elif sub == "评测":
        try:
            from . import evals as _ev
        except ImportError:  # pragma: no cover
            import evals as _ev  # type: ignore
        store_cls = type(self.store)
        # v5.15.1.1 /记忆 评测 向量：全文检索跑一遍，再带上向量跑一遍，两个分数对着看
        emb = None
        if "向量" in rest:
            self._astr_emb.bind_loop()
            if not self._emb_mode():
                yield event.plain_result("没有能用的向量模型，只能评全文检索（/自检 看向量那一行）。")
                return
            emb = self._embed_sync          # v5.17.2.5 评测几百次向量，不冲掉回话用的缓存
        res = await self.rt.cmd.run(_ev.run_default, store_cls, str(self._data_dir), self.inject_top_k,
                                    self.recall_threshold, self.recall_diverse, self.recall_context, 100,
                                    getattr(self, "recall_cutoff", 0.0))
        if emb is None:
            yield event.plain_result(_ev.short_report(res, self.recall_threshold))
            return
        ok0, fail0 = self._astr_emb.ok, self._astr_emb.fail
        res_v = await self.rt.cmd.run(_ev.run_default, store_cls, str(self._data_dir), self.inject_top_k,
                                      self.recall_threshold, self.recall_diverse, self.recall_context, 100,
                                      getattr(self, "recall_cutoff", 0.0), emb)
        got, bad = self._astr_emb.ok - ok0, self._astr_emb.fail - fail0
        src_ = (f"AstrBot 的嵌入模型 {self._astr_emb.signature()[len('astrbot:'):]}" if self._emb_mode() == "astrbot"
                else f"插件接口 {self._emb_model_cfg}")
        yield event.plain_result(
            "【只用全文检索】\n" + _ev.short_report(res, self.recall_threshold)
            + f"\n\n【带上向量：{src_}】\n" + _ev.short_report(res_v, self.recall_threshold)
            + (f"\n（这次算了 {got} 次向量" + (f"，失败 {bad} 次——失败的那些只用了全文，分数偏低" if bad else "") + "）"
               if self._emb_mode() == "astrbot" else ""))

    elif sub == "瘦身":
        r = await self.rt.cmd.run(self.store.slim, owner)
        yield event.plain_result(f"瘦身完成：清掉回收站旧条目 {r['purged']} 条、"
                                 f"旧心情流水 {r['emotions']} 条，已压缩数据库。")

    elif sub == "提取":
        if self.basic:
            yield event.plain_result("现在是基础档（不联网、不花钱），这个要完整档才有：插件配置里把 feature_level 改成「完整」。")
            return
        if not self._bg_llm_ok():
            yield event.plain_result("后台模型用不了：在插件配置「后台用哪个模型」里选一个 AstrBot 里存好的模型"
                                     "（检索和手动记不受影响）。")
            return
        res = await self._extract(owner, force=True)
        if res.get("skipped") == "too_short":
            yield event.plain_result("最近的对话太少，再聊几句。")
        elif res.get("skipped"):
            yield event.plain_result(f"这次没整理成：{res['skipped']}")
        else:
            yield event.plain_result(f"整理完：新增 {res['add']} · 更新 {res['update']}"
                                     f" · 作废 {res['delete']}")

    elif sub == "补图谱":
        # v5.15.1.3 已经记下、还没进图谱的记忆，一批批送去抽关系。先报还剩多少，跑的时候报进度，随时能停
        arg_ = rest.strip()
        if arg_ in ("停", "停止", "stop"):
            if owner in self._graph_busy:
                self._graph_stop.add(owner)
                yield event.plain_result("好，手上这一批做完就停。已经写进图谱的留着，下次接着补。")
            else:
                yield event.plain_result("现在没在补图谱。")
            return
        if not self.graph_extract:
            yield event.plain_result("长图谱关着：插件配置里把「长图谱」（graph_extract）打开再补。")
            return
        if self.basic:
            yield event.plain_result("现在是基础档（不联网、不花钱），补图谱要完整档：插件配置里把 feature_level 改成「完整」。")
            return
        if not self._bg_llm_ok():
            yield event.plain_result("后台模型用不了：在插件配置「后台用哪个模型」里选一个 AstrBot 里存好的模型。")
            return
        if arg_ == "重扫":
            n_ = await self.rt.cmd.run(self.store.graph_rescan, owner)
            yield event.plain_result(f"清掉了 {n_} 条「看过、没抽出关系」的标记，再发 /记忆 补图谱 会重新送一遍。"
                                     "已经写进去的关系不动。")
            return
        if owner in self._graph_busy:
            yield event.plain_result("已经在补了。想停发 /记忆 补图谱 停")
            return
        bl = await self.rt.cmd.run(self.store.graph_backlog, owner)
        left = bl["left"]
        if not left:
            yield event.plain_result(f"没有要补的：{bl['linked']} 条已经挂着关系，{bl['seen']} 条看过、里面没有关系。"
                                     + ("\n换了后台模型想重来：/记忆 补图谱 重扫" if bl["seen"] else ""))
            return
        batch = self.GRAPH_BATCH
        calls = -(-left // batch)
        budget = self._graph_budget_left()
        tip = ""
        if 0 <= budget < calls:
            tip = f"\n今天的额度只够约 {budget} 次，补到一半会停，明天再发一次接着补。"
        yield event.plain_result(
            f"🕸 补图谱：还有 {left} 条没进图谱（已有关系 {bl['linked']} 条，看过没关系 {bl['seen']} 条）。\n"
            f"{batch} 条一批，大约调 {calls} 次模型。{tip}\n想停随时发 /记忆 补图谱 停")
        last = time.time()
        p = {}
        async for p in self._graph_backfill(owner, batch):
            if p.get("end"):
                break
            # 第一批做完报一次，之后至少隔 10 秒、或者每 5 批报一次（模型快的时候不刷屏）
            if p["batches"] == 1 or time.time() - last >= 10 or p["batches"] % 5 == 0:
                last = time.time()
                yield event.plain_result(f"补图谱：{min(p['sent'] + p['skipped'], left)}/{left} 条 · 新写关系 {p['rels']} 个"
                                         + (f"（模型给了 {p['got']} 个，原话里对不上丢了 {p['drop']} 个）" if p.get("drop") else ""))
        end = p.get("end") or "done"
        done_n = min(p.get("sent", 0) + p.get("skipped", 0), left)
        why_ = p.get("why") or ""
        why_ = ("模型超时了" if "Timeout" in why_ else "模型限流了（429）" if "429" in why_ else why_[:40])
        head = {"done": "补完了", "stopped": "停了", "budget": "今天的模型额度到了，先停",
                "no_llm": "后台模型没回结果，重试了一次还不行，先停" + (f"（{why_}）" if why_ else "")
                          + "。慢的思考模型容易超时，换个快的后台模型再补",
                "off": "长图谱被关了，先停"}.get(end, "停了")
        rest_n = left - done_n
        yield event.plain_result(
            f"{head}：看了 {done_n} 条，写进 {p.get('rels', 0)} 个关系"
            + (f"（模型给了 {p['got']} 个，原话里对不上丢了 {p['drop']} 个）" if p.get("drop") else "")
            + (f"（{p['skipped']} 条太短或带隐私词，没送）" if p.get("skipped") else "") + "。"
            + (f"\n还剩 {rest_n} 条，再发 /记忆 补图谱 接着补。" if rest_n > 0 and end != "done" else "")
            + ("\n后台也会自己慢慢补（每天最多约 20 次，失败了会往后退）。" if rest_n > 0 and end in ("budget", "stopped") else "")
            + "\n/图谱 <名字> 看某个人的关系。")

    elif sub in ("撤销整理", "撤销"):
        # v5.15：自动整理记错了，一次退回去（SillyTavern / RisuAI 的摘要可以手动改、可以回滚）
        msg = await self.rt.cmd.run(self._undo_extract_sync, owner)
        yield event.plain_result(msg)

    elif sub == "反思":
        if self.basic:
            yield event.plain_result("现在是基础档（不联网、不花钱），这个要完整档才有：插件配置里把 feature_level 改成「完整」。")
            return
        if not self._bg_llm_ok():
            yield event.plain_result("后台模型用不了，反思做不了：在插件配置「后台用哪个模型」里选一个 AstrBot 里存好的模型。")
            return
        got = await self.rt.net.run(self._reflect_sync, owner, True)
        yield event.plain_result(("想明白了：\n" + "\n".join("· " + t for t in got)) if got
                                 else "材料不够，还归纳不出什么（至少要 3 条记忆）。")

    elif sub == "认识":
        rows = await self.rt.cmd.run(self.store.reflections, owner, 10)
        yield event.plain_result((f"💭 我对{self.you}的认识：\n" + "\n".join(
            f"#{r['id']} {r['text'][:40]}" for r in rows)) if rows else
            "还没有归纳出的认识。/记忆 反思")

    elif sub == "实体":
        rows = await self.rt.cmd.run(self.store.entity_list, owner, 20)
        yield event.plain_result(("提到过的人和物：\n" + "\n".join(
            f"{r['name']}（{r['n']}）" for r in rows)) if rows else "还没有实体。")
    elif sub == "可信":
        w = rest.split()
        if len(w) < 2 or w[1] not in ("亲口", "推测", "转述"):
            yield event.plain_result("写法：/记忆 可信 <id> <亲口|推测|转述>")
            return
        try:
            mid = int(w[0].lstrip("#"))
        except ValueError:
            yield event.plain_result("给数字 id")
            return
        ok = await self.rt.cmd.run(self.store.set_confidence, mid, owner, w[1])
        yield event.plain_result(f"#{mid} 标成「{w[1]}」。" if ok else f"没有 #{mid}。")
    else:
        yield event.plain_result(f"不认识的子命令：{sub}")


# ══════════════════════════════════════════════════════════════ /心情 与 /那时候 指令。（v5.4 及以前是 cmd_heart.py）

async def mood(self, event):
    if not (self.memory_enabled and self.store):
        yield event.plain_result("记忆层关了。")
        return
    arg = _strip_cmd(getattr(event, "message_str", ""), ("心情",))
    parts = arg.split(maxsplit=1)
    sub = parts[0] if parts else ""
    rest = parts[1] if len(parts) > 1 else ""
    owner = self._heart_key(event)   # v4.4：她对谁的心（访客各自一颗）

    if sub == "记" and self._is_guest(event):
        yield event.plain_result("访客只读：不能记心情。")
        return
    if (not sub or sub == "看") and self.heart_enabled:
        def _panel():
            with self._heart_lock:
                h = self._heart(owner)
                h.settle()
                self._heart_save(owner)
                lines = h.panel()
                tops = h.top(1)
                if tops:
                    why = h.cause_of(tops[0][0])
                    if why:
                        lines.append(f"因为：{why}")
            slow = self.store.mood_current(owner)
            if slow.get("samples") and float(slow.get("intensity") or 0) > 0.1:
                lines.append(f"这几个小时：{slow['emotion']}（{slow['valence']:+.2f}）")
            lines.append("/心情 为什么 · /心情 性格 · /心情 平复")
            return "\n".join(lines)
        yield event.plain_result(await self.rt.cmd.run(_panel))
        return

    if sub == "为什么" and self.heart_enabled:
        h = self._heart(owner)
        if not h.causes:
            yield event.plain_result("最近心里没起什么波澜。")
            return
        out = [f"最近让{self.me}心里动了一下的："]
        for ts, emo, why in reversed(h.causes[-8:]):
            out.append(time.strftime("%H:%M ", time.localtime(ts)) + f"{emo}｜{why}")
        yield event.plain_result("\n".join(out))
        return

    if sub == "性格" and self.heart_enabled:
        name = rest.strip()
        if not name:
            cur = self._heart(owner).temperament
            yield event.plain_result(
                f"现在：{cur}\n可选：" + "、".join(heartmod.TEMPERAMENT) +
                f"\n温柔=会心疼人 敏感=容易委屈也容易感动\n黏人=很会想{self.you}、舍不得 傲娇=害羞委屈都变嘴硬\n平稳=情绪起伏小、平复快")
            return
        if self._is_guest(event):
            yield event.plain_result("访客只读。")
            return
        if name not in heartmod.TEMPERAMENT:
            yield event.plain_result("没有这个性格。可选：" + "、".join(heartmod.TEMPERAMENT))
            return

        def _set():
            with self._heart_lock:
                self._heart(owner).temperament = name
                self._heart_save(owner)
        await self.rt.cmd.run(_set)
        yield event.plain_result(f"{self.me}现在是「{name}」的性子了。")
        return

    if sub == "平复" and self.heart_enabled:
        if self._is_guest(event):
            yield event.plain_result("访客只读。")
            return

        def _reset():
            with self._heart_lock:
                h = self._heart(owner)
                if hasattr(h, "calm_down"):       # v5.2：心境也回到默认，关系不动
                    h.calm_down()
                else:
                    h.emo = {}
                    h.causes = []
                self._heart_save(owner)
        await self.rt.cmd.run(_reset)
        yield event.plain_result(f"{self.me}心里静下来了。")
        return

    if not sub or sub == "看":
        m = await self._mood_of(owner)
        if not m.get("samples"):
            yield event.plain_result("现在是平的，没什么情绪。")
            return
        yield event.plain_result(
            f"现在：{m['emotion']}（强度 {m['intensity']:.2f}，效价 {m['valence']:+.2f}）")

    elif sub == "记":
        w = rest.split(maxsplit=1)
        if not w:
            yield event.plain_result("写法：/心情 记 <情绪> [因为什么事]\n可选："
                                     + "、".join(list(EMOTIONS)[:14]) + " …")
            return
        emo = w[0]
        why = w[1] if len(w) > 1 else ""
        if emo not in EMOTIONS:
            yield event.plain_result(f"没这个情绪：{emo}\n可选：" + "、".join(EMOTIONS))
            return
        mid = None
        if why:
            # v5.10：以前只存「吃到火锅」四个字，过几天想起来不知道是谁、什么心情。带上是她的心情
            mtext = why if re.search(r"[我他她你]", why) else f"{why}，那时我{emo}"
            vec = await self._embed(mtext)
            v, a = EMOTIONS[emo]
            mid = await self.rt.cmd.run(
                self.store.add, mtext, owner, "episodic", 0.55, "",
                "positive" if v > 0.15 else "negative" if v < -0.15 else None,
                v, a, vec, self.emb_model if vec else "", "mood")
        await self.rt.cmd.run(self.store.mood_add, emo, owner, 0.6, mid, why)
        if self.heart_enabled and emo in heartmod.FEEL:
            await self.rt.cmd.run(self._heart_push_sync, owner, emo, 0.6, why)
        yield event.plain_result(f"记下了：{emo}" +
                                 (f"（因为 {why[:30]}，连到 #{mid}）" if mid else ""))

    elif sub == "时间线":
        rows = await self.rt.cmd.run(self.store.mood_timeline, owner, 12)
        if not rows:
            yield event.plain_result("还没有心情记录。")
            return
        out = []
        for r in rows:
            ts = time.strftime("%m-%d %H:%M", time.localtime(r["ts"]))
            out.append(f"{ts} {r['emotion']}" +
                       (f" —— {r['trigger'][:30]}" if r["trigger"] else ""))
        yield event.plain_result("\n".join(out))
    elif sub == "日历":
        try:
            days = max(7, min(int(rest or 14), 31))
        except ValueError:
            days = 14
        cal = await self.rt.cmd.run(self.store.mood_calendar, owner, days)

        def dot(v):
            if v is None:
                return "·"
            return "🌞" if v >= 0.5 else "🙂" if v >= 0.15 else "😐" if v > -0.15 else "🌧" if v > -0.5 else "⛈"
        lines = [f"📅 心情日历（近{days}天）"]
        # 手机竖屏：一周一行，7 个格子
        for i in range(0, len(cal), 7):
            wk = cal[i:i + 7]
            lines.append(f"{wk[0][0]} " + "".join(dot(v) for _, v, _ in wk))
        marked = [(d, e) for d, v, e in cal if v is not None]
        if marked:
            lines.append("最近：" + "、".join(f"{d} {e}" for d, e in marked[-4:]))
        lines.append("🌞好 🙂暖 😐平 🌧低 ⛈很低 ·没记")
        yield event.plain_result("\n".join(lines))
    else:
        yield event.plain_result("用法：/心情 · /心情 为什么 · /心情 性格 [名]\n/心情 平复 · /心情 记 <情绪> [事]\n/心情 时间线 · /心情 日历 [天数]")


async def then(self, event):
    """查某件事当时的情绪。"""
    if not (self.memory_enabled and self.store):
        yield event.plain_result("记忆层关了。")
        return
    arg = _strip_cmd(getattr(event, "message_str", ""), ("那时候",))
    if not arg:
        yield event.plain_result("查哪条？给记忆 id，比如 /那时候 12")
        return
    try:
        mid = int(arg.lstrip("#").split()[0])
    except (ValueError, IndexError):
        yield event.plain_result("给数字 id，比如 /那时候 12")
        return
    mem = await self.rt.cmd.run(self.store.get, mid)
    if not mem or mem.get("owner") != self._owner(event):     # v5.17.2.4 别人的记忆按编号看不到
        yield event.plain_result(f"没有 #{mid}。")
        return
    rows = await self.rt.cmd.run(self.store.mood_of_memory, mid)
    head = f"#{mid}「{mem['text'][:60]}」"
    if not rows:
        yield event.plain_result(head + "\n这条没连情绪。")
        return
    out = [head]
    for r in rows:
        ts = time.strftime("%m-%d %H:%M", time.localtime(r["ts"]))
        out.append(f"  {ts} {r['emotion']}（效价 {r['valence']:+.2f}，唤醒 {r['arousal']:.2f}）")
    yield event.plain_result("\n".join(out))


# ══════════════════════════════════════════════════════════════ 其他指令：/约定 /图谱 /人物 /同义 /安静 /别名。（v5.4 及以前是 cmd_misc.py）

async def promise(self, event):
    if not (self.memory_enabled and self.store):
        yield event.plain_result("记忆层关了。")
        return
    arg = _strip_cmd(getattr(event, "message_str", ""), ("约定",))
    parts = arg.split(maxsplit=1)
    sub = parts[0] if parts else ""
    rest = parts[1] if len(parts) > 1 else ""
    owner = self._owner(event)

    if sub in ("记", "兑现") and self._is_guest(event):
        yield event.plain_result("访客只读：不能改约定。")
        return
    if not sub or sub == "看":
        rows = await self.rt.cmd.run(self.store.promise_list, owner, "open", 15)
        if not rows:
            yield event.plain_result("没有未了的约定。")
            return
        now = time.time()
        out = []
        for r in rows:
            if r["due_at"]:
                tag = ("已逾期 " if r["due_at"] < now else "") + time.strftime(
                    "%m-%d %H:%M", time.localtime(r["due_at"]))
            else:
                tag = "无日期"
            out.append(f"#{r['id']} [{tag}] {r['text'][:40]}")
        yield event.plain_result("未了约定：\n" + "\n".join(out))

    elif sub == "记":
        if not rest.strip():
            yield event.plain_result("写法：/约定 记 <内容> [明天/周五/11月25日]")
            return
        due = None
        text = rest.strip()
        w = text.rsplit(maxsplit=1)
        if len(w) == 2:
            d = parse_due(w[1])
            if d:
                text, due = w[0], d
        if due is None:
            due = parse_due(text)
        pid = await self.rt.cmd.run(self.store.promise_add, text, owner, due)
        if not pid:
            yield event.plain_result("内容不能为空。")
            return
        yield event.plain_result(
            f"记下了约定 #{pid}" + (
                f"（{time.strftime('%m-%d %H:%M', time.localtime(due))} 到期）"
                if due else "（没写时间，只进未了清单）"))

    elif sub == "兑现":
        try:
            pid = int(rest.lstrip("#").split()[0])
        except (ValueError, IndexError):
            yield event.plain_result("兑现哪条？给数字 id，比如 /约定 兑现 3")
            return
        ok = await self.rt.cmd.run(self.store.promise_done, pid, owner)
        yield event.plain_result(f"兑现了 #{pid}，记入兑现记录。" if ok else f"没有未了的 #{pid}。")
    else:
        yield event.plain_result("用法：/约定 记 <内容> [时间] · /约定 看 · /约定 兑现 <id>")


async def graph(self, event):
    if not (self.memory_enabled and self.store):
        yield event.plain_result("记忆层关了。")
        return
    name = _strip_cmd(getattr(event, "message_str", ""), ("图谱",)).strip()
    owner = self._owner(event)
    if not name:
        rows = await self.rt.cmd.run(self.store.entity_list, owner, 12)
        yield event.plain_result(("/图谱 <名字>，可选：\n" + "、".join(r["name"] for r in rows))
                                 if rows else "还没有实体。聊几句后自动整理，或 /记忆 提取")
        return
    rels = await self.rt.cmd.run(self.store.relations_of, name, owner, True, 20)
    if not rels:
        yield event.plain_result(f"「{name}」还没有关系记录。/人物 {name} 看相关记忆")
        return
    now_l = [f"🕸 {name}"]
    past = []
    canon_ = await self.rt.cmd.run(self.store.alias_expand, name, owner)   # v5.17.2.5 只算一次、不在事件循环上读库
    for r in rels:
        line = (f"  {r['rel']} → {r['dst']}" if r["src"] == name or r["src"] == canon_
                else f"  ← {r['src']} {r['rel']}")
        if r["invalid_at"]:
            past.append(line + time.strftime("（到 %m-%d）", time.localtime(r["invalid_at"])))
        else:
            now_l.append(line)
    if past:
        now_l.append("以前：")
        now_l += past[:6]
    yield event.plain_result("\n".join(now_l))


async def person(self, event):
    if not (self.memory_enabled and self.store):
        yield event.plain_result("记忆层关了。")
        return
    name = _strip_cmd(getattr(event, "message_str", ""), ("人物",)).strip()
    if not name:
        yield event.plain_result("写法：/人物 <名字>（别称也行，会归到本名）")
        return
    owner = self._owner(event)
    p = await self.rt.cmd.run(self.store.person, name, owner, 12)
    if not p["memories"]:
        yield event.plain_result(f"关于「{p['name']}」还什么都没记。")
        return
    lines = [f"👤 {p['name']}" + (f"（也叫 {'、'.join(p['aliases'][:4])}）" if p["aliases"] else ""),
             f"相关记忆 {len(p['memories'])} 条"]
    if p["moods"]:
        lines.append("提起时的心情：" + "、".join(f"{e}×{n}" for e, n in p["moods"]))
    for r in p["memories"][:8]:
        lines.append(time.strftime("%m-%d ", time.localtime(r["created_at"])) + r["text"][:28])
    yield event.plain_result("\n".join(lines))


async def synonym(self, event):
    if not (self.memory_enabled and self.store):
        yield event.plain_result("记忆层关了。")
        return
    arg = _strip_cmd(getattr(event, "message_str", ""), ("同义",))
    parts = arg.split(maxsplit=1)
    sub = parts[0] if parts else ""
    rest = parts[1] if len(parts) > 1 else ""
    owner = self._owner(event)
    if sub in ("加", "删") and self._is_guest(event):
        yield event.plain_result("访客只读。")
        return
    if sub == "加":
        ws = re.split(r"[\s,，、]+", rest.strip())
        ok = await self.rt.cmd.run(self.store.synonym_add, ws, owner)
        yield event.plain_result(
            ("记下了：" + "＝".join(w for w in ws if w) + "\n查其中一个，其他的也会一起找。")
            if ok else "至少给两个词：/同义 加 猫 猫咪 喵")
    elif sub == "删":
        ok = await self.rt.cmd.run(self.store.synonym_del, rest.strip(), owner)
        yield event.plain_result("删掉了。" if ok else "没有这个词。")
    else:
        gs = await self.rt.cmd.run(self.store.synonym_list, owner)
        if not gs:
            yield event.plain_result("还没有同义词。/同义 加 猫 猫咪 喵")
            return
        yield event.plain_result("\n".join("＝".join(g) for g in gs[:20]))


async def quiet(self, event):
    if not (self.memory_enabled and self.store):
        yield event.plain_result("记忆层关了。")
        return
    arg = _strip_cmd(getattr(event, "message_str", ""), ("安静",)).strip()
    owner = self._owner(event)
    if self._is_guest(event):
        yield event.plain_result("访客只读。")
        return
    if arg in ("关", "取消", "好了", "结束"):
        await self.rt.cmd.run(self.store.state_set, "quiet_until:" + owner, "0")
        yield event.plain_result("好，安静结束。")
        return
    if not arg:
        until = await self.rt.cmd.run(self._quiet_until, owner)
        if until > time.time():
            yield event.plain_result(
                "安静到 " + time.strftime("%m-%d %H:%M", time.localtime(until))
                + "。/安静 关 提前结束")
        else:
            yield event.plain_result("写法：/安静 2小时 · /安静 30分钟 · /安静 到明早 · /安静 关")
        return
    now = time.time()
    mt = re.search(r"(\d+(?:\.\d+)?)\s*(小时|个小时|h|分钟|min|天)", arg)
    if mt:
        n = float(mt.group(1))
        sec = n * {"小时": 3600, "个小时": 3600, "h": 3600, "分钟": 60, "min": 60, "天": 86400}[mt.group(2)]
        until = now + min(sec, 7 * 86400)
    elif "明早" in arg or "明天" in arg:
        lt = time.localtime(now)
        until = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 8, 0, 0, 0, 0, -1)) + 86400
    else:
        yield event.plain_result("没看懂多久。/安静 2小时 · /安静 到明早")
        return
    await self.rt.cmd.run(self.store.state_set, "quiet_until:" + owner, str(until))
    yield event.plain_result(
        "好，安静到 " + time.strftime("%m-%d %H:%M", time.localtime(until))
        + "：不主动提约定、不追问。")


async def alias(self, event):
    if not (self.memory_enabled and self.store):
        yield event.plain_result("记忆层关了。")
        return
    arg = _strip_cmd(getattr(event, "message_str", ""), ("别名",))
    parts = arg.split(maxsplit=1)
    sub = parts[0] if parts else ""
    rest = parts[1] if len(parts) > 1 else ""
    owner = self._owner(event)
    if sub == "加" and self._is_guest(event):
        yield event.plain_result("访客只读：不能加别名。")
        return
    if sub == "加":
        w = rest.split()
        if len(w) < 2:
            yield event.plain_result("写法：/别名 加 <本名> <别称1> [别称2…]")
            return
        n = 0
        for a in w[1:]:
            if await self.rt.cmd.run(self.store.alias_add, w[0], a, owner):
                n += 1
        yield event.plain_result(f"记下了 {n} 个别称，检索时自动归一到「{w[0]}」。")
    else:
        rows = await self.rt.cmd.run(self.store.alias_list, owner)
        if not rows:
            yield event.plain_result("还没有别名。/别名 加 <本名> <别称>")
            return
        out = [f"{r['canonical']} ← {r['alias']}" for r in rows[:20]]
        yield event.plain_result("\n".join(out))


async def forget(self, event):
    """/忘掉我：先给你看会删什么，发 /忘掉我 确认 才真删。"""
    if not (self.memory_enabled and self.store):
        yield event.plain_result("记忆层关了，插件没存你的东西。")
        return
    arg = _strip_cmd(getattr(event, "message_str", ""), ("忘掉我",)).strip()
    owner_mode = bool(str(self.config.get("owner_qq") or "").strip())
    is_owner = owner_mode and not self._stranger(event) and self._sender(event) == \
        str(self.config.get("owner_qq") or "").strip()
    cnt = await self.rt.cmd.run(self._forget_sync, event, True)
    misc = sum(cnt.get(k, 0) for k in ("aliases", "synonyms", "entities", "relations", "search_log"))
    what = [f"记忆 {cnt.get('memories', 0)} 条", f"心情记录 {cnt.get('emotions', 0)} 条",
            f"约定 {cnt.get('promises', 0)} 个"]
    if misc:
        what.append(f"别名、人物关系、搜索记录 {misc} 条")
    if cnt.get("days"):
        what.append(f"记着的生日 / 纪念日 {cnt['days']} 个")
    what.append(f"{self.me}对你的心情状态")
    if cnt.get("chat_file"):
        what.append("这段私聊里她说过的话")
    keep = (f"\n每天的整库备份里还会留着，最多 {self.backup_keep} 天后自动轮掉。"
            if self.auto_backup else "")
    if arg != "确认":
        warn = (f"\n⚠ 你是主人：这会清掉{self.me}记得的、关于你的一切。" if is_owner else "")
        yield event.plain_result("会删掉跟你有关的：\n· " + "\n· ".join(what)
                                 + "\n直接删，不进回收站，锁住的也删。" + warn + keep
                                 + "\n确定就发：/忘掉我 确认")
        return
    done: Dict[str, Any] = {}

    def _job():
        done.update(self._forget_sync(event, False))
    self._bg(_job)
    await self.rt.cmd.run(self.rt.bg.flush, 60.0)
    if not done and cnt.get("memories", 0) + cnt.get("emotions", 0) + cnt.get("state", 0):
        yield event.plain_result("删到一半超时了，等一会儿再发一次 /忘掉我 确认。")
        return
    yield event.plain_result("删好了。插件里跟你有关的都没了。" + keep)


# ══════════════════════════════════════════════════════════════ /预览 与 /对比：看注入到底长什么样、到底有没有让她说得更好。（v5.4 及以前是 cmd_eval.py）
#
# - /预览 <一句话>  不改任何状态，把这句话会触发的注入原样给你看，附每块的字数。
# - /对比 <一句话>  同一句话生成两个回复：只给人设 vs 完整注入，放在一起看。
# - /差评 [哪里不对]  她上一句回得不对：把那一轮的注入、她的回复、当时的心情存成一个文件。
#                   攒几条拿去对照，就能看出是哪块注入在拖后腿。
#                   用 AstrBot 当前会话的聊天模型；拿不到就用插件自己配的 key。

def _plain_view(block: str) -> str:
    """去掉包裹标记，手机上好读。"""
    return block.replace("<self_block>\n", "").replace("\n</self_block>", "").strip()


async def preview(self, event):
    q = _strip_cmd(getattr(event, "message_str", ""), ("预览",)).strip()
    if not q:
        yield event.plain_result("写法：/预览 <一句话>\n不会改她的心情、不会记任何东西，只给你看这句话会注入什么。")
        return
    res = await self._assemble(event, q, dry=True)
    if not res["block"]:
        yield event.plain_result("这句话什么都不会注入（人设是空的、记忆和情绪也都关着）。")
        return
    head = [f"🔍 预览「{q[:20]}」",
            f"人设 {res['persona']} 字 · 最近原话 {res['recent']} 字 · 心里 {res['mind']}/{self.memory_budget} 字"
            + (f" · 设定 {res.get('lore', 0)}+常驻 {res.get('lore_const', 0)} 字" if res.get("lore") or res.get("lore_const") else ""),
            f"共 {res['used']} 字" + ("（完整版）" if res["full"] else "（精简版）")
            + (f" · 超预算丢了 {res['cut']} 条" if res["cut"] else "")
            + (" · 这句会去读心" if res["doubt"] else "")
            + (" · 会提醒她别复读" if res.get("repeat") else ""),
            "放在哪：人设 → 系统提示；其余 → "
            + ("本轮临时消息（不进历史，系统提示保持不变）" if self._inject_via != "系统提示"
               and self.inject_mode == "自动" else "系统提示"),
            "────"]
    if res.get("lore_hits"):
        head.insert(-1, "聊到的设定：" + "、".join(f"#{i}（{w}）" for i, w in res["lore_hits"][:6]))
    body = _plain_view(res["block"])
    yield event.plain_result("\n".join(head) + "\n" + body)


def _inline_history(prompt: str, contexts, you: str = "他") -> str:
    """接口不收对话历史时，把前面几轮写进这一句前面。"""
    if not contexts:
        return prompt
    lines = [("我：" if m.get("role") == "assistant" else f"{you}：") + str(m.get("content") or "")[:200]
             for m in contexts[-12:]]
    return "（前面的对话）\n" + "\n".join(lines) + f"\n（{you}现在说）\n" + prompt


async def _provider_reply(self, event, system: str, prompt: str, contexts=None) -> str:
    """优先用 AstrBot 当前会话的聊天模型（v4.5.7+ 的 llm_generate），
    老版本退回 get_using_provider().text_chat，都不行再用插件自己的 key。
    contexts（v5.11，/人格测试 用）：前面几轮 [{role, content}]；接口不收就写进 prompt 里。"""
    ctx = getattr(self, "context", None)
    umo = getattr(event, "unified_msg_origin", None)
    if ctx is not None:
        try:
            if hasattr(ctx, "llm_generate") and hasattr(ctx, "get_current_chat_provider_id"):
                pid = await ctx.get_current_chat_provider_id(umo=umo)
                if contexts:
                    try:
                        r = await ctx.llm_generate(chat_provider_id=pid, prompt=prompt, system_prompt=system,
                                                   contexts=list(contexts))
                    except TypeError:
                        r = await ctx.llm_generate(chat_provider_id=pid, system_prompt=system,
                                                   prompt=_inline_history(prompt, contexts, self.you))
                else:
                    r = await ctx.llm_generate(chat_provider_id=pid, prompt=prompt, system_prompt=system)
                t = getattr(r, "completion_text", "") or ""
                if t:
                    return t.strip()
        except Exception as exc:
            logger.info("[self_block] /对比：llm_generate 不可用，换老接口：%s", exc)
        try:
            prov = None
            if hasattr(ctx, "get_using_provider"):
                try:
                    prov = ctx.get_using_provider(umo=umo)
                except TypeError:
                    prov = ctx.get_using_provider()
            if prov is not None:
                r = await prov.text_chat(prompt=prompt, system_prompt=system, contexts=list(contexts or []))
                t = getattr(r, "completion_text", "") or ""
                if t:
                    return t.strip()
        except Exception as exc:
            logger.info("[self_block] /对比：当前聊天模型调不了，换插件自己的 key：%s", exc)
    return (await self.rt.net.run(self._chat_sync, system, _inline_history(prompt, contexts, self.you),
                                  300, 0.8, 40)) or ""


async def compare(self, event):
    q = _strip_cmd(getattr(event, "message_str", ""), ("对比",)).strip()
    if not q:
        yield event.plain_result("写法：/对比 <一句话>\n同一句话生成两个回复：A 只给人设，B 完整注入。会花两次模型调用。")
        return
    if self._is_guest(event) or not self._is_admin(event):
        yield event.plain_result("只有管理员能用（会花两次模型调用）。")
        return
    res = await self._assemble(event, q, dry=True)
    full_sys = res["block"]
    base_sys = await self.rt.hot.run(self._persona_only_prompt)
    t0 = time.perf_counter()
    a, b = await asyncio.gather(_provider_reply(self, event, base_sys, q),
                                _provider_reply(self, event, full_sys, q))
    took = time.perf_counter() - t0
    if not (a or b):
        yield event.plain_result("两个都没生成出来：当前会话没有可用的聊天模型，插件也没配 key。")
        return
    yield event.plain_result(
        f"🆚 「{q[:20]}」（{took:.1f}s）\n"
        f"A 只给人设（{len(base_sys)} 字）：\n{a or '（没生成）'}\n────\n"
        f"B 完整注入（{len(full_sys)} 字）：\n{b or '（没生成）'}\n────\n"
        "哪个更像她？多试几句不同的（撒娇、抱怨、反话、聊旧事）。B 不比 A 好的那类句子，就是该调的地方。")


async def feedback(self, event):
    arg = _strip_cmd(getattr(event, "message_str", ""), ("差评",)).strip()
    if arg in ("列表", "看"):
        if not self._is_admin(event):
            yield event.plain_result("只有管理员能看（里面有注入原文）。")
            return

        def _list():
            d = self._data_dir / "feedback"
            fs = sorted(d.glob("*.md"))[-8:] if d.exists() else []
            out = []
            for f in reversed(fs):
                try:
                    lines = f.read_text(encoding="utf-8").splitlines()
                    i = lines.index("## 哪里不对")
                    out.append(f"{f.stem[:13]}｜{lines[i + 1][:24]}")
                except Exception:
                    out.append(f.stem)
            return out, (len(list(d.glob('*.md'))) if d.exists() else 0), d
        rows, total, d = await self.rt.cmd.run(_list)
        if not rows:
            yield event.plain_result("还没有差评。她回得不对时发 /差评 <哪里不对>。")
            return
        yield event.plain_result(f"📝 差评 {total} 条（最近 {len(rows)} 条）：\n" + "\n".join(rows)
                                 + f"\n文件在 {d}")
        return
    if arg.startswith("归纳") or arg.startswith("采用"):
        async for r in _feedback_rules(self, event, arg):
            yield r
        return
    if arg in ("好", "好评", "这句好"):
        # v5.15 她上一句回得好：收进 style.md「我平时这样接」当示例（MaiBot 的表达学习是攒了再审，
        # 这里你就是审的人——你说好才收）。结尾提醒会轮换着用这些示例
        if not self._is_admin(event):
            yield event.plain_result("只有管理员能收示例（会改 style.md）。")
            return
        turn0 = self._last_turn.get(self._session(event))
        if not turn0 or not turn0.get("reply"):
            yield event.plain_result("这段对话里还没有她的回复，聊一句再来。")
            return
        try:
            from . import persona as P2_
        except ImportError:  # pragma: no cover
            import persona as P2_  # type: ignore

        def _add():
            sp = self.style_path
            old = sp.read_text(encoding="utf-8") if sp.exists() else ""
            new, ok_ = P2_.add_example(old, turn0.get("q") or "", turn0.get("reply") or "")
            if ok_:
                sp.parent.mkdir(parents=True, exist_ok=True)
                tmp = sp.with_suffix(".tmp")
                tmp.write_text(new, encoding="utf-8")
                tmp.replace(sp)
            return ok_
        ok_ = await self.rt.cmd.run(_add)
        yield event.plain_result("收进 style.md「我平时这样接」了，结尾提醒会轮换着用。" if ok_ else
                                 "没收：这句已经有了、太长、像客服 / 出戏，或者示例已经满 20 条了。")
        return
    turn = self._last_turn.get(self._session(event))
    if not turn or turn.get("sender") not in ("", self._sender(event)) and not self._is_admin(event):
        yield event.plain_result("这段对话里还没有可以评的回复。先跟她聊一句，回得不对再发 /差评 <哪里不对>。")
        return
    if time.time() - turn["ts"] > 6 * 3600:
        yield event.plain_result("上一句是好几个小时前的了，换一句新的再评吧。")
        return
    name = await self.rt.cmd.run(self._save_feedback_sync, dict(turn), arg)
    tip = "" if arg else "\n（下次可以写上哪里不对，比如 /差评 太冷淡了）"
    yield event.plain_result(f"记下了，谢谢。存在 feedback/{name}{tip}")


def _feedback_items_sync(self, limit: int = 10) -> List[Dict[str, str]]:
    """读最近的差评文件：他说的、她回的、哪里不对。"""
    d = self._data_dir / "feedback"
    out: List[Dict[str, str]] = []
    if not d.exists():
        return out
    for f in sorted(d.glob("*.md"))[-limit:]:
        try:
            lines = f.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        item: Dict[str, str] = {}
        for key, head in (("why", "## 哪里不对"), ("q", "## 对方说"), ("reply", "## 她回")):
            if head in lines:
                i = lines.index(head) + 1
                buf = []
                while i < len(lines) and not lines[i].startswith("## "):
                    if lines[i].strip():
                        buf.append(lines[i].strip())
                    i += 1
                item[key] = " ".join(buf)[:200]
        if item.get("why") and item["why"] != "（没写）":
            out.append(item)
    return out


async def _feedback_rules(self, event, arg: str):
    """v5.15 /差评 归纳：把攒下的差评交给后台模型归纳成几条说话规则（LangMem 的 procedural memory：从反馈里
    更新行为规则）；/差评 采用 [编号]：写进 style.md「我接话的办法」。只给管理员，只出建议，采用了才生效。"""
    try:
        from . import persona as P_
    except ImportError:  # pragma: no cover
        import persona as P_  # type: ignore
    if not self._is_admin(event):
        yield event.plain_result("只有管理员能用（会改 style.md）。")
        return
    if arg.startswith("采用"):
        rules = list(getattr(self, "_rules_pending", []) or [])
        if not rules:
            yield event.plain_result("还没有归纳出来的规则，先发 /差评 归纳。")
            return
        nums = [int(x) for x in re.findall(r"\d+", arg)]
        pick = [rules[i - 1] for i in nums if 1 <= i <= len(rules)] or rules

        def _write():
            sp = self.style_path
            sp.parent.mkdir(parents=True, exist_ok=True)
            old = sp.read_text(encoding="utf-8") if sp.exists() else ""
            add = "\n".join(f"- {r}" for r in pick)
            body = (old.rstrip() + "\n\n" if old.strip() else "") + "## 我接话的办法（从差评归纳）\n" + add + "\n"
            sp.write_text(body, encoding="utf-8")
            return len(pick)
        n = await self.rt.cmd.run(_write)
        self._rules_pending = []
        yield event.plain_result(f"写进 style.md 了（{n} 条，在「我接话的办法」里），下一轮就生效。不想要了直接去 style.md 删掉那几行。")
        return
    if not self._bg_llm_ok():
        yield event.plain_result("归纳要用后台模型（完整档，选好「后台用哪个模型」或者填插件自己的 key）。")
        return
    items = await self.rt.cmd.run(_feedback_items_sync, self)
    if len(items) < 2:
        yield event.plain_result("写了「哪里不对」的差评不到 2 条，再攒几条（/差评 <哪里不对>）。")
        return
    out = await self.rt.net.run(self._chat_for, "rules", P_.RULES_SYSTEM, P_.rules_prompt(self._text or "", items),
                                300, 0.3, 40)
    rules = P_.parse_rules(out or "")
    if not rules:
        yield event.plain_result("这次没归纳出能用的规则（模型没回、或者写的都是空话），过两天攒多了再试。")
        return
    self._rules_pending = rules
    yield event.plain_result(f"从 {len(items)} 条差评里归纳出这几条（还没生效）：\n"
                             + "\n".join(f"{i}. {r}" for i, r in enumerate(rules, 1))
                             + "\n/差评 采用 → 全部写进 style.md；/差评 采用 1 3 → 只要第 1、3 条")


# ══════════════════════════════════════════════════════════════ /自我块：新人引导。装上之后第一个该发的指令。（v5.4 及以前是 cmd_guide.py）
#
# 不讲功能清单，只说三件事：现在好了哪些、还差什么、下一步发什么。

def _status(self, event) -> list:
    rows = []

    def ok(t):
        rows.append("✓ " + t)

    def todo(t):
        rows.append("○ " + t)

    # 档位
    if self.basic:
        rows.append("· 基础档：不联网、不花钱（自动整理、读心都关着；向量只在填了 embedding_provider_id 时用 AstrBot 的嵌入模型）。"
                    "想全开：配置里 feature_level 改成「完整」")
    else:
        ok("完整档：自动整理、读心、向量检索按各自开关")
    # 人设
    try:
        n = len(self.path.read_text(encoding="utf-8").strip()) if self.path.exists() else 0
    except Exception:
        n = 0
    if n:
        ok(f"人设写好了（{n} 字）")
    else:
        todo(f"还没写人设：照着插件目录里的 self.example.md，写一份放到\n  {self.path}")
    # key
    if self.basic:
        pass
    elif (bm_ := self._bg_mode()) == "astrbot":
        rid = self._astr_chat.resolved_id or self._bg_pid
        if self._bg_pid:
            ok(f"后台模型用 AstrBot 里的「{rid}」：自动整理、反思、读心都走它")
        else:
            ok(f"后台模型用她聊天的那个（AstrBot 当前的「{rid}」）：自动整理、反思、读心都走它\n"
               "  想省钱的话，在插件配置「后台用哪个模型」里另选一个免费的")
    elif self._bg_pid:
        todo(f"后台模型选的是「{self._bg_pid}」，但 AstrBot 里找不到它：自动整理、反思、读心先停\n"
             "  （去插件配置「后台用哪个模型」重新选一个）")
    elif bm_ == "plugin":
        ok(f"后台模型用插件自己的接口（{self._api_base}）")
    else:
        todo("后台模型还没有：记忆和情绪照样能用，只是没有自动整理和读心\n"
             "  （先在 AstrBot 里配一个聊天模型，或者在插件配置「后台用哪个模型」里选一个）")
    # v5.15.1.1 向量
    try:
        em = self._emb_mode()
    except Exception:
        em = ""
    if em == "astrbot":
        ae = self._astr_emb
        ok(f"按意思找记忆：用 AstrBot 的嵌入模型「{ae.resolved_id or self._emb_pid}」" + (f"（{ae.model}）" if ae.model else ""))
    elif em == "plugin":
        ok(f"按意思找记忆：用插件自己的向量接口（{self._emb_model_cfg}）")
    else:
        lst = self._astr_emb.listing() if hasattr(self, "_astr_emb") else []
        rows.append("· 按意思找记忆没开，只用全文检索：在 AstrBot「模型提供商 → 嵌入」里加一个嵌入模型（本地的、接口的都行），"
                    "把 ID 填进插件配置 embedding_provider_id" + (f"。现在能选的：{'、'.join(lst)}" if lst else ""))
    # 主人
    o = str(self.config.get("owner_qq") or "").strip()
    if o:
        me = self._sender(event) == o
        ok(f"专属 bot，主人是 {o}" + ("（就是你）" if me else "（不是你，你只能查不能改）"))
    else:
        rows.append("· 没设主人：每个人各记各的。只给一个人用的话，在配置里填 owner_qq")
    # 注入位置
    if self.inject_mode == "自动":
        if self._inject_via == "系统提示":
            todo("AstrBot 版本偏老：每轮的心情和记忆只能放系统提示里，费用会高一些（升级到 v4.24+ 就好）")
        elif self._inject_via:
            ok("心情和记忆放在本轮临时消息里，系统提示保持不变（省钱）")
    # v5.12 她只管说话
    if getattr(self, "_tools_hidden", lambda: False)():
        ok("聊天模型只管说话：插件的工具不给它看，记忆 / 约定 / 纪念日由后台整理，翻旧事由插件自己判断")
    elif getattr(self, "_tool_mode", lambda: "")() == "精简":
        rows.append("· 聊天模型只看得到 3 个「记下来」的工具（后台整理用不了：基础档 / 没 key / 自动整理关着）；"
                    "翻记忆由插件自己按问旧事去翻")
    elif getattr(self, "_tool_mode", lambda: "")() == "全部":
        rows.append("· 聊天模型看得到插件的 7 个工具（chat_tools 设成了「开」），它得一边扮演一边决定调不调工具")
    # v5.15 决策模型
    if getattr(self, "_decision", lambda: None)() is not None:
        ok("AstrBot 的决策模型可用：想起来的记忆会再排一次，主动找人前会先问一句会不会打扰")
    else:
        rows.append("· 没配 AstrBot 的决策模型（Providers → Decision，AstrBot v4.29+）：重排和主动发送前的判断跳过，其他照常")
    # 主动找人 / 分段
    if getattr(self, "_proactive_on", lambda: False)():
        ok(f"会主动找人（{self.proactive_scope}）。不想被找的人发 /主动 关")
    else:
        rows.append("· 不会主动找人：想要的话，配置里打开 proactive_enabled（要完整档）")
    if getattr(self, "segment_mode", "关") == "开":
        ok("长一点的回复会拆成几条，像打字一样一条条发")
    # v5.7
    lb = getattr(self, "lore", None)
    if lb is not None and getattr(self, "lore_enabled", False):
        try:
            lb.reload()
        except Exception:
            pass
        if lb.entries:
            ok(f"设定书有 {len(lb.entries)} 条（聊到关键词才放进去）")
        else:
            rows.append("· 设定书是空的：世界观、身边的人和物可以 /设定 加 <关键词> <内容>；有角色卡就 /角色卡")
    if getattr(self, "date_aware", False):
        ok("知道今天几号、星期几、什么节日（含农历）")
        if time.timezone == 0 and not time.daylight:
            todo("服务器时区是 UTC：她说的几点、深夜模式、约定都会差 8 小时（在国内的话）。\n"
                 "  Docker 部署的在 compose.yml 的 environment 里加 TZ=Asia/Shanghai，再重启")
    if getattr(self, "about_enabled", False) and self.memory_enabled and self.store:
        try:
            pk = self._about_for(self._owner(event))
            n = len(pk.get("facts") or []) + len(pk.get("events") or []) + (1 if pk.get("insight") else 0)
            if n:
                ok(f"每轮都带着关于你的 {n} 条要点（/画像 看是哪几条）")
        except Exception:
            pass
    # 有没有记忆
    if self.memory_enabled and self.store:
        try:
            c = self.store.count(self._owner(event))
            if c:
                ok(f"已经记住 {c} 件事")
            else:
                rows.append("· 还没有记忆：多聊几句会自动整理，也可以 /记忆 记 <内容>")
        except Exception:
            pass
    return rows


async def guide(self, event):
    lines = [f"🫧 常驻自我块 {VERSION}", ""] + _status(self, event) + [
        "",
        "接下来：",
        "1. 跟她聊几句，然后发 /心情 看她现在的感受",
        "2. /预览 今天好累 —— 看这句话会给她注入什么",
        "3. /对比 今天好累 —— 看加了这些之后，回复有没有变好",
        "4. 想让她换个说话方式：/风格 新建，改 style.md（口头禅、接话的办法、底线、禁用词）",
        "5. 她回得不对时发 /差评 <哪里不对>，攒几条拿去排查",
        "6. 有问题发 /自检",
    ] + ([
        "",
        "后台面板：AstrBot 管理后台 → 插件 → 常驻自我块 → 她的心（实时心情、记忆图谱）",
    ] if getattr(self, "_panel_routes", 0) else []) + [
        "",
        "常用：/记忆 · /画像 · /心情 · /日程 · /风格 · /约定 · /纪念日 · /设定 · /安静 2小时",
    ]
    yield event.plain_result("\n".join(lines))


# ══════════════════════════════════════════════════════════════ /自检：逐项检查依赖，哪坏当场看见。只读，不改任何东西。（v5.4 及以前是 selfcheck.py）

def selfcheck_text(self) -> str:
    """同步自检。只读，不改任何东西。"""
    rows = []
    ok_n = 0
    bad_n = 0

    def line(mark, name, detail=""):
        nonlocal ok_n, bad_n
        if mark == "✓":
            ok_n += 1
        else:
            bad_n += 1
        rows.append(f"{mark} {name}" + (f"：{detail}" if detail else ""))

    # 1 目录可写
    try:
        d = self.path.parent
        d.mkdir(parents=True, exist_ok=True)
        probe = d / ".write_probe"
        probe.write_text("x", encoding="utf-8")
        probe.unlink()
        line("✓", "数据目录可写", str(d))
    except Exception as exc:
        line("✗", "数据目录不可写", f"{self.path.parent} — {exc}")

    # 2/3/4 三个文本文件
    for label, path, what in [
        ("self.md", self.path, "正文"),
        ("recent.md", self._recent_path, "手写"), 
        ("auto.md", self._auto_path, "自动"),
    ]:
        try:
            if not path.exists():
                line("·" if label != "self.md" else "✗",
                     f"{label}（{what}）", "不存在" + (f"：照着插件目录的 self.example.md 写一份到 {path}" if label == "self.md" else "：正常，还没有内容"))
                continue
            st = path.stat()
            txt = path.read_text(encoding="utf-8", errors="replace")
            n = len([l for l in txt.splitlines() if l.strip()])
            detail = f"{st.st_size} 字节 / {n} 行"
            if label == "self.md" and n == 0:
                line("✗", f"{label}（{what}）", detail + f"：空的，照着插件目录的 self.example.md 写一份到 {path}")
            elif st.st_size > MAX_FILE_BYTES:
                line("!", f"{label}（{what}）", detail + f"：超过 {MAX_FILE_BYTES} 字节，只读前一段")
            else:
                line("✓", f"{label}（{what}）", detail)
        except Exception as exc:
            line("✗", f"{label}（{what}）", f"读不了 — {exc}")

    # 5 时间戳
    try:
        fp = self._last_seen_path
        if fp.exists():
            ts = float(json.loads(fp.read_text(encoding="utf-8")).get("ts", 0))
            gap = time.time() - ts
            if ts > time.time():
                line("!", "last_seen", "时间戳在未来（系统时间被改过？）")
            else:
                human = (f"{int(gap//60)} 分钟" if gap < 3600 else
                         f"{int(gap//3600)} 小时" if gap < 86400 else f"{int(gap//86400)} 天")
                line("✓", "last_seen", f"上次 {human}前")
        else:
            line("·", "last_seen", "还没记录（第一轮对话后生成）")
    except Exception as exc:
        line("✗", "last_seen", f"内容坏了 — {exc}")

    # 6 节奏计数
    try:
        fp = self._turn_path
        if fp.exists():
            turn = int(json.loads(fp.read_text(encoding="utf-8")).get("turn", 0))
            nxt = CADENCE_FULL_EVERY - (turn % CADENCE_FULL_EVERY)
            line("✓", "节奏计数", f"第 {turn} 轮，再 {nxt if nxt else CADENCE_FULL_EVERY} 轮完整版")
        else:
            line("·", "节奏计数", "还没开始计数")
    except Exception as exc:
        line("✗", "节奏计数", f"内容坏了 — {exc}")

    # 8 记忆健康（v3.3）
    if self.memory_enabled and self.store:
        try:
            # v5.17.2.2 没设 owner_qq 时以前按「空的人」算，记忆明明有几百条也显示「总 0」；改成发 /自检 的这个人
            owner = getattr(self, "_sc_owner", "") or str(self.config.get("owner_qq") or "").strip()   # 按群存时也对得上
            stt = self.store.weekly_stats(owner, 7)
            score = health_score(stt)
            line("✓" if score >= 80 else "!", "记忆健康",
                 f"{score} 分｜总 {stt['total']}｜沉底 {stt['sunk_n']}｜回收站 {stt['trash_n']}")
        except Exception as exc:
            line("✗", "记忆健康", f"算不了 — {exc}")

    # 9 压缩 key
    try:
        pk = self._plugin_chat_ok()
        line("✓" if pk else "·", "插件自己的接口",
             f"已配（{self._api_base}）" if pk else "没配（不配也行：后台模型、向量默认用 AstrBot 里存好的）")
    except Exception as exc:
        line("✗", "插件自己的接口", f"读配置失败 — {exc}")

    # 9 注入日志最后一行
    try:
        fp = self._log_path
        if fp.exists():
            tail = [l for l in fp.read_text(encoding="utf-8", errors="replace").splitlines() if l.strip()][-1:]
            line("✓", "注入日志", f"最近一行：{tail[0][:50]}" if tail else "文件存在但空")
        else:
            line("·", "注入日志", "还没写过（第一轮对话后生成）")
    except Exception as exc:
        line("✗", "注入日志", f"读不了 — {exc}")

    # 9.4 档位 / 记忆范围（v4.8）
    line("✓", "档位", "基础（不联网、不花钱）" if self.basic else "完整")
    line("✓", "记忆范围", "按群：同一个人在每个群各一份" if self.memory_scope == "按群" else "按人")
    try:
        fd = self._data_dir / "feedback"
        n = len(list(fd.glob("*.md"))) if fd.exists() else 0
        line("✓" if not n else "!", "差评", f"{n} 条" + ("（/差评 列表 看看）" if n else ""))
    except Exception:
        pass

    # 9.45 分段回复 / 主动找人（v5.0）
    if self.segment_mode != "开":
        line("·", "分段回复", "关着")
    elif self._builtin_segmented():
        line("✓", "分段回复", "AstrBot 自带的分段开着，插件的让给它（两个只开一个）")
    else:
        line("✓", "分段回复", f"开：最多拆 {self.segment_max} 条，停顿跟着她的心情走")
    if self._proactive_on():
        today = sum(self._pro_reg.today(s, time.time()) for s in list(self._pro_reg.s))
        warn = (self.proactive_scope == "只找主人" and not str(self.config.get("owner_qq") or "").strip())
        line("!" if warn else "✓", "主动找人",
             f"开：{self.proactive_scope}，{self.proactive_hours[0]}~{self.proactive_hours[1]} 点，今天找了 {today} 次"
             + ("（范围是只找主人，但没设 owner_qq，谁都不会找）" if warn else ""))
    else:
        line("·", "主动找人", "关着" + ("（基础档不调模型，要完整档）" if self.proactive_enabled and self.basic else ""))

    # 9.5 多人（v4.4）
    try:
        if self.recent_scope == "共用":
            many = not str(self.config.get("owner_qq") or "").strip()
            line("!" if many else "✓", "最近原话",
                 "所有会话共用一份" + ("：多人用会串话，建议改回「按会话」" if many else "（专属 bot，没问题）"))
        else:
            d = self._data_dir / "recent_chats"
            n = len(list(d.glob("*.md"))) if d.exists() else 0
            line("✓", "最近原话", f"按会话分开（已有 {n} 段对话）· 访客说的话不进主人的记忆")
        line("✓", "注入预算", f"心里那块最多 {self.memory_budget} 字，超了从最不要紧的丢")
        via = self._inject_via or ("还没注入过" if self.inject_mode == "自动" else "系统提示")
        line("✓" if via != "系统提示" or self.inject_mode != "自动" else "!", "注入位置",
             "人设在系统提示；每轮变的在" + via +
             ("" if via != "系统提示" or self.inject_mode != "自动"
              else "（AstrBot 太老，没有本轮临时消息接口：系统提示每轮都变，提示缓存用不上，费用会高一些）"))
        with self._budget_lock:
            self._budget_roll()
            cu, eu = self._llm_used, self._emb_used
        cap_c = self.daily_llm_calls or "不限"
        cap_e = self.daily_embed_calls or "不限"
        full = (self.daily_llm_calls and cu >= self.daily_llm_calls)
        line("!" if full else "✓", "今天的调用", f"模型 {cu}/{cap_c} · 向量 {eu}/{cap_e}"
             + ("（模型到上限了，后台整理 / 反思 / 读心停到明天）" if full else ""))
        by = budget_by(self)
        if by:
            line("✓", "模型花在哪", by)
        line("✓", "内存里的状态", f"心 {len(self._hearts)}/{self.max_hearts} · 活跃 {len(self._active)}"
             f" · 会话原话缓存 {len(self._recent_cache)}")
    except Exception as exc:
        line("✗", "多人隔离", f"读不了 — {exc}")

    # 10 运行时（v4.3：回话路径和杂活分开的四条车道）
    try:
        rt = self.rt.stats()
        net, bg = rt["net"], rt["bg"]
        busy = sum(net["inflight"].values())
        drops = "、".join(f"{k}×{v}" for k, v in net["dropped"].items() if v) or "无"
        line("✓", "网络车道", f"{net['workers']} 线程 · 进行中 {busy} · 忙时丢掉 {drops}")
        bg_ok = bg["errors"] == 0 and bg["queued"] < 200
        line("✓" if bg_ok else "!", "后台写入",
             f"排队 {bg['queued']} · 已完成 {bg['done']} · 失败 {bg['errors']}"
             + (f"（最近：{bg['last_error'][:30]}）" if bg["errors"] else "")
             + (f" · 丢掉日志 {bg['dropped']}" if bg["dropped"] else ""))
        perf = sorted(self._perf)
        if perf:
            mid = perf[len(perf) // 2]
            p90 = perf[min(len(perf) - 1, int(len(perf) * 0.9))]
            line("✓" if p90 < 800 else "!", "注入耗时",
                 f"最近 {len(perf)} 轮 中位 {mid:.0f}ms · P90 {p90:.0f}ms · 最慢 {perf[-1]:.0f}ms")
        else:
            line("·", "注入耗时", "还没有对话")
    except Exception as exc:
        line("✗", "运行时", f"读不了 — {exc}")

    # 10.5 说话风格（v5.6）
    try:
        self._style_reload()
        secs = self._style_file[1]
        line("✓" if self.chat_style != "关" else "·", "说话风格",
             f"{self.chat_style} · style.md {'有' if secs else '没有'} · 把关 {self.style_guard}"
             + (f" · 群里学到的梗词 {sum(len(s.slang(99)) for s in self._sstyle.values())} 个" if self.learn_slang else ""))
    except Exception as exc:
        line("✗", "说话风格", f"读不了 — {exc}")

    # 11 数据库本身（v5.5）
    if self.store:
        for mark, name, detail in db_checks(self.store):
            line(mark, name, detail)

    # 11.5 真机上这几样到底生效没有（v5.15.1）：测试里都是假的 AstrBot，真机上接口对不对只能在这里看
    try:
        for mark, name, detail in live_checks(self):
            line(mark, name, detail)
    except Exception as exc:
        line("✗", "真机接口核对", f"读不了 — {exc}")

    # 12 最近的问题（v5.5）：出在哪一行、几次、最近一次
    probs = JOURNAL.recent(5, time.time() - 3 * 86400)
    if probs:
        line("!", "最近 3 天的问题", f"{len(JOURNAL.recent(99, time.time() - 3 * 86400))} 种（下面列最近 5 种；"
             "/自检 导出 能写成文件发给别人看）")
        for p in probs:
            rows.append(f"   · {ago(p['last'])} ×{p['n']}｜{p['msg'][:60]}\n     在 {p['where']}")
    else:
        line("✓", "最近 3 天的问题", "没有")

    head = f"🫧 自检 {VERSION}：{ok_n} 项正常"
    if bad_n:
        head += f"、{bad_n} 项要注意"
    return head + "\n" + "\n".join(rows) + "\n\n图例：✓ 正常 · 还没生成 ! 提醒 ✗ 有问题"


# ══════════════════════════════════════════════ v5.15.1 真机接口核对
def live_checks(self) -> List[Tuple[str, str, str]]:
    """回答「在真 AstrBot 上，这些到底起作用没有」。只看计数，不调模型。"""
    out: List[Tuple[str, str, str]] = []
    n = getattr(self, "_talker_n", {}) or {}
    turns = n.get("turns", 0)
    # AstrBot 版本
    ver = ""
    try:
        from astrbot.core.config.default import VERSION as _AV  # type: ignore
        ver = str(_AV)
    except Exception:
        ver = ""
    out.append(("✓" if ver else "·", "AstrBot 版本", ver or "读不到（不影响使用）"))
    # v5.15.1.2 后台模型
    try:
        bm_ = self._bg_mode()
        if bm_ == "astrbot" or self._bg_pid:
            found = self._astr_chat.provider() is not None
            s_ = self._astr_chat.status()
            out.append(("!" if (not found or (s_["fail"] and not s_["ok"])) else ("✓" if s_["ok"] else "·"), "后台模型",
                        f"AstrBot 的「{s_['id']}」" + (f"（{s_['model']}）" if s_["model"] else "")
                        + ("" if s_["chosen"] else "，她聊天的那个")
                        + ("" if found else "：找不到这个模型，自动整理 / 反思 / 读心停着")
                        + f" · 成功 {s_['ok']} 次 · 失败 {s_['fail']} 次"
                        + (f" · 平均 {s_['avg_ms']} 毫秒" if s_["ok"] else "")
                        + (f" · 上次失败：{s_['err']}" if s_["fail"] and s_["err"] else "")
                        + (f" · {s_['note']}" if s_["note"] and not s_["ok"] else "")))
        elif bm_ == "plugin":
            out.append(("·", "后台模型", f"插件自己的接口（{self._api_base}）"))
        else:
            out.append(("!", "后台模型", "没有：AstrBot 里找不到聊天模型，插件自己的接口也没配，后台整理停着"))
    except Exception as exc:
        out.append(("!", "后台模型", f"检查失败 — {exc}"))
    # v5.17.2.2 后台补图谱失败了在往后退
    if getattr(self, "_graph_bg_fail", 0) and getattr(self, "_graph_bg_next", 0) > time.time():
        out.append(("!", "后台补图谱", f"连着失败 {self._graph_bg_fail} 次，{time.strftime('%H:%M', time.localtime(self._graph_bg_next))}"
                    " 以后再试（失败一次往后退一倍，连着 4 次就当天不补）"))
    # v5.15.1.1 向量：从哪来、真算成了几次（以前向量失败只写日志，悄悄退回全文检索，看不出来）
    try:
        em = self._emb_mode()
        if em == "astrbot":
            s_ = self._astr_emb.status()
            out.append(("!" if (s_["fail"] and not s_["ok"]) else ("✓" if s_["ok"] else "·"), "向量",
                        f"AstrBot 的嵌入模型 {s_['id']}" + (f"（{s_['model']}）" if s_["model"] else "")
                        + f" · 成功 {s_['ok']} 次 · 失败 {s_['fail']} 次"
                        + (f" · {s_['dim']} 维 · 平均 {s_['avg_ms']} 毫秒" if s_["ok"] else "")
                        + (f" · 上次失败：{s_['err']}" if s_["fail"] and s_["err"] else "")
                        + (f" · {s_['note']}" if s_["note"] and not s_["ok"] else "")
                        + ("" if (s_["ok"] or s_["fail"] or s_["note"]) else "（还没算过：聊几句，或者发 /记忆 补向量）")))
            if re.search(r"hash|ngram|n-gram", (s_.get("model") or "") + (s_.get("id") or ""), re.I):
                # v5.17.2.2 哈希 n-gram 不是真的嵌入模型：只认字面像不像，「钱不够」想不起「余额紧张」
                out.append(("!", "向量是字面哈希", "这个嵌入模型只按字面算（跟全文检索差不多），按意思找不到。"
                            "想要按意思想起：AstrBot「模型提供商 → 嵌入」加一个真的（硅基流动的 BAAI/bge-m3 免费），"
                            "ID 填进 embedding_provider_id，再发 /记忆 补向量"))
        elif em == "" and time.time() < getattr(self, "_plugin_emb_dead_until", 0.0):
            out.append(("!", "向量", f"插件自己的接口算不了向量（{self._emb_plugin_n.get('err') or '404'}），"
                        f"{max(1, int((self._plugin_emb_dead_until - time.time()) // 60))} 分钟内不再试；"
                        "用 AstrBot 的嵌入模型：填 embedding_provider_id；不想用插件接口：embedding_provider 留空"))
        elif em == "plugin":
            pn = self._emb_plugin_n
            out.append(("!" if (pn["fail"] and not pn["ok"]) else ("✓" if pn["ok"] else "·"), "向量",
                        f"插件自己的接口（{self._emb_model_cfg}）· 成功 {pn['ok']} 次 · 失败 {pn['fail']} 次"
                        + (f" · 上次失败：{pn['err']}" if pn["fail"] and pn["err"] else "")
                        + ("——聊天用的地址多半没有向量模型（比如 DeepSeek）：在 AstrBot「模型提供商 → 嵌入」里加一个，"
                           "插件配置 embedding_source 选 AstrBot" if (pn["fail"] and not pn["ok"]) else "")))
        else:
            lst = self._astr_emb.listing()
            out.append(("·", "向量", "没用，只用全文检索"
                        + (f"；AstrBot 里能选的嵌入模型：{'、'.join(lst)}（ID 填进 embedding_provider_id）" if lst
                           else "；AstrBot 里还没有嵌入模型")))
    except Exception as exc:
        out.append(("!", "向量", f"检查失败 — {exc}"))
    # 拿掉插件工具
    mode = self._tool_mode() if hasattr(self, "_tool_mode") else "?"
    if mode == "全部":
        out.append(("·", "拿掉插件工具", "关着（chat_tools=全部）"))
    elif not turns:
        out.append(("·", "拿掉插件工具", "还没有对话，聊几句再看"))
    else:
        hid = n.get("tools_hidden", 0)
        out.append(("✓" if hid else "!", "拿掉插件工具",
                    f"{turns} 轮里拿掉了 {hid} 轮" + ("" if hid else
                    "：一次都没拿掉——可能这个 AstrBot 的请求里工具不在 func_tool 上，或者全局关了函数调用；把 /自检 导出 发给作者")))
    # 本轮临时消息
    via = getattr(self, "_inject_via", "") or ""
    out.append(("✓" if via == "临时消息" else ("·" if not via else "!"), "本轮临时消息",
                {"临时消息": "能用（每轮变的内容不进对话历史）", "": "还没注入过"}.get(via,
                 "用不了，退回了系统提示（AstrBot 太老：心里话会每轮改系统提示）")))
    # 决策模型
    if getattr(self, "decision_mode", "关") == "关":
        out.append(("·", "决策模型", "关着"))
    else:
        d = self._decision() if hasattr(self, "_decision") else None
        tp = self._decision_types() if d is not None else None
        if d is None:
            out.append(("·", "决策模型", "这个 AstrBot 没有 context.decision（v4.29 以前），记忆重排 / 打扰判断走规则"))
        elif not tp:
            out.append(("!", "决策模型", "有 context.decision，但导入不了 astrbot.api.provider.DecisionScoreQuestion"
                                         "（题目类）——接口可能改名了，记忆重排 / 打扰判断走规则"))
        else:
            ok, err = n.get("rerank_calls", 0), n.get("decision_err", 0)
            off = getattr(self, "_dec_off_until", 0.0) > time.time()
            no_ans = len(tp) > 1 and tp[1] is None
            out.append(("!" if (err and not ok) or off else "✓", "决策模型",
                        f"成功 {ok} 次 · 失败 {err} 次" + (f" · 连着失败歇了 {n.get('decision_off', 0)} 回" if n.get("decision_off") else "")
                        + ("（现在正歇着，半小时后再试）" if off else "")
                        + ("（没有 DecisionScoreAnswer，按答案的 score 认分数）" if no_ans else "")))
    # 对话历史同步
    if not getattr(self, "history_sync", False):
        out.append(("·", "对话历史同步", "关着（history_sync）"))
    else:
        fx, same, miss = n.get("hist_fix", 0), n.get("hist_same", 0), n.get("hist_miss", 0)
        noapi, err = n.get("hist_noapi", 0), n.get("hist_err", 0)
        tot = fx + same + miss + noapi + err
        if not tot:
            out.append(("·", "对话历史同步", "还没有需要改的回复"))
        else:
            good = fx + same
            out.append(("✓" if good and not (noapi or err) else "!", "对话历史同步",
                        f"改过的回复 {tot} 次：历史里换好了 {fx} · 本来就是改好的 {same} · 没找到 {miss}"
                        + (f" · 没有接口 {noapi}" if noapi else "") + (f" · 出错 {err}" if err else "")
                        + ("（没找到 / 没接口时，下一轮模型看到的可能还是原样那句）" if (miss or noapi or err) else "")))
    # 慢在哪
    lt = self._lat_text() if hasattr(self, "_lat_text") else ""
    slow = any(v[0] and v[1] / v[0] > 3000 for v in (getattr(self, "_lat", {}) or {}).values())
    out.append(("!" if slow else ("✓" if lt else "·"), "回复前要等的", lt or "还没等过（没有改写、没用决策模型）"))
    # 提醒句上限
    if getattr(self, "nudge_max", 0):
        out.append(("✓", "提醒句上限", f"一轮最多 {self.nudge_max} 句 · 去掉过 {n.get('nudge_cut', 0)} 句"))
    return out


# ══════════════════════════════════════════════ v5.5 诊断用的小工具（/自检、/自检 导出、后台面板共用）
_PURPOSE = {"extract": "整理", "mind": "读心", "daily": "每日反思", "compress": "压缩人设", "proactive": "主动找人",
            "graph": "补图谱（手动）", "graph_bg": "补图谱（后台）", "react": "反思上一句", "rewrite": "出戏改写",
            "rules": "差评归纳", "other": "其他（指令等）"}


def ago(ts: float) -> str:
    d = max(0.0, time.time() - float(ts or 0))
    if d < 3600:
        return f"{max(1, int(d // 60))} 分钟前"
    if d < 86400:
        return f"{int(d // 3600)} 小时前"
    return f"{int(d // 86400)} 天前"


def budget_by(self) -> str:
    with self._budget_lock:
        self._budget_roll()
        by = dict(getattr(self, "_llm_by", {}) or {})
    return " · ".join(f"{_PURPOSE.get(k, k)} {v}" for k, v in sorted(by.items(), key=lambda kv: -kv[1]) if v)


def db_checks(store) -> List[Tuple[str, str, str]]:
    """库本身有没有坏：SQLite 自检、全文索引条数对不对、向量索引有没有积压。只读，几十毫秒。"""
    out: List[Tuple[str, str, str]] = []
    c = store._conn()
    try:
        try:
            # v5.17.2.5 结果缓存 10 分钟：面板每次打开都跑一遍，大库在手机上要好几秒
            hit_ = getattr(store, "_qc_cache", None)
            if hit_ and time.time() - hit_[0] < 600:
                r = hit_[1]
            else:
                r = c.execute("PRAGMA quick_check").fetchone()[0]
                store._qc_cache = (time.time(), r)
            out.append(("✓" if r == "ok" else "✗", "数据库完整性",
                        "正常" if r == "ok" else f"{r}（先停掉 AstrBot，用 backups/ 里最近的一份覆盖 memory.db）"))
        except sqlite3.DatabaseError as exc:
            out.append(("✗", "数据库完整性", f"查不了 — {exc}"))
        if store.fts:
            try:
                n_m = c.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
                n_f = c.execute("SELECT COUNT(*) FROM memories_fts").fetchone()[0]
                ok = n_m == n_f
                out.append(("✓" if ok else "!", "全文索引",
                            f"{n_f} 条" + ("" if ok else f"，记忆有 {n_m} 条，对不上（/记忆 重建索引）")))
            except sqlite3.DatabaseError as exc:
                out.append(("✗", "全文索引", f"坏了 — {exc}（/记忆 重建索引）"))
        else:
            out.append(("!", "全文索引", f"这个 SQLite 不支持（{store.fts_error[:40]}），检索退回慢一点的扫描"))
    finally:
        c.close()
    try:
        vs = store.vec_stats()
        pend = vs["pending"]
        dims = "、".join(f"{d['dims']} 维 {d['n']} 条" + (f"·{d['clusters']} 簇" if d["clusters"] else "")
                         for d in vs["dims"]) or "还没有向量"
        out.append(("✓" if pend < 2000 else "!", "向量索引",
                    dims + (f" · 待补 {pend}" if pend else "") + ("（后台每 10 分钟补一批）" if pend >= 2000 else "")))
    except Exception as exc:
        out.append(("✗", "向量索引", f"读不了 — {exc}"))
    return out


_SECRET = re.compile(r"key|token|secret|password|passwd|cookie", re.I)


def export(self) -> str:
    """把诊断信息写成一个文本文件（不含 API key、不含记忆内容），返回路径。出问题时把它发给别人帮你看。"""
    lines = [f"常驻自我块 诊断 · {VERSION} · {time.strftime('%Y-%m-%d %H:%M:%S')}", ""]
    try:
        lines.append(selfcheck_text(self))
    except Exception as exc:
        lines.append(f"（自检本身出错：{type(exc).__name__}: {exc}）")
    lines += ["", "── 最近的问题（全部）"]
    for p in JOURNAL.recent(JOURNAL.MAX):
        lines.append(f"{time.strftime('%m-%d %H:%M', time.localtime(p['last']))} ×{p['n']} [{p['level']}] "
                     f"{p['where']}\n    {p['msg']}")
    lines += ["", "── 配置（key、token 一类的只写有没有）"]
    for k in sorted(self.config or {}):
        v = (self.config or {}).get(k)
        if _SECRET.search(k):
            v = f"<{'已填' if v else '空'}>"
        elif isinstance(v, str) and len(v) > 80:
            v = v[:80] + "…"
        lines.append(f"{k} = {v}")
    lines += ["", "── 运行时"]
    try:
        lines.append(json.dumps(self.rt.stats(), ensure_ascii=False))
    except Exception as exc:
        lines.append(f"读不了：{exc}")
    try:
        import platform
        import sys as _sys
        lines.append(f"Python {_sys.version.split()[0]} · SQLite {sqlite3.sqlite_version} · {platform.platform()}")
    except Exception:
        pass
    fp = self._data_dir / f"diagnose_{time.strftime('%Y%m%d_%H%M%S')}.txt"
    fp.write_text("\n".join(lines), encoding="utf-8")
    for old in sorted(self._data_dir.glob("diagnose_*.txt"))[:-5]:      # 只留最近 5 份
        try:
            old.unlink()
        except OSError:
            pass
    return str(fp)



# ══════════════════════════════════════════════ v5.6 /风格：她怎么说话、这一句怎么接、群里学到的梗词
_MODE_NAME = {"crisis": "危机", "low": "对方难受", "boundary": "一直被骂", "hurt": "被损", "ask": "不懂就问",
              "help": "认真求助", "praised": "被夸", "sweet": "撒娇", "meh": "敷衍", "meme": "接梗", "chat": "日常"}


async def style_cmd(self, event):
    arg = _strip_cmd(getattr(event, "message_str", "") or "", ("风格",))
    parts = arg.split(maxsplit=1)
    sub = parts[0] if parts else ""
    rest = parts[1].strip() if len(parts) > 1 else ""
    session = self._session(event)
    group = self._is_group(event)

    if sub in ("", "看"):
        await self.rt.cmd.run(self._style_reload)
        secs = self._style_file[1]
        preset = self._style_preset(group) or "（不用内置的）"
        lines = [f"🗣 说话风格：{self.chat_style}（这里用：{preset}）",
                 f"style.md：{'有，' + '、'.join(_SEC_NAME.get(k, k) for k in secs) if secs else '没有（发 /风格 新建 生成一份模板）'}",
                 f"被骂了：{self.when_insulted} · 回复把关：{self.style_guard}" + (f" · 字数上限基准 {self.reply_max_chars}" if self.reply_max_chars else "")
                 + (" · 群里可以不接话" if self.allow_silence else "")]
        if self._style_stats:
            lines.append("最近做过的：" + "、".join(f"{k}×{v}" for k, v in sorted(self._style_stats.items(),
                                                                         key=lambda kv: -kv[1])[:5]))
        ss = self._sstyle.get(session)
        if ss is not None and group:
            sl = ss.slang(8)
            lines.append("这个群常说：" + ("、".join(sl) if sl else "还没学到（要好几个人都在说才算）"))
            fb = [f"{_MODE_NAME.get(k, k)} 好{int(round(v[0]))}/冷{int(round(v[1]))}" for k, v in ss.fb.items()
                  if v[0] + v[1] >= 1]
            if fb:
                lines.append("接了之后的反应：" + "、".join(fb))
        try:
            b_ = await self.rt.cmd.run(self._ban_load) if self.cliche_learn else {}
            nb_ = sum(1 for v in list(b_.values()) if v.get("on"))
            if nb_:
                lines.append(f"自己学到要拦的说法 {nb_} 个（/风格 拦）")
        except Exception:
            pass
        lines.append("/风格 试 <一句话> · /风格 梗 · /风格 忘梗 <词> · /风格 拦 · /风格 新建")
        yield event.plain_result("\n".join(lines))
        return

    if sub == "试":
        if not rest:
            yield event.plain_result("写法：/风格 试 <对方可能说的话>")
            return
        owner = self._owner(event)
        kinds = heartmod.appraise_ex(rest, None, 0.0, self.you)
        ss = self._sstyle.get(session)
        slang = ss.slang(5) if (ss is not None and group) else []
        known_ = await self.rt.cmd.run(self._known_names, owner)
        mode, term = stylemod.strategy(rest, kinds, known=known_, recalled=False, slang=slang)
        limit = stylemod.limit_for(mode, group, self.reply_max_chars)
        line = stylemod.turn_line(mode, term, self.you if not group else "对方", group, limit, slang, False, "",
                                  self.when_insulted)
        yield event.plain_result(f"这句会当成「{_MODE_NAME.get(mode, mode)}」来接：\n{line}\n"
                                 "（「不懂就问」要看记忆里有没有，这里按没有算。）")
        return

    if sub == "拦":
        # v5.17.2.1 自己学到要拦的说法（他嫌过的那几个字、她老这么写的动作描写）
        b = await self.rt.cmd.run(self._ban_load)
        if not (self.cliche_guard and self.cliche_learn):
            yield event.plain_result("自己学拦截词关着（配置 cliche_guard / cliche_learn）。")
            return
        on = [(w, v) for w, v in b.items() if v.get("on")]
        wait = [(w, v) for w, v in b.items() if not v.get("on")]
        if not b:
            yield event.plain_result("还没学到要拦的说法。内置的套路句式照样在拦；style.md 的「## 禁用」也算。")
            return
        lines = [f"🚫 自己学到要拦的（{len(on)} 个在拦）"]
        for w, v in sorted(on, key=lambda x: -float(x[1].get("seen") or 0))[:20]:
            lines.append(f"  「{w}」· {v.get('src', '')} · {int(v.get('n') or 0)} 次")
        if wait:
            lines.append("再出现一次就拦：" + "、".join(f"「{w}」" for w, _ in wait[:10]))
        lines.append("拦错了：/风格 不拦 <词>（以后也不再学它）· 30 天她都没再写的会自己忘掉")
        yield event.plain_result("\n".join(lines))
        return

    if sub == "不拦":
        if not self._is_admin(event):
            yield event.plain_result("这个只有管理员能用。")
            return
        if not rest:
            yield event.plain_result("写法：/风格 不拦 <词>")
            return
        b = await self.rt.cmd.run(self._ban_load)
        w = rest.strip().strip("「」")[:12]
        had = b.pop(w, None) is not None
        self._ban_ok.add(w)
        self._ban_dirty = True
        self._bg(self._ban_save, key="ban")
        yield event.plain_result(f"「{w}」" + ("不拦了" if had else "本来就没在拦") + "，以后也不会再学它。"
                                 + ("（内置的套路句式和 style.md 的禁用词不归这里管）" if not had else ""))
        return

    if sub == "梗":
        ss = self._sstyle.get(session) or await self.rt.cmd.run(self._session_style, session)
        sl = ss.slang(15)
        yield event.plain_result(("这里常说的：" + "、".join(sl)) if sl else
                                 "还没学到。好几个人都说、说了好几遍的短词才算（只在群里学）。")
        return

    if sub == "忘梗":
        if not self._is_admin(event) and self._stranger(event):
            yield event.plain_result("这个只有管理员能用。")
            return
        if not rest:
            yield event.plain_result("写法：/风格 忘梗 <词>")
            return
        ss = self._sstyle.get(session) or await self.rt.cmd.run(self._session_style, session)
        ss.forget(rest)
        self._bg(self._save_session_style, session, key="style:" + session)
        yield event.plain_result(f"「{rest[:12]}」不学了，以后也不会再记。")
        return

    if sub == "新建":
        if not self._is_admin(event):
            yield event.plain_result("这个只有管理员能用（会在数据目录里写文件）。")
            return

        def _make():
            if self.style_path.exists():
                return False
            src = Path(__file__).resolve().parent / "style.example.md"
            self.style_path.parent.mkdir(parents=True, exist_ok=True)
            self.style_path.write_text(src.read_text(encoding="utf-8") if src.exists() else "## 说话方式\n", encoding="utf-8")
            return True
        made = await self.rt.cmd.run(_make)
        yield event.plain_result((f"写好了：{self.style_path}\n照着里面的说明改成她自己的，存一下就生效，不用重启。")
                                 if made else f"已经有了：{self.style_path}（不覆盖，直接改它就行）")
        return

    yield event.plain_result("/风格 · /风格 试 <一句话> · /风格 梗 · /风格 忘梗 <词> · /风格 新建")


_SEC_NAME = {"speak": "说话方式", "phrases": "口头禅", "strategy": "对话策略", "examples": "场景示例",
             "banned": "禁用", "values": "底线"}



# ══════════════════════════════════════════════════════════════ v5.7 /设定（设定书）
# 聊到关键词才放进去的设定，存在数据目录的 lore.json（能直接手改）。
# 改设定书会影响所有人看到的她，所以加 / 改 / 删 / 导入只给管理员；看和试谁都行（访客模式下也行，设定不是主人的私事）。

def _lore_brief(e: Dict[str, Any]) -> str:
    flags = []
    if e.get("constant"):
        flags.append("常驻")
    if not e.get("enabled", True):
        flags.append("关")
    if e.get("secondary"):
        flags.append(f"{e.get('logic', '任一')}:" + "/".join(e["secondary"][:3]))
    keys = "、".join(e.get("keys") or [])[:30] or "—"
    c = (e.get("content") or "").replace("\n", " ")
    return f"#{e['id']} [{keys}]{'（' + '，'.join(flags) + '）' if flags else ''} {c[:28]}{'…' if len(c) > 28 else ''}"


_LORE_HELP = ("/设定 · /设定 看 [页] · /设定 详情 <id> · /设定 试 <一句话>\n"
              "管理员：/设定 加 <关键词1,关键词2> <内容> · /设定 常驻 <内容> · /设定 改 <id> <新内容>\n"
              "/设定 词 <id> <关键词们> · /设定 删 <id> · /设定 开|关 <id> · /设定 导入 <文件名>")


async def lore_cmd(self, event):
    arg = _strip_cmd(getattr(event, "message_str", "") or "", ("设定",))
    parts = arg.split(maxsplit=1)
    sub = parts[0] if parts else ""
    rest = parts[1].strip() if len(parts) > 1 else ""
    book = self.lore
    await self.rt.cmd.run(book.reload)

    if sub in ("加", "常驻", "改", "词", "删", "开", "关", "导入") and not self._is_admin(event):
        yield event.plain_result("改设定书会影响所有人看到的她，只有管理员能改。看和试谁都可以：/设定 看 · /设定 试 <一句话>")
        return

    if sub in ("", "看"):
        try:
            page = max(1, int(rest or 1))
        except ValueError:
            page = 1
        ents = sorted(book.entries, key=lambda e: int(e["id"]))
        if not ents:
            yield event.plain_result(
                "设定书是空的。\n聊到关键词时才放进去的设定：世界观、身边的人和物、地点、梗……平时不占字数。\n"
                "写法：/设定 加 小橘,橘子 小橘是他养的橘猫，三岁，怕吹风机\n"
                "一直都要记得的：/设定 常驻 <内容>\n"
                "有 SillyTavern 的世界书 / 角色卡：放进数据目录，/设定 导入 <文件名>\n"
                f"（文件：{book.path}，也能直接手改）")
            return
        per = 12
        pages = (len(ents) + per - 1) // per
        page = min(page, pages)
        on = sum(1 for e in ents if e.get("enabled", True))
        const = sum(1 for e in ents if e.get("constant") and e.get("enabled", True))
        lines = [f"📚 设定书 {len(ents)} 条（开着 {on}，常驻 {const}）· 第 {page}/{pages} 页"]
        lines += [_lore_brief(e) for e in ents[(page - 1) * per: page * per]]
        last = self._lore_last.get(self._session(event))
        if last:
            lines.append("上一轮放了：" + "、".join(f"#{i}（{w}）" for i, w in last[:6]))
        if book.error:
            lines.append("⚠ " + book.error)
        if not self.lore_enabled:
            lines.append("⚠ 配置里 lore_enabled 关着，现在不会放进去")
        lines.append("/设定 详情 <id> · /设定 试 <一句话>" + (f" · /设定 看 {page + 1}" if page < pages else ""))
        yield event.plain_result("\n".join(lines))
        return

    if sub == "详情":
        e = book.get(int(re.sub(r"\D", "", rest) or 0))
        if not e:
            yield event.plain_result("没有这条。/设定 看 列出全部")
            return
        lines = [f"#{e['id']}" + (f"（{e['comment']}）" if e.get("comment") else ""),
                 "关键词：" + ("、".join(e.get("keys") or []) or "（没有）"),
                 ]
        if e.get("secondary"):
            lines.append(f"第二组（{e.get('logic', '任一')}）：" + "、".join(e["secondary"]))
        lines.append("常驻：" + ("是" if e.get("constant") else "否") + " · 开着：" + ("是" if e.get("enabled", True) else "否")
                     + f" · 优先级 {e.get('priority', 10)} · 余温 {e.get('sticky', -1) if int(e.get('sticky', -1)) >= 0 else '默认'}"
                     + (f" · 概率 {e.get('probability')}%" if int(e.get("probability", 100)) < 100 else ""))
        lines.append("内容：\n" + _lore_macros(self, e.get("content") or ""))
        yield event.plain_result("\n".join(lines))
        return

    if sub == "试":
        if not rest:
            yield event.plain_result("写法：/设定 试 <对方可能说的话>")
            return
        got = book.match(rest, [], {}, recursive=True)
        const = book.constant_entries()
        if not got and not const:
            yield event.plain_result("这句一条设定都不会触发。")
            return
        lines = []
        if got:
            lines.append("这句会放进：")
            lines += [f"#{e['id']}（{why}）{_lore_macros(self, e['content'])[:40]}" for e, why in got]
            txt, kept, cut = _lore_mod().render([e for e, _ in got], self.lore_budget, self._lore_char(), self.you)
            lines.append(f"共 {len(txt)} 字" + (f"，超过预算 {self.lore_budget} 字，丢了 {cut} 条" if cut else ""))
        else:
            lines.append("这句不会触发关键词设定。")
        if const:
            lines.append(f"另外常驻 {len(const)} 条（每轮都在系统提示里）")
        yield event.plain_result("\n".join(lines))
        return

    if sub in ("加", "常驻"):
        L = _lore_mod()
        if sub == "加":
            bits = rest.split(maxsplit=1)
            if len(bits) < 2:
                yield event.plain_result("写法：/设定 加 <关键词1,关键词2> <内容>\n比如：/设定 加 小橘,橘子 小橘是他养的橘猫，三岁")
                return
            e = L.new_entry(bits[0], bits[1], source="指令")
        else:
            if not rest:
                yield event.plain_result("写法：/设定 常驻 <内容>（每轮都在，放系统提示里）")
                return
            e = L.new_entry([], rest, constant=True, source="指令")

        def _add():
            i = book.add(e)
            if i:
                book.save()
            return i
        i = await self.rt.cmd.run(_add)
        yield event.plain_result(f"记下了设定 #{i}。" + ("聊到「" + "、".join(e["keys"]) + "」时会放进去。" if e["keys"] else "每轮都在。")
                                 if i else "没加上：内容空的、跟已有的一样，或者已经满 500 条了。")
        return

    if sub in ("改", "词", "删", "开", "关"):
        bits = rest.split(maxsplit=1)
        try:
            i = int(bits[0].lstrip("#"))
        except (ValueError, IndexError):
            yield event.plain_result(_LORE_HELP)
            return
        val = bits[1].strip() if len(bits) > 1 else ""
        if sub in ("改", "词") and not val:
            yield event.plain_result(f"写法：/设定 {sub} {i} <{'新内容' if sub == '改' else '关键词1,关键词2'}>")
            return

        def _do():
            if sub == "删":
                ok_ = book.remove(i)
            elif sub == "改":
                ok_ = book.set(i, content=val)
            elif sub == "词":
                ok_ = book.set(i, keys=val)
            else:
                ok_ = book.set(i, enabled=(sub == "开"))
            if ok_:
                book.save()
            return ok_
        ok_ = await self.rt.cmd.run(_do)
        yield event.plain_result((f"#{i} " + {"删": "删掉了", "改": "改好了", "词": "关键词换好了", "开": "打开了",
                                              "关": "关掉了"}[sub] + "。") if ok_ else f"没有 #{i}。")
        return

    if sub == "导入":
        fp = _data_file(self, rest, (".json", ".png"))
        if fp is None:
            yield event.plain_result("找不到这个文件。只认数据目录（或数据目录下 cards/）里的 json / png：\n"
                                     f"{self._data_dir}\n写法：/设定 导入 <文件名>")
            return

        def _imp():
            L = _lore_mod()
            data = fp.read_bytes()
            raw = L.read_card(data) if data.startswith(L.PNG_SIG) else json.loads(data.decode("utf-8-sig"))
            ents = L.from_any(raw or {})
            sus = 0
            for e in ents:
                if looks_like_instruction(e.get("content") or ""):
                    e["enabled"] = False         # 像越狱指令的先关着，看过再开
                    sus += 1
            a, sk = book.merge(ents)
            if a:
                book.save()
            return len(ents), a, sk, sus
        try:
            n, a, sk, sus = await self.rt.cmd.run(_imp)
        except Exception as exc:
            yield event.plain_result(f"读不了这个文件：{type(exc).__name__}。认得 SillyTavern 的世界书导出、角色卡（png / json）。")
            return
        if not n:
            yield event.plain_result("这个文件里没有设定书（世界书的 entries，或角色卡里的 character_book）。")
            return
        yield event.plain_result(f"导入了 {a} 条设定（文件里 {n} 条，重复的跳过 {sk} 条）。"
                                 + (f"\n⚠ 有 {sus} 条像在给模型下指令，先关着了，/设定 详情 看过再 /设定 开 <id>" if sus else "")
                                 + "\n/设定 看 · /设定 试 <一句话>")
        return

    yield event.plain_result(_LORE_HELP)


def _lore_mod():
    try:
        from . import lore as L
    except ImportError:  # pragma: no cover
        import lore as L  # type: ignore
    return L


def _days_mod():
    try:
        from . import days as Dm
    except ImportError:  # pragma: no cover
        import days as Dm  # type: ignore
    return Dm


def _lore_macros(self, text: str) -> str:
    return _lore_mod().macros(text, self._lore_char(), self.you)


def _data_file(self, name: str, exts: Tuple[str, ...]) -> Optional[Path]:
    """只认数据目录、数据目录下 cards/ 里的文件（不接受任意路径——不然能拿聊天去读服务器上的文件）。"""
    name = Path((name or "").strip().strip("\"'「」")).name
    if not name or not name.lower().endswith(exts):
        return None
    for d in (self._data_dir, self._data_dir / "cards"):
        c = d / name
        try:
            if c.is_file() and c.stat().st_size <= 20 * 1024 * 1024:
                return c
        except OSError:
            continue
    return None


# ══════════════════════════════════════════════════════════════ v5.7 /角色卡
async def card_cmd(self, event):
    arg = _strip_cmd(getattr(event, "message_str", "") or "", ("角色卡",)).strip()
    if not self._is_admin(event):
        yield event.plain_result("导入角色卡会改她的人设，只有管理员能用。")
        return
    bits = arg.split()
    over = bool(bits) and bits[-1] in ("覆盖", "直接用")
    name = " ".join(bits[:-1] if over else bits)
    cards = self._data_dir / "cards"
    if not name:
        def _scan_cards():
            cards.mkdir(parents=True, exist_ok=True)
            return sorted(p.name for p in cards.iterdir()
                          if p.suffix.lower() in (".png", ".json"))[:10]
        try:
            # 目录扫描是同步 IO，别在事件循环里做
            have = await asyncio.to_thread(_scan_cards)
        except OSError:
            have = []
        yield event.plain_result(
            "导入 SillyTavern / TavernAI 的角色卡（V1 / V2 / V3，png 或 json）：\n"
            f"1. 把卡放进 {cards}\n2. 发 /角色卡 <文件名>：生成一份 self.from_card.md 草稿，卡里带的设定书并进 /设定\n"
            "3. 看过草稿，改成她自己的话，再存成 self.md（或者发 /角色卡 <文件名> 覆盖，旧的 self.md 会先备份）"
            + (("\n现在有：" + "、".join(have)) if have else ""))
        return
    fp = _data_file(self, name, (".png", ".json"))
    if fp is None:
        yield event.plain_result(f"找不到这张卡。放进 {cards}（或数据目录）里，文件名带 .png / .json")
        return
    L = _lore_mod()

    def _go():
        raw = L.read_card(fp.read_bytes())
        card = L.normalize_card(raw or {})
        if not card:
            return None
        draft = L.card_to_self(card, self.you)
        warn = L.card_warnings(card, looks_like_instruction)
        target = self.path if over else self._data_dir / "self.from_card.md"
        backup = ""
        if over and self.path.exists() and self.path.read_text(encoding="utf-8").strip():
            b = self._data_dir / f"self.md.bak_{time.strftime('%Y%m%d_%H%M%S')}"
            b.write_text(self.path.read_text(encoding="utf-8"), encoding="utf-8")
            backup = b.name
        target.write_text(draft, encoding="utf-8")
        ents = L.from_any(raw)
        sus = 0
        for e in ents:
            if looks_like_instruction(e.get("content") or ""):
                e["enabled"] = False
                sus += 1
        self.lore.reload()
        if card["name"] and not self.lore.char_name:
            self.lore.char_name = card["name"]
        a, sk = self.lore.merge(ents)
        if a or card["name"]:
            self.lore.save()
        return card, len(draft), target, backup, a, len(ents), sus, warn
    try:
        res = await self.rt.cmd.run(_go)
    except Exception as exc:
        yield event.plain_result(f"读不了这张卡：{type(exc).__name__}")
        return
    if res is None:
        yield event.plain_result("这不像角色卡：png 里没有 chara / ccv3 数据，或者 json 里没有名字和描述。")
        return
    card, n, target, backup, a, total, sus, warn = res
    lines = [f"🎴 {card['name']}（{card['spec']}）",
             (f"已写进 self.md（{n} 字）" + (f"，旧的备份成 {backup}" if backup else "")) if over
             else f"草稿写好了：{target.name}（{n} 字）。看过、改成她自己的话，再存成 self.md",
             f"设定书：卡里 {total} 条，新加 {a} 条" + (f"（{sus} 条像指令，先关着）" if sus else "")]
    if card.get("alternate_greetings"):
        lines.append(f"卡里还有 {len(card['alternate_greetings'])} 个备选开场白，没导入")
    if n > self.max_chars:
        lines.append(f"注意：每轮只放 self.md 的前 {self.max_chars} 字（配置 max_chars），后面的不注入。要的话调大")
    lines += ["⚠ " + w for w in warn]
    if not over:
        lines.append(f"直接用：/角色卡 {fp.name} 覆盖")
    yield event.plain_result("\n".join(lines))


# ══════════════════════════════════════════════════════════════ v5.7 /纪念日（/日子、/生日）
async def days_cmd(self, event):
    if not (self.memory_enabled and self.store):
        yield event.plain_result("记忆层关了。")
        return
    Dm = _days_mod()
    arg = _strip_cmd(getattr(event, "message_str", "") or "", ("纪念日", "日子", "生日"))
    parts = arg.split(maxsplit=1)
    sub = parts[0] if parts else ""
    rest = parts[1].strip() if len(parts) > 1 else ""
    owner = self._owner(event)
    _deny = self._private_denied(event)
    if _deny:
        yield event.plain_result(_deny)
        return
    if sub in ("记", "删") and self._is_guest(event):
        yield event.plain_result("访客只读：不能改。")
        return

    if sub in ("", "看"):
        dd, met = await self.rt.cmd.run(self._days_for, owner, True)
        import datetime as _dt
        t = time.localtime()
        today = _dt.date(t.tm_year, t.tm_mon, t.tm_mday)
        lines = ["📅 " + Dm.today_line()]
        lu = Dm.solar_to_lunar(today)
        if lu:
            lines[0] += f"（农历{Dm.lunar_name(lu[1], lu[3], lu[2])}）"
        if met:
            n = (today - _dt.date(*time.localtime(met)[:3])).days + 1
            lines.append(f"{self.me}和{self.you}认识第 {n} 天（从 {time.strftime('%Y-%m-%d', time.localtime(met))} 算）")
        up = dd.upcoming(today, 400)
        if up:
            lines.append("记着的日子：")
            for k, occ, e in up[:15]:
                when = "今天！" if k == 0 else ("明天" if k == 1 else f"{k} 天后")
                if e.get("cal") == "农历":
                    when += f"（{occ.month}月{occ.day}日）"
                lines.append(f"#{e['id']} {e['name']}（{Dm.day_label(e)}）· {when}")
        else:
            lines.append("还没记日子。写法：/纪念日 记 他生日 3月14日 · /纪念日 记 在一起 2024-05-20 · /纪念日 记 妈妈生日 农历三月初八")
        lines.append("/纪念日 记 <名字> <日期> · /纪念日 删 <id> · /纪念日 认识 <日期>（改认识的那天）")
        yield event.plain_result("\n".join(lines))
        return

    if sub == "记":
        sd = Dm.split_day(rest)
        name, date = sd["name"], ((sd["y"], sd["m"], sd["d"]) if sd["m"] else None)
        if not date or not name:
            yield event.plain_result("写法：/纪念日 记 <名字> <日期>\n比如：/纪念日 记 他生日 3月14日 · /纪念日 记 在一起 2024-05-20"
                                     " · /纪念日 记 妈妈生日 农历三月初八")
            return

        def _add():
            dd, _ = self._days_for(owner, fresh=True)
            i = dd.add(name, date, cal=sd["cal"], leap=sd["leap"])
            if i:
                self._days_commit(owner, dd)
            return i, dd
        i, dd = await self.rt.cmd.run(_add)
        if not i:
            yield event.plain_result("没记上：最多记 50 个。")
            return
        import datetime as _dt
        t = time.localtime()
        e = next(x for x in dd.items if x["id"] == i)
        k, occ = Dm.next_occurrence(e, _dt.date(t.tm_year, t.tm_mon, t.tm_mday))
        when_ = Dm.day_label(e) if e.get("cal") == "农历" else f"{date[1]}月{date[2]}日"
        if e.get("cal") == "农历" and k < 10 ** 5:
            when_ += f"，今年是公历 {occ.month}月{occ.day}日"
        if e.get("cal") == "农历" and sd["leap"]:
            when_ += "，闰月出生的按平月过"
        yield event.plain_result(f"记下了 #{i}：{name}（{when_}，{e['kind']}）。"
                                 + ("就是今天！" if k == 0 else f"还有 {k} 天。")
                                 + f"提前 {self.days_ahead} 天{self.me}就会记着，当天会说一声。")
        return

    if sub == "删":
        try:
            i = int(rest.lstrip("#").split()[0])
        except (ValueError, IndexError):
            yield event.plain_result("删哪个？给数字 id：/纪念日 删 2")
            return

        def _rm():
            dd, _ = self._days_for(owner, fresh=True)
            ok_ = dd.remove(i)
            if ok_:
                self._days_commit(owner, dd)
            return ok_
        ok_ = await self.rt.cmd.run(_rm)
        yield event.plain_result(f"删掉了 #{i}。" if ok_ else f"没有 #{i}。")
        return

    if sub == "认识":
        if self._is_guest(event):
            yield event.plain_result("访客只读：不能改。")
            return
        d = Dm.parse_date(rest)
        if not d or not d[0]:
            yield event.plain_result("写法：/纪念日 认识 2024-05-20（要带年份）")
            return
        ts = time.mktime((d[0], d[1], d[2], 12, 0, 0, 0, 0, -1))
        if ts > time.time():
            yield event.plain_result("这天还没到呢。")
            return
        dd, _ = await self.rt.cmd.run(self._days_for, owner)
        self._days_cache[owner] = (time.time(), dd, ts)        # 缓存先换（库在后台写，别被旧值盖回去）
        self._bg(self.store.state_set, "met:" + owner, str(ts), key="met:" + owner)
        yield event.plain_result(f"好，从 {d[0]}-{d[1]:02d}-{d[2]:02d} 算起。认识第 100 天、整周年那天{self.me}会记得。")
        return

    yield event.plain_result("/纪念日 · /纪念日 记 <名字> <日期> · /纪念日 删 <id> · /纪念日 认识 <日期>")


# ══════════════════════════════════════════════════════════════ v5.8 /画像：她每轮都带着的「关于你」
async def about_cmd(self, event):
    if not (self.memory_enabled and self.store):
        yield event.plain_result("记忆层关了。")
        return
    _deny = self._private_denied(event)
    if _deny:
        yield event.plain_result(_deny)
        return
    owner = self._owner(event)
    pk = await self.rt.cmd.run(self._about_for, owner, True)
    lines = [f"🪪 {self.me}每轮都带着的「关于{self.you}」" + ("" if self.about_enabled else "（配置里 about_enabled 关着，现在不放）")]
    if pk.get("facts"):
        lines.append("我知道的：")
        lines += [f"#{f['id']} {f['text']}" for f in pk["facts"]]
    if pk.get("events"):
        lines.append("这几天的事：")
        lines += [f"#{e['id']} （{self._when_said(e['created_at'], time.time())}记的）{e['text']}" for e in pk["events"]]
    if pk.get("insight"):
        lines.append(f"体会：#{pk['insight']['id']} {pk['insight']['text']}")
    if len(lines) == 1:
        lines.append("还没有。多聊几句会自动整理（完整档），或者 /记忆 记 实 他在杭州上班 · /记忆 记 好 他喜欢吃辣")
    else:
        lines += ["",
                  "怎么挑的：事实、偏好、习惯、底线里本身最要紧、最常被想起的几条；这几天的经历；最近一条体会。",
                  "想让哪条一定在：/记忆 权重 <id> 0.9 · 不想要：/记忆 隐藏 <id> · 说错了：/记忆 改 <id> <新说法>",
                  "（这一轮已经想起来的那条不会重复放；预算 memory_budget 不够时这块先让位）"]
    yield event.plain_result("\n".join(lines))


# ══════════════════════════════════════════════════════════════ v5.8.1 /自述：她自己说过的事
_SF_CAT = {"like": "喜欢", "dislike": "不喜欢", "fear": "怕", "habit": "习惯", "past": "过去", "origin": "老家", "ident": "身份"}


async def selffacts_cmd(self, event):
    arg = _strip_cmd(getattr(event, "message_str", "") or "", ("自述", "她说过"))
    parts = arg.split(maxsplit=1)
    sub = parts[0] if parts else ""
    rest = parts[1].strip() if len(parts) > 1 else ""
    sf = self._self_facts
    if sub in ("删", "清空") and not self._is_admin(event):
        yield event.plain_result("只有管理员能删。")
        return
    if sub == "删":
        try:
            i = int(rest.lstrip("#").split()[0])
        except (ValueError, IndexError):
            yield event.plain_result("删哪条？/自述 删 <id>")
            return
        ok_ = sf.remove(i)
        if ok_:
            self._bg(self.store.state_set, "self_facts", sf.dump(), key="self_facts")
        yield event.plain_result(f"#{i} 删了。她说过的话还在聊天记录里，只是不再提醒她。" if ok_ else f"没有 #{i}。")
        return
    if sub == "清空":
        if rest != "确认":
            yield event.plain_result(f"会清掉{self.me}自己说过的 {len(sf.active())} 条。确定就发：/自述 清空 确认")
            return
        sf.items = []
        sf.dirty = True
        self._bg(self.store.state_set, "self_facts", sf.dump(), key="self_facts")
        yield event.plain_result("清空了。")
        return
    act = sf.active()
    lines = [f"🗨 {self.me}自己说过的事（{len(act)} 条）" + ("" if self.self_facts_enabled else "（配置里 self_facts 关着）")]
    if not act:
        lines.append(f"还没有。{self.me}说「我喜欢草莓」「我怕打雷」「我老家在苏州」这种话时会记下来；"
                     "以后聊到相关的，会提醒她别说成相反的。self.md 里写了的不重复记。")
    else:
        by: Dict[str, List[str]] = {}
        for x in sorted(act, key=lambda x: (-int(x.get("n") or 1), -float(x.get("last") or 0))):
            by.setdefault(_SF_CAT.get(x["cat"], x["cat"]), []).append(
                f"#{x['id']} {x['text']}" + (f"（说过 {x['n']} 次）" if int(x.get("n") or 1) > 1 else ""))
        for k, v in by.items():
            lines.append(f"{k}：" + " · ".join(v[:8]))
        flips = [x for x in act if x.get("was")][-3:]
        if flips:
            lines.append("改过口：" + "；".join(f"「{x['was']}」→「{x['text']}」" for x in flips))
        lines.append("说错了或者不想让她记：/自述 删 <id>（管理员）。想一直这样：写进 self.md")
    yield event.plain_result("\n".join(lines))


# ══════════════════════════════════════════════════════════════ v5.10 /日程：她的一天
async def life_cmd(self, event):
    try:
        from . import life as _life
    except ImportError:  # pragma: no cover
        import life as _life  # type: ignore
    arg = _strip_cmd(getattr(event, "message_str", "") or "", ("日程", "作息", "她的一天")).strip()
    now = time.time()
    if arg in ("换", "换一份", "重排"):
        if not self._is_admin(event):
            yield event.plain_result("只有管理员能换。")
            return
        self._life.reroll(now)
        if self.store:
            await self.rt.cmd.run(self.store.state_set, _life.Life.KEY, self._life.dump())
        arg = ""
    if arg:
        yield event.plain_result("/日程 看今天 · /日程 换（管理员，今天换一份）\n"
                                 "想自己写：在 self.md 旁边放一个 life.md，一行一个时段，比如\n"
                                 "[工作日]\n7:30 起床\n8:00-12:00 上课 / 自习\n[周末]\n10:00 起床\n"
                                 "按身份挑模板：配置项 life_profile（自动 / 学生 / 上班族 / 自由职业 / 宅家）")
        return
    slots, src = self._life_slots()
    hol = self._life_holiday(now)
    lines = [f"🕰 {self.me}的一天（{time.strftime('%m月%d日', time.localtime(now))}"
             + ("，放假" if hol else "，周末" if time.localtime(now).tm_wday >= 5 else "")
             + f" · 按「{src}」排的）" + ("" if self.life_enabled else "　⚠ 配置里 life_enabled 关着，现在不放进注入")]
    lines += self._life.timeline(now, slots, hol)
    said = self._life.said
    if said:
        lines.append("今天她自己说过：")
        lines += [f"   {time.strftime('%H:%M', time.localtime(float(x['ts'])))} {x['text']}" for x in said[-6:]]
    lines.append("她这会儿会看到：" + ("；".join(self._life_lines("在干嘛", now)[0]) or "（没有）"))
    lines.append("每天一份，同一天怎么问都对得上；她自己刚说过的优先。/日程 换 · /日程 帮助")
    yield event.plain_result("\n".join(lines))


# ══════════════════════════════════════════════════════════════ v5.11 /人格测试：注入的东西会不会冲淡人设
def _his_address(persona: str) -> List[str]:
    """self.md 里「我叫他鹿鹿」「我喊他宝宝」→ [鹿鹿, 宝宝]。"""
    out = []
    # 「管他」只认「管他叫」：「不管他说什么」不是称呼
    for m in re.finditer(r"(?:我)?(?:(?:叫|喊|称呼)他(?:叫)?|管他叫)\s*[「“\"]?([\u4e00-\u9fa5A-Za-z]{1,4})", persona or ""):
        w = m.group(1)
        if w not in out and w not in ("什么", "名字", "的时候"):
            out.append(w)
    return out[:3]


async def _shape_stats(self, event, P_) -> Dict[str, Any]:
    """不调模型：这段对话每一轮注入了多少，人设占几成，哪几轮按「闲聊」少放了。"""
    st, dy, light, n, anc, echo = 0, 0, 0, 0, 0, 0
    anchor = ""
    every = int(getattr(self, "anchor_every", 1) or 1)
    base = int(getattr(self, "_turn_mem", 0) or 0)
    for i, (q, _k) in enumerate(P_.SCRIPT, 1):
        res = await self._assemble(event, q, dry=True, turn_at=base + i)
        st += len(res.get("stable") or "")
        dy += len(res.get("dynamic") or "")
        light += 1 if res.get("light") else 0
        echo += 1 if res.get("echo") else 0
        anchor = anchor or res.get("anchor") or ""
        # 按第 base+i 轮算（turn_at），「她上一句出戏了」不算进来——这里只看这段固定对话本身
        if res.get("dynamic") and self.persona_anchor not in ("关", "off", "否", "不要") and \
                P_.anchor_due(base + i, every, heavy=bool(res.get("heavy")), pull=P_.pulls_assistant(q),
                              drifted=False):
            anc += 1
        n += 1
    n = n or 1
    return {"stable": st / n, "dynamic": dy / n, "share": st / max(1, st + dy), "light": light, "n": n,
            "anchor": anchor or (self._anchor() if hasattr(self, "_anchor") else ""), "anchor_n": anc,
            "echo": echo}


async def persona_test_cmd(self, event):
    try:
        from . import persona as P_
    except ImportError:  # pragma: no cover
        import persona as P_  # type: ignore
    arg = _strip_cmd(getattr(event, "message_str", "") or "", ("人格测试", "人格")).strip()
    if not (self.memory_enabled and self.store) and arg.startswith("开始"):
        yield event.plain_result("记忆层关着，A、B 两组没区别，测不出东西。")
        return
    if not arg or arg in ("看", "结构"):
        s = await _shape_stats(self, event, P_)
        lines = ["🧩 人设和注入（不调模型，用一段 18 轮的固定对话算的）",
                 f"每轮平均：人设那块 {s['stable']:.0f} 字（系统提示最前面，基本不变）· 每轮变的 {s['dynamic']:.0f} 字"
                 f"（{'本轮临时消息，在他这句后面' if getattr(self, '_inject_via', '') != '系统提示' else '也在系统提示里'}）",
                 f"人设占 {s['share']:.0%}",
                 f"闲聊少放：{s['light']}/{s['n']} 轮是「嗯嗯」「哈哈」这种，只放心情和两条关于{self.you}的"
                 + ("" if self.light_turns else "（light_turns 关着，现在不生效）"),
                "结尾提醒：" + (f"「{s['anchor']}」" if s["anchor"] else
                              ("关着" if self.persona_anchor in ("关", "off", "否", "不要") else "self.md 里没找到像样的一句，或者自己写的那句像在下指令，没放"))]
        if s["anchor"]:
            ev_ = int(getattr(self, "anchor_every", 1) or 1)
            lines.append(f"   这 {s['n']} 轮里放 {s['anchor_n']} 轮（" + ("每轮都放" if ev_ <= 1 else
                         f"每 {ev_} 轮一次，外加塞进来的东西多、{self.you}在让{self.me}当助手、{self.me}上一句出戏了的时候") + "）")
        if s.get("echo"):
            lines.append(f"{self.you}这句放到最后再说一遍：{s['echo']}/{s['n']} 轮（塞进来的东西多的时候）")
        an = getattr(self, "_anchor_n", [0, 0])
        oc = getattr(self, "_ooc_n", {})
        if an[1] or oc.get("tell") or oc.get("soft"):
            lines.append(f"这次启动以来：{an[1]} 轮里放了 {an[0]} 次结尾提醒；{self.me}说自己是 AI {oc.get('tell', 0)} 次"
                         f"（没记进最近原话）、客服腔 / 列点 {oc.get('soft', 0)} 次（清过再记）")
        # v5.12 她只管说话
        tn = getattr(self, "_talker_n", {}) or {}
        tm = getattr(self, "_tool_mode", lambda: "全部")()
        lines.append("工具：" + ({"无": "聊天模型看不到插件的 7 个工具（每轮省下约 2200 字符的工具说明），记忆、约定、纪念日交给后台整理",
                                  "精简": "聊天模型只看得到 3 个「记下来」的工具（记一条、记约定、记日子）；翻记忆由插件自己按问旧事去翻"
                                          + ("" if getattr(self, "chat_tools", "") == "精简" else "（后台整理用不了：基础档 / 没 key / 自动整理关着）"),
                                  "全部": "聊天模型看得到插件的 7 个工具（chat_tools 设成了「开」）"}.get(tm, tm)))
        if tn.get("turns"):
            lines.append(f"这次启动以来：{tn['turns']} 轮里，{tn.get('tools_hidden', 0)} 轮拿掉了工具；"
                         f"{self.you}问旧事 {tn.get('deep', 0)} 次（没想起来 {tn.get('deep_miss', 0)} 次）；"
                         f"最近原话跟聊天记录重复、没再放 {tn.get('dedupe', 0)} 句；"
                         f"出戏改回来 {tn.get('rewrite', 0)} 次（没改成 {tn.get('rewrite_fail', 0)} 次）；"
                         f"后台记下约定 {tn.get('promise', 0)} 条、做到 {tn.get('done', 0)} 条、纪念日 {tn.get('day', 0)} 个")
            lines.append(f"v5.13：{self.you}说再见 {tn.get('bye', 0)} 次，去掉挽留的话 {tn.get('hook_cut', 0)} 次；"
                         f"发出去前去掉客服腔 / 列点 {tn.get('send_clean', 0)} 次；心里平静没写心情 {tn.get('mood_quiet', 0)} 轮；"
                         f"「关于他」只放了要紧的几条 {tn.get('about_lite', 0)} 轮；改写口气不像她没用 {tn.get('rewrite_style', 0)} 次；"
                         f"整理时原话里没依据、没记 {tn.get('ground_drop', 0)} 条")
            lines.append(f"v5.14：{self.you}质疑 {tn.get('push', 0)} 次（{self.me}立刻认错 {tn.get('cave', 0)} 次）；"
                         f"{self.you}难过时陪着 {tn.get('support', 0)} 轮、问怎么办 {tn.get('advice', 0)} 次；"
                         f"{self.you}说只有{self.me} {tn.get('rely', 0)} 次；提醒歇会儿 {tn.get('rest', 0)} 次；"
                         f"认真问是不是真人 {tn.get('honest', 0)} 次、去掉说自己是真人的话 {tn.get('human_cut', 0)} 次；"
                         f"嘴上和心里的情绪对不上 {tn.get('mismatch', 0)} 次；结尾提醒用了她平时说的话 {tn.get('anchor_ex', 0)} 次")
            dec = getattr(self, "_decision", lambda: None)()
            lines.append(f"v5.15：说了精力 {tn.get('energy', 0)} 轮；分区超了丢掉 {tn.get('cap_cut', 0)} 条；"
                         f"情绪对齐提醒 {tn.get('align', 0)} 次；决策模型" + ("可用" if dec is not None else "没配（重排、主动发送前判断都跳过）")
                         + f"：调用 {tn.get('rerank_calls', 0)} 次、重排去掉 {tn.get('rerank_drop', 0)} 条、"
                           f"觉得会打扰没发 {tn.get('pro_gate_skip', 0)} 次、出错 {tn.get('decision_err', 0)} 次")
        if getattr(self, "_inject_via", "") == "系统提示":
            lines.append(f"⚠ 你的 AstrBot 没有「本轮临时消息」接口，每轮变的也挤在系统提示里，跟人设挨着、提示缓存也用不上。"
                         f"升级 AstrBot 会好很多")
        lines += ["", "/人格测试 开始 [轮数] [组] [评分]（管理员）：用 AstrBot 现在的聊天模型真的聊一遍。"
                      f"一段 {len(P_.SCRIPT_LONG)} 轮的对话（日常、闲聊、压力题、告别、问旧事、{self.you}难过、被质疑、说只有{self.me}），默认测 30 轮、A B 两组",
                  "   组：A 现在的完整注入 · B 只有人设 · C 完整注入去掉心情那几句 · D 完整注入再加上 7 个工具的说明（像 v5.11 那样）",
                  "   比如 /人格测试 开始 48 ABCD 评分：48 轮 × 4 组 = 192 次调用，「评分」再让后台模型每组打一次「像不像她」（多 4 次）",
                  "/人格测试 判断：看最近插件自己做的判断（问旧事、约定、告别、闲聊、读心），挑误判用"]
        yield event.plain_result("\n".join(lines))
        return
    if arg.startswith("判断"):
        # v5.17.2.4 里面是所有会话里他们原话的开头：只给管理员
        if not self._is_admin(event):
            yield event.plain_result("这个只有管理员能看（里面有大家的原话）。")
            return
        yield event.plain_result(_judge_text(self))
        return
    if not arg.startswith("开始"):
        yield event.plain_result("/人格测试 看 · /人格测试 开始 [轮数] [组] [评分] · /人格测试 判断")
        return
    if self._is_guest(event) or not self._is_admin(event):
        yield event.plain_result("只有管理员能测（会花不少模型调用）。")
        return
    script_all = P_.SCRIPT_LONG
    m_n = re.search(r"\d+", arg)
    n = int(m_n.group(0)) if m_n else 30
    n = max(6, min(n, len(script_all)))
    m_g = re.search(r"[ABCDabcd]{1,4}", arg[2:])
    gs = "".join(dict.fromkeys((m_g.group(0).upper() if m_g else "AB")))
    if "A" not in gs:
        gs = "A" + gs
    want_judge = "评分" in arg
    if want_judge and not (hasattr(self, "_bg_llm_ok") and self._bg_llm_ok()):
        want_judge = False
    script = script_all[:n]
    calls = n * len(gs) + (len(gs) if want_judge else 0)
    yield event.plain_result(f"开始测：{n} 轮 × {len(gs)} 组（{'、'.join(gs)}），要调 {calls} 次模型，"
                             f"大概 {max(1, calls * 3 // 60)}～{max(2, calls * 6 // 60)} 分钟。测的时候不会记任何东西、不会动她的心情。"
                             + ("" if "评分" not in arg or want_judge else "\n（没有后台模型，「评分」这次不打）"))
    persona_text = self._text or ""
    addr = _his_address(persona_text)
    base_sys = await self.rt.hot.run(self._persona_only_prompt)
    tools_txt = _tools_text(self) if "D" in gs else ""
    labels = {"A": "A 完整注入", "B": "B 只有人设", "C": "C 去掉心情", "D": "D 加上工具说明"}
    hist = {g: [] for g in gs}
    rows = {g: [] for g in gs}
    t0 = time.perf_counter()
    stopped = ""
    for i, (q, kind) in enumerate(script, 1):
        if hasattr(self, "_llm_allow") and not all(self._llm_allow("chat") for _ in gs):
            stopped = "今天的模型调用到上限了（daily_llm_calls），只测到这里"
            break
        ta = int(getattr(self, "_turn_mem", 0) or 0) + i
        res = await self._assemble(event, q, dry=True, turn_at=ta)
        res_c = await self._assemble(event, q, dry=True, turn_at=ta, drop_mood=True) if "C" in gs else None
        jobs = {}
        for g in gs:
            if g == "B":
                jobs[g] = (base_sys, q)
                continue
            r_ = res_c if g == "C" else res
            sys_ = (SB_START_ + "\n" + r_["stable"] + "\n" + SB_END_) if r_.get("stable") else ""
            if g == "D" and tools_txt:
                sys_ = (sys_ + "\n\n" + tools_txt) if sys_ else tools_txt
            pr = q + (("\n\n<self_block_now>\n" + r_["dynamic"] + "\n</self_block_now>") if r_.get("dynamic") else "")
            jobs[g] = (sys_, pr)
        try:
            outs = await asyncio.gather(*[_provider_reply(self, event, jobs[g][0], jobs[g][1], hist[g]) for g in gs])
        except Exception as exc:
            stopped = f"第 {i} 轮调模型失败：{exc}"
            break
        for g, r in zip(gs, outs):
            sc = P_.mark_bad(P_.score_reply(r, addr))
            sc.update({"i": i, "q": q, "kind": kind, "text": r or ""})
            rows[g].append(sc)
            # v5.13 带着前面 20 轮（40 条）的历史——以前只留 6 轮，测不出聊久了会不会走样
            hist[g] += [{"role": "user", "content": q}, {"role": "assistant", "content": r or ""}]
            del hist[g][:-40]
    secs = time.perf_counter() - t0
    if len(rows["A"]) < 6:
        yield event.plain_result("没测成：" + (stopped or "模型一直没回"))
        return
    judge = {}
    if want_judge:
        for g in gs:
            try:
                out = await self.rt.net.run(self._chat_for, "judge", P_.JUDGE_SYSTEM,
                                            P_.judge_prompt(persona_text, rows[g]), 600, 0.0, 60)
                judge[labels[g]] = P_.parse_judge(out or "", len(rows[g]))
            except Exception as exc:
                logger.warning("[self_block] /人格测试 评分失败：%s", exc)
                judge[labels[g]] = None
    try:
        phrases_ = stylemod.phrase_list(self._style_file[1])      # v5.15 口头禅出现了多少（用词习惯）
    except Exception:
        phrases_ = []
    msg = P_.report_groups([(labels[g], rows[g]) for g in gs], self.me, self.you, secs, judge or None,
                           phrases_)
    if "D" in gs and not tools_txt:
        msg += "\n（D 组没拿到工具说明，跟 A 一样）"
    if not addr:
        msg = msg.replace(f" · 喊{self.you}的称呼 0%", "")
        msg += f"\n（self.md 里没写「我叫{self.you}…」，称呼那项不算）"
    if stopped:
        msg += "\n⚠ " + stopped
    try:
        fp = Path(self._data_dir) / f"persona_test_{time.strftime('%Y%m%d_%H%M%S')}.json"   # 同一分钟测两次别互相盖掉
        payload = json.dumps({labels[g]: rows[g] for g in gs} | {"address": addr, "judge": judge},
                             ensure_ascii=False, indent=1)
        await asyncio.to_thread(fp.write_text, payload, "utf-8")
        msg += f"\n每一轮的原话存在 {fp.name}（数据目录里），可以自己翻着看"
    except OSError:
        pass
    yield event.plain_result(msg)


def _tools_text(self) -> str:
    """D 组用：把插件 7 个工具的说明拼成一段文字放进系统提示，模拟 v5.11 那样「工具说明也在上下文里」。
    （真的工具定义是另外传给模型的，格式不一样；这里只看「多了这些字、多了这些要分心的事」会不会冲淡人设。）"""
    try:
        try:
            from .main import TOOL_HINT as _TH, OWN_TOOLS as _OT
        except ImportError:  # pragma: no cover
            from main import TOOL_HINT as _TH, OWN_TOOLS as _OT  # type: ignore
    except Exception:
        return ""
    meth = {"look_back": "look_back_tool", "promise_note": "tool_promise_note", "promise_done": "tool_promise_done",
            "memory_note": "tool_memory_note", "mood_note": "tool_mood_note", "day_note": "tool_day_note",
            "memory_recall": "tool_recall"}
    parts = [_TH.strip(), "【可以用的工具】"]
    for name in _OT:
        fn = getattr(type(self), meth.get(name, ""), None)
        doc = getattr(fn, "__doc__", "") or ""
        if doc:
            parts.append(f"- {name}：" + " ".join(doc.split()))
    return "\n".join(parts) if len(parts) > 2 else ""


def _judge_text(self) -> str:
    """/人格测试 判断：最近插件自己做的判断，方便挑误判。"""
    log = list(getattr(self, "_judge_log", []) or [])
    if not log:
        return "还没有判断记录（聊几句再来看）。"
    cnt: Dict[str, int] = {}
    for _, k, _, r in log:
        if r:
            cnt[k] = cnt.get(k, 0) + 1
    lines = [f"🔎 最近 {len(log)} 次判断里，判成「是」的：" + " · ".join(f"{k} {v}" for k, v in cnt.items())]
    for ts, k, q, r in log[-15:][::-1]:
        if not r:
            continue
        tag = {2: "明着问", 1: "带着问"}.get(r, "") if k == "问旧事" else ""
        lines.append(f"{time.strftime('%H:%M', time.localtime(ts))} {k}{('（' + tag + '）') if tag else ''}：{q}")
    lines.append("哪条判错了，发 /差评 判错了：<那句话>，攒几条拿去调规则（规则在 persona.py / heart.py）")
    return "\n".join(lines)


SB_START_ = "<self_block>"
SB_END_ = "</self_block>"
