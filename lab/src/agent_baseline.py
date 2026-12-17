from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from config import LabConfig, load_config
from memory_store import (
    answer_from_facts,
    estimate_tokens,
    extract_profile_updates,
    is_recall_request,
    merge_profile_facts,
)
from model_provider import build_chat_model


@dataclass
class SessionState:
    messages: list[dict[str, str]] = field(default_factory=list)
    token_usage: int = 0
    prompt_tokens_processed: int = 0


def _session_key(user_id: str, thread_id: str) -> str:
    # Tách theo cả user và thread: hai user dùng trùng tên thread không thấy lịch sử của nhau.
    return f"{user_id}\x1f{thread_id}"


class BaselineAgent:
    """Agent A: chỉ có within-session memory (lịch sử đầy đủ của thread hiện tại).

    - Không có `User.md`, không compact.
    - Mỗi lượt xử lý lại toàn bộ lịch sử thread -> prompt tăng tuyến tính theo số lượt.
    - Thread mới (kể cả cùng user) bắt đầu trống, nên quên fact dài hạn.
    """

    def __init__(self, config: LabConfig | None = None, force_offline: bool = False) -> None:
        self.config = config or load_config()
        self.force_offline = force_offline
        self.sessions: dict[str, SessionState] = {}
        self.langchain_agent = None  # live mode (bonus) không triển khai

    # ------------------------------------------------------------------
    def reply(self, user_id: str, thread_id: str, message: str) -> dict[str, Any]:
        if self.langchain_agent is not None and not self.force_offline:  # pragma: no cover - live bonus
            raise NotImplementedError("Live mode chưa được triển khai trong bài này.")
        session = self.sessions.setdefault(_session_key(user_id, thread_id), SessionState())
        result = self._reply_offline(_session_key(user_id, thread_id), message)
        result["thread_tokens"] = session.token_usage
        return result

    def _sessions_for(self, thread_id: str) -> list[SessionState]:
        suffix = "\x1f" + thread_id
        return [s for key, s in self.sessions.items() if key.endswith(suffix)]

    def token_usage(self, thread_id: str) -> int:
        return sum(s.token_usage for s in self._sessions_for(thread_id))

    def prompt_token_usage(self, thread_id: str) -> int:
        return sum(s.prompt_tokens_processed for s in self._sessions_for(thread_id))

    def compaction_count(self, thread_id: str) -> int:
        # Baseline has no compact memory.
        return 0

    def memory_file_size(self, user_id: str) -> int:
        # Baseline has no persistent memory file, so memory growth is always 0.
        return 0

    # ------------------------------------------------------------------
    def _reply_offline(self, thread_id: str, message: str) -> dict[str, Any]:
        """`thread_id` ở đây là khoá session nội bộ (user + thread)."""

        session = self.sessions.setdefault(thread_id, SessionState())
        session.messages.append({"role": "user", "content": message})

        # Prompt của lượt này = toàn bộ lịch sử thread + message hiện tại (đã nằm trong history).
        prompt_tokens = sum(estimate_tokens(m["content"]) for m in session.messages)

        if is_recall_request(message):
            facts: dict[str, str] = {}
            for previous in session.messages[:-1]:
                if previous["role"] == "user":
                    facts = merge_profile_facts(facts, extract_profile_updates(previous["content"]))
            response = answer_from_facts(facts, message, scope="cuộc trò chuyện này")
        else:
            response = "Đã ghi nhận trong phiên này."

        session.messages.append({"role": "assistant", "content": response})
        session.token_usage += estimate_tokens(message) + estimate_tokens(response)
        session.prompt_tokens_processed += prompt_tokens
        return {"response": response, "prompt_tokens": prompt_tokens, "mode": "offline"}

    def _maybe_build_langchain_agent(self):
        """Live mode là bonus; bài nộp chỉ làm phần offline bắt buộc."""

        raise NotImplementedError
