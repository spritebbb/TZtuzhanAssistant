"""事实的直接证据及同一轮生成的副本。键只存行号，不保留被遗忘的正文。"""
from __future__ import annotations

import json
import re
from uuid import uuid4

from ..storage.db_gateway import gateway
from .log import logger

_EPOCH = "facts:epoch"
_LINK = "facts:origin:"
_SUBJECT = re.compile(r"^(?:我|用户|对方)(?:本人)?")
_END = " \t\r\n。！!？?，,、."


class WithdrawnContext(RuntimeError):
    """准备或生成期间，本轮消费的记忆已被撤销。"""


def epoch(uid: str) -> str:
    """异步工作开始时取快照，提交时在同一写事务中再核对一次。"""
    with gateway.read() as conn:
        row = conn.execute("SELECT value FROM kv_store WHERE user_id=? AND key=?",
                           (uid, _EPOCH)).fetchone()
        return row[0] if row else ""


def _ids(raw) -> set[int]:
    try:
        values = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return set()
    if not isinstance(values, list):
        return set()
    return {v for v in values if type(v) is int and v > 0}


def _phrase(text):
    return _SUBJECT.sub("", text.strip(_END), count=1).strip()


def _supports(text, source):
    """只在提炼时实际读过的窗口内找完整短句或完整的谓语值。"""
    claim, message = _phrase(text), _phrase(source)
    if not claim or not message:
        return False
    if claim == message or (len(claim) >= 4 and claim in message):
        return True
    value = re.split(r"是|为|叫做|名叫|喜欢|偏好|住在|常用|爱喝|爱吃", claim)[-1].strip()
    return len(value) >= 3 and message.endswith(value)


def evidence(text, rows, supplied=None) -> list[int]:
    """验证用户角色及提炼窗口。旧格式只接受唯一原句，重复原句须同时处理。"""
    users = {int(r["id"]): r["content"] for r in rows
             if r["role"] == "user" and "id" in r.keys()}
    valid = _ids(supplied) & users.keys()
    if valid:
        return sorted(valid)
    matches = [mid for mid, body in users.items() if _supports(text, body)]
    return matches if len({_phrase(users[i]) for i in matches}) == 1 else []


def link(conn, uid, kind, row_id, refs):
    if row_id and refs:
        conn.execute("INSERT OR REPLACE INTO kv_store(user_id,key,value) VALUES(?,?,?)",
                     (uid, f"{_LINK}{kind}:{row_id}", json.dumps(refs)))


def _refs(conn, uid, kind, row_id):
    key = f"{_LINK}{kind}:{row_id}"
    raw = conn.execute("SELECT value FROM kv_store WHERE user_id=? AND key=?", (uid, key)).fetchone()
    return json.loads(raw[0]) if raw else []


def _unlink(conn, uid, kind, row_id):
    conn.execute("DELETE FROM kv_store WHERE user_id=? AND key=?",
                 (uid, f"{_LINK}{kind}:{row_id}"))


def needs_evidence(uid, rows):
    """旧库未能归因的窗口仍可显示，但不再接受无证据的自动提炼结果。"""
    keys = [f"{_LINK}review:{r['id']}" for r in rows if "id" in r.keys()]
    if not keys:
        return False
    marks = ",".join("?" for _ in keys)
    with gateway.read() as conn:
        return bool(conn.execute(
            f"SELECT 1 FROM kv_store WHERE user_id=? AND key IN ({marks}) LIMIT 1",
            (uid, *keys),
        ).fetchone())


def _sources(conn, uid, row):
    policy = conn.execute("SELECT source_message_ids FROM memory_policy "
                          "WHERE user_id=? AND fact_id=?", (uid, row["id"])).fetchone()
    mids = _ids(policy[0]) if policy else set()
    candidates = []
    window = _ids(row["source_message_ids"])
    if len(window) == 1:
        mids.update(window)
    elif window:
        # 旧版本写入整段对话，不能把同一天的其他消息当成直接证据。
        candidates = conn.execute(
            "SELECT id,role,content FROM messages WHERE user_id=? AND id IN "
            "(SELECT value FROM json_each(?)) AND role='user'",
            (uid, json.dumps(sorted(window))),
        ).fetchall()
        mids.update(evidence(row["content"], candidates))
    text = row["content"].strip()
    if text:
        # 无来源的老记录仅按完整正文兜底，禁止用姓名等短词全库模糊删除。
        mids.update(r[0] for r in conn.execute(
            "SELECT id FROM messages WHERE user_id=? AND role='user' AND trim(content)=?",
            (uid, text)))
    if not mids and window:
        # 仅留下需要直接证据的行号。不能根据一条无来源改写删除同一批的所有对话。
        for candidate in candidates:
            mid = candidate["id"]
            link(conn, uid, "review", mid, [mid])
    return mids


def _remove_turn(conn, uid, mid, text, targets):
    row = conn.execute("SELECT content FROM messages WHERE user_id=? AND id=? AND role='user'",
                       (uid, mid)).fetchone()
    _unlink(conn, uid, "review", mid)
    refs = _refs(conn, uid, "turn", mid)
    if refs:
        answer, first, second = refs
        conn.execute("DELETE FROM messages WHERE user_id=? AND id=? AND role='assistant'",
                     (uid, answer))
        conn.execute("DELETE FROM long_memory WHERE user_id=? AND id IN (?,?)",
                     (uid, first, second))
        targets.update({("lm", first), ("lm", second)})
        _unlink(conn, uid, "turn", mid)
    elif row:
        # 旧轮次没有编号映射。只处理与原句一致的副本和紧随其后的明确复述。
        body = row[0]
        copies = {body, "用户说：" + body}
        reply = conn.execute("SELECT id,role,content FROM messages WHERE user_id=? "
                             "AND id>? ORDER BY id LIMIT 1", (uid, mid)).fetchone()
        if reply and reply[1] == "assistant" and text and (text in reply[2] or body in reply[2]):
            conn.execute("DELETE FROM messages WHERE user_id=? AND id=?", (uid, reply[0]))
            copies.add(reply[2])
            for record in conn.execute(
                "SELECT id FROM long_memory WHERE user_id=? AND pinned=0 AND substr(content,-?)=?",
                (uid, len(reply[2]) + 2, "说：" + reply[2]),
            ):
                targets.add(("lm", record[0]))
        for copy in copies:
            targets.update(("lm", r[0]) for r in conn.execute(
                "SELECT id FROM long_memory WHERE user_id=? AND pinned=0 AND content=?", (uid, copy)))
    conn.execute("DELETE FROM messages WHERE user_id=? AND role='user' AND id=?", (uid, mid))


def _remove_lore(conn, uid, mids, text):
    # 插件可能没有加载，仍要在同一个事实事务中撤销自动条目。
    key = "plugin:shared_lore:entries"
    row = conn.execute("SELECT value FROM kv_store WHERE user_id=? AND key=?", (uid, key)).fetchone()
    if not row:
        return
    try:
        entries = json.loads(row[0])
    except (ValueError, TypeError):
        # 插件读取损坏的 JSON 也不产生模型上下文，不能阻塞事实的撤销。
        return
    if not isinstance(entries, list):
        return
    legacy = {text}
    for mid in mids:
        source = conn.execute("SELECT content FROM messages WHERE user_id=? AND id=? AND role='user'",
                              (uid, mid)).fetchone()
        if source:
            legacy.add(source[0])

    normalized = {re.sub(r"\s+", "", value).casefold() for value in legacy if value}
    remaining = []
    for entry in entries:
        if isinstance(entry, dict) and entry.get("manual") is not True:
            mid = entry.get("source_message_id")
            if type(mid) is int and mid > 0:
                if mid in mids:
                    continue
                if not conn.execute("SELECT 1 FROM messages WHERE user_id=? AND id=? AND role='user'",
                                    (uid, mid)).fetchone():
                    entry = dict(entry, needs_review=True)
            elif re.sub(r"\s+", "", str(entry.get("content", ""))).casefold() in normalized:
                continue
            else:
                # 旧版没有来源，不能按同名关键词删，也不能证明改写与被撤销项无关。
                entry = dict(entry, needs_review=True)
        remaining.append(entry)
    if remaining != entries:
        conn.execute("UPDATE kv_store SET value=? WHERE user_id=? AND key=?",
                     (json.dumps(remaining, ensure_ascii=False), uid, key))


def _remove_derived(conn, uid, mids, text, targets):
    # 手工画像与独立日历项不归事实所有。旧自动画像只做完整短句比对。
    for pid, content in conn.execute(
        "SELECT id,content FROM user_profile WHERE user_id=? AND source='llm'", (uid,)
    ).fetchall():
        links = _ids(_refs(conn, uid, "profile", pid))
        if not (mids & links or (not links and _phrase(content) == _phrase(text))):
            continue
        conn.execute("DELETE FROM profile_evolution_log WHERE user_id=? AND (old_id=? OR new_id=?)",
                     (uid, pid, pid))
        conn.execute("DELETE FROM user_profile WHERE user_id=? AND id=?", (uid, pid))
        _unlink(conn, uid, "profile", pid)
        targets.add(("profile", pid))
    for did, label in conn.execute(
        "SELECT id,label FROM important_dates WHERE user_id=?", (uid,)
    ).fetchall():
        links = _ids(_refs(conn, uid, "date", did))
        if mids & links and text and (_phrase(text) in label or label in text):
            from .relationship_events import invalidate_for_source
            invalidate_for_source(uid, "important_date", did, commit=False)
            conn.execute("DELETE FROM important_dates WHERE user_id=? AND id=?", (uid, did))
            _unlink(conn, uid, "date", did)
            targets.add(("topic", did))


def retract(conn, uid, rows):
    """由事实写事务调用。对外独立的会话档案不属于模型历史。"""
    conn.execute("INSERT OR REPLACE INTO kv_store(user_id,key,value) VALUES(?,?,?)",
                 (uid, _EPOCH, uuid4().hex))
    targets = set()
    for row in rows:
        text = row["content"].strip()
        mids = _sources(conn, uid, row)
        _remove_lore(conn, uid, mids, text)
        _remove_derived(conn, uid, mids, text, targets)
        for mid in sorted(mids):
            _remove_turn(conn, uid, mid, text, targets)
        if text:
            targets.update(("lm", r[0]) for r in conn.execute(
                "SELECT id FROM long_memory WHERE user_id=? AND pinned=0 AND content IN (?,?)",
                (uid, text, "用户说：" + text)))
            conn.execute("DELETE FROM messages WHERE user_id=? AND role='assistant' AND content=?",
                         (uid, text))
    conn.executemany("DELETE FROM long_memory WHERE user_id=? AND id=?",
                     [(uid, i) for kind, i in targets if kind == "lm"])
    if conn.execute("DELETE FROM kv_store WHERE user_id=? AND key IN "
                    "('compact_summary','compact_cursor')", (uid,)).rowcount:
        targets.add(("summary", 0))
    return targets


def purge_vectors(uid, targets):
    from .vector_store import delete
    for kind, item in targets:
        try:
            if delete(uid, kind, item):
                continue
        except Exception:
            pass
        logger.warning("[遗忘] {} 索引清理未确认，召回仍需核验来源", kind)


def _origin_specs():
    # (主记录所在表，引用记录所在表)。turn 的三个位置分别为助手回复、用户/助手长期记忆。
    return {"review": ("messages", ("messages",)),
            "profile": ("user_profile", ("messages",)),
            "date": ("important_dates", ("messages",)),
            "turn": ("messages", ("messages", "long_memory", "long_memory"))}


def bundle_links(data, kv_rows):
    """仅导出完整包含在本包中的引用，不把运行目录的 KV 整体复制出去。"""
    if "messages" not in data:
        return []
    specs = _origin_specs()
    available = {table: {r["id"] for r in data.get(table, ())}
                 for table in ("messages", "user_profile", "important_dates", "long_memory")}
    links = []
    for row in kv_rows:
        key = row["key"]
        if not key.startswith(_LINK):
            continue
        kind, _, owner = key[len(_LINK):].partition(":")
        if kind not in specs or not owner.isdecimal():
            continue
        table, targets = specs[kind]
        if int(owner) not in available[table]:
            continue
        refs = json.loads(row["value"])
        if kind == "turn":
            if len(refs) != len(targets) or any(
                    rid not in available[t] for rid, t in zip(refs, targets)):
                continue
        else:
            refs = sorted(_ids(refs) & available["messages"])
        if refs:
            links.append([kind, int(owner), refs])
    return links


def valid_links(data, links):
    """在预览期检查派生引用，拒绝越界编号、错误角色和畸形记录。"""
    if not isinstance(links, list):
        return False
    if not links:
        return True
    specs = _origin_specs()
    messages = {r["id"]: r["role"] for r in data.get("messages", ())}
    available = {t: {r["id"] for r in data.get(t, ())}
                 for t in ("user_profile", "important_dates", "long_memory", "messages")}
    seen = set()
    for item in links:
        if not isinstance(item, list) or len(item) != 3:
            return False
        kind, owner, refs = item
        if (not isinstance(kind, str) or kind not in specs or type(owner) is not int
                or owner not in available[specs[kind][0]] or (kind, owner) in seen
                or not isinstance(refs, list) or not refs or any(type(i) is not int for i in refs)):
            return False
        seen.add((kind, owner))
        if kind == "turn":
            if (len(refs) != 3 or messages.get(owner) != "user"
                    or messages.get(refs[0]) != "assistant"
                    or not set(refs[1:]) <= available["long_memory"]):
                return False
        elif any(messages.get(i) != "user" for i in refs) or (kind == "review" and refs != [owner]):
            return False
    return True


def restore_links(conn, uid, bundle, maps):
    """只信本次恢复实际插入的行，旧编号决不能指向目标库中独立存在的记录。"""
    data = bundle["data"]
    messages = maps.get("messages", {})
    if not messages:
        return
    users = {r["id"] for r in data["messages"] if r["role"] == "user"}
    for table, column in (("facts", "id"), ("memory_policy", "fact_id")):
        for row in data.get(table, ()):
            fid = maps.get("facts", {}).get(row[column])
            refs = _ids(row.get("source_message_ids"))
            if table == "memory_policy":
                refs &= users
            new = sorted(messages[i] for i in refs if i in messages)
            if fid and new:
                conn.execute(f"UPDATE {table} SET source_message_ids=? WHERE user_id=? AND {column}=?",
                             (json.dumps(new), uid, fid))
    specs = _origin_specs()
    for kind, owner, refs in bundle.get("fact_links", ()):
        if kind not in specs or type(owner) is not int or not isinstance(refs, list):
            continue
        table, targets = specs[kind]
        new_id = maps.get(table, {}).get(owner)
        if kind == "turn":
            if (owner not in users or len(refs) != 3 or refs[0] in users
                    or any(type(i) is not int for i in refs)):
                continue
            remapped = [maps.get(t, {}).get(i) for t, i in zip(targets, refs)]
            if not all(remapped):
                continue
        else:
            remapped = sorted(messages[i] for i in _ids(refs) & users if i in messages)
        link(conn, uid, kind, new_id, remapped)
