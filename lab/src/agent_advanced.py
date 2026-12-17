from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from config import LabConfig, load_config
from memory_store import (
    ALL_FIELDS,
    CompactMemoryManager,
    UserProfileStore,
    answer_from_facts,
    estimate_tokens,
    extract_profile_updates,
    is_recall_request,
)
from model_provider import build_chat_model


@dataclass
class AgentContext:
    user_id: str
    memory_path: str


def _thread_key(user_id: str, thread_id: str) -> str:
    return f"{user_id}\x1f{thread_id}"


class AdvancedAgent:
    """Agent B: ba lớp memory.

    1. within-session: recent messages của thread (trong `CompactMemoryManager`)
    2. persistent: `User.md` riêng từng user (`UserProfileStore`), đọc lại được sau khi tạo instance mới
    3. compact: summary cho phần lịch sử cũ của thread dài
    """

    def __init__(self, config: LabConfig | None = None, force_offline: bool = False) -> None:
        self.config = config or load_config()
        self.force_offline = force_offline
        self.profile_store = UserProfileStore(self.config.state_dir / "profiles")
        self.compact_memory = CompactMemoryManager(
            threshold_tokens=self.config.compact_threshold_tokens,
            keep_messages=self.config.compact_keep_messages,
        )
        self.thread_tokens: dict[str, int] = {}
        self.thread_prompt_tokens: dict[str, int] = {}
        self._thread_keys: dict[str, set[str]] = {}
        self.langchain_agent = None  # live mode (bonus) không triển khai

    # ------------------------------------------------------------------
    def reply(self, user_id: str, thread_id: str, message: str) -> dict[str, Any]:
        if self.langchain_agent is not None and not self.force_offline:  # pragma: no cover - live bonus
            raise NotImplementedError("Live mode chưa được triển khai trong bài này.")
        return self._reply_offline(user_id, thread_id, message)

    def token_usage(self, thread_id: str) -> int:
        return self.thread_tokens.get(thread_id, 0)

    def prompt_token_usage(self, thread_id: str) -> int:
        return self.thread_prompt_tokens.get(thread_id, 0)

    def memory_file_size(self, user_id: str) -> int:
        return self.profile_store.file_size(user_id)

    def compaction_count(self, thread_id: str) -> int:
        return sum(self.compact_memory.compaction_count(key) for key in self._thread_keys.get(thread_id, ()))

    def memory_context(self, user_id: str) -> AgentContext:
        return AgentContext(user_id=user_id, memory_path=str(self.profile_store.path_for(user_id)))

    # ------------------------------------------------------------------
    def _reply_offline(self, user_id: str, thread_id: str, message: str) -> dict[str, Any]:
        key = _thread_key(user_id, thread_id)
        self._thread_keys.setdefault(thread_id, set()).add(key)

        # 1-2. trích fact ổn định và ghi vào User.md (câu hỏi/nhiễu không sinh fact)
        updates = extract_profile_updates(message)
        changed = self.profile_store.apply_updates(user_id, updates) if updates else {}

        # 3. đưa lượt user vào short-term/compact memory
        self.compact_memory.append(key, "user", message)

        # 4. đo context thực sự mang vào lượt này
        prompt_tokens = self._estimate_prompt_context_tokens(user_id, thread_id)

        # 5. sinh response
        if is_recall_request(message):
            response = self._offline_response(user_id, thread_id, message)
        elif changed:
            response = "Đã cập nhật User.md: " + "; ".join(
                f"{ALL_FIELDS.get(k, k)} = {v}" for k, v in changed.items()
            ) + "."
        else:
            response = "Đã ghi nhận."

        # 6. append assistant + cộng counter
        self.compact_memory.append(key, "assistant", response)
        self.thread_tokens[thread_id] = self.thread_tokens.get(thread_id, 0) + estimate_tokens(message) + estimate_tokens(response)
        self.thread_prompt_tokens[thread_id] = self.thread_prompt_tokens.get(thread_id, 0) + prompt_tokens
        return {
            "response": response,
            "prompt_tokens": prompt_tokens,
            "profile_updates": changed,
            "mode": "offline",
        }

    def _estimate_prompt_context_tokens(self, user_id: str, thread_id: str) -> int:
        """User.md + summary + recent messages (message hiện tại đã nằm trong recent, đếm đúng một lần)."""

        context = self.compact_memory.context(_thread_key(user_id, thread_id))
        profile = self.profile_store.read_text(user_id)
        return (
            estimate_tokens(profile)
            + estimate_tokens(str(context["summary"]))
            + sum(estimate_tokens(m["content"]) for m in context["messages"])  # type: ignore[union-attr]
        )

    def _offline_response(self, user_id: str, thread_id: str, message: str) -> str:
        """Trả lời recall chỉ từ hồ sơ bền vững (giá trị hiện tại sau correction)."""

        facts = self.profile_store.facts(user_id)
        return answer_from_facts(facts, message, scope="User.md")

    def _maybe_build_langchain_agent(self):
        """Live mode là bonus; bài nộp chỉ làm phần offline bắt buộc."""

        raise NotImplementedError
