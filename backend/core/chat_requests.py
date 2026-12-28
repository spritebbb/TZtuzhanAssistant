"""Per-persona transport receipts. Never persist a second copy of the payload."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from ..storage.db_gateway import gateway
from . import fact_sources, session_turns


class RequestConflict(ValueError):
    """An in-flight, ambiguous or invalidated send must not be run again."""


@dataclass(frozen=True)
class Receipt:
    uid: str
    key: str
    regenerate: bool
    replace_id: int
    mock: bool

    @classmethod
    def for_request(cls, uid: str, request_id: str, regenerate: bool, replace_id: int, mock: bool):
        digest = hashlib.sha256(request_id.encode("utf-8")).hexdigest()
        return cls(uid, f"chat:request:{digest}", regenerate, replace_id, mock)

    async def replay(self, session_id: str, text: str, image: str) -> dict | None:
        """Return the original result only while both the display and model rows are live."""
        from ..session.store import get_messages

        with gateway.read() as conn:
            row = conn.execute("SELECT value FROM kv_store WHERE user_id=? AND key=?",
                               (self.uid, self.key)).fetchone()
            if not row:
                return None
            state = json.loads(row[0])
            if "answer" not in state:
                raise RequestConflict("上次请求还在处理或结果尚未确认，请刷新会话")
        # Never hold the model connection across a session DB await. New sends
        # return above without loading or deserializing the conversation.
        rows = await get_messages(session_id, with_ids=True, resolved=True,
                                  request_rows=(state["source"], state["answer"]))
        by_id = {r["id"]: r for r in rows or ()}
        source = by_id.get(state["source"])
        if not source or source["role"] != "user":
            raise RequestConflict("原消息已失效，请刷新会话")
        if (self.regenerate != state["regenerate"] or self.replace_id != state["replace"]
                or self.mock != state["mock"] or (not self.regenerate and (
                    source["content"] != text or (source.get("image") or "") != image))):
            raise RequestConflict("同一请求号不能用于不同消息")
        with gateway.read() as conn:
            turn = session_turns.lookup(conn, self.uid, source)
            if turn and not conn.execute(
                "SELECT 1 FROM messages WHERE user_id=? AND id=? AND role='user'",
                (self.uid, turn["id"]),
            ).fetchone():
                raise RequestConflict("原消息已撤销，请刷新会话")
            if not state["answer"]:
                return {"content": ""}
            answer = by_id.get(state["answer"])
            if not answer or answer["role"] != "bot":
                raise RequestConflict("原回复已更换或移除，请刷新会话")
            if state.get("failed"):
                # The row can include a partial preview. Replay only the same
                # terminal notice the original SSE client received.
                return {"error": answer["content"].rsplit("\n", 1)[-1], "id": answer["id"]}
            if turn and not fact_sources._refs(conn, self.uid, "turn", turn["id"]):
                raise RequestConflict("回复来源已撤销，请刷新会话")
            return answer

    def reserve(self) -> None:
        # Reserve before the first write to sessions.db. After a crash a pending
        # receipt blocks blind repetition rather than silently repeating an action.
        with gateway.transaction() as conn:
            result = conn.execute(
                "INSERT OR IGNORE INTO kv_store(user_id,key,value) VALUES(?,?,'{}')",
                (self.uid, self.key),
            )
            if result.rowcount != 1:
                raise RequestConflict("该请求已受理，请刷新会话")

    def finish(self, source_id: int, answer_id: int, *, failed: bool = False) -> None:
        state = {"source": source_id, "answer": answer_id, "regenerate": self.regenerate,
                 "replace": self.replace_id, "mock": self.mock, "failed": failed}
        with gateway.transaction() as conn:
            result = conn.execute(
                "UPDATE kv_store SET value=? WHERE user_id=? AND key=? AND value='{}'",
                (json.dumps(state), self.uid, self.key),
            )
            if result.rowcount != 1:
                raise RequestConflict("请求状态已变化，请刷新会话")
