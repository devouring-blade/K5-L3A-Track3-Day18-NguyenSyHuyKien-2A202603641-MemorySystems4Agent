from __future__ import annotations

import json
import tempfile
import unicodedata
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from agent_advanced import AdvancedAgent
from agent_baseline import BaselineAgent
from config import load_config
from memory_store import estimate_tokens

COLUMNS = (
    "Agent",
    "Agent tokens only",
    "Prompt tokens processed",
    "Cross-session recall",
    "Response quality",
    "Memory growth (bytes)",
    "Compactions",
)

# Cụm từ cho thấy agent thừa nhận không có thông tin (dùng trong heuristic quality).
UNCERTAIN_MARKERS = ("chưa có thông tin", "không biết", "không nhớ", "chưa rõ")
CONCISE_TOKEN_LIMIT = 80


@dataclass
class BenchmarkRow:
    agent_name: str
    agent_tokens_only: int
    prompt_tokens_processed: int
    recall_score: float
    response_quality: float
    memory_growth_bytes: int
    compactions: int


def _norm(text: str) -> str:
    return unicodedata.normalize("NFC", text or "").casefold()


def load_conversations(path: Path) -> list[dict[str, Any]]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError(f"{path} phải là list conversation")
    return data


def recall_points(answer: str, expected: list[str]) -> float:
    """1 nếu có đủ mọi chuỗi kỳ vọng, 0.5 nếu có một phần, 0 nếu không có (expected rỗng -> 0)."""

    if not expected:
        return 0
    normalized = _norm(answer)
    hits = sum(1 for item in expected if _norm(item) in normalized)
    if hits == len(expected):
        return 1
    return 0.5 if hits else 0


def heuristic_quality(answer: str, expected: list[str]) -> float:
    """Quality 0–5 (heuristic offline, KHÔNG phải đánh giá ngữ nghĩa của LLM):

    quality = 3 * recall_points
            + 1 nếu câu trả lời không rỗng và ngắn gọn (<= 80 token ước lượng)
            + 1 nếu câu trả lời không rỗng và không chứa cụm "chưa có thông tin"/"không biết"...
    """

    if not (answer or "").strip():
        return 0.0
    score = 3 * recall_points(answer, expected)
    if estimate_tokens(answer) <= CONCISE_TOKEN_LIMIT:
        score += 1
    if not any(marker in _norm(answer) for marker in UNCERTAIN_MARKERS):
        score += 1
    return float(max(0.0, min(5.0, score)))


def run_agent_benchmark(
    agent_name: str,
    agent,
    conversations: list[dict[str, Any]],
    config,
    details: list[dict[str, Any]] | None = None,
) -> BenchmarkRow:
    """Chạy một agent qua toàn bộ suite theo giao thức trong docs/contracts.md."""

    threads: list[str] = []
    users: list[str] = []
    for conversation in conversations:
        user = conversation["user_id"]
        if user not in users:
            users.append(user)
    before = {user: agent.memory_file_size(user) for user in users}

    recall_scores: list[float] = []
    quality_scores: list[float] = []
    for conversation in conversations:
        user = conversation["user_id"]
        conv_id = conversation["id"]
        train_thread = f"{conv_id}::train"
        threads.append(train_thread)
        for turn in conversation["turns"]:
            agent.reply(user, train_thread, turn)

        for index, item in enumerate(conversation.get("recall_questions", []), start=1):
            recall_thread = f"{conv_id}::recall-{index}"  # thread mới, chưa có message
            threads.append(recall_thread)
            answer = agent.reply(user, recall_thread, item["question"])["response"]
            expected = list(item.get("expected_contains", []))  # chỉ dùng để chấm
            points = recall_points(answer, expected)
            quality = heuristic_quality(answer, expected)
            recall_scores.append(points)
            quality_scores.append(quality)
            if details is not None:
                details.append(
                    {"agent": agent_name, "conversation": conv_id, "question": item["question"],
                     "answer": answer, "recall": points, "quality": quality}
                )

    growth = sum(agent.memory_file_size(user) - before[user] for user in users)
    return BenchmarkRow(
        agent_name=agent_name,
        agent_tokens_only=sum(agent.token_usage(t) for t in threads),
        prompt_tokens_processed=sum(agent.prompt_token_usage(t) for t in threads),
        recall_score=round(sum(recall_scores) / len(recall_scores), 4) if recall_scores else 0.0,
        response_quality=round(sum(quality_scores) / len(quality_scores), 4) if quality_scores else 0.0,
        memory_growth_bytes=growth,
        compactions=sum(agent.compaction_count(t) for t in threads),
    )


def format_rows(rows: list[BenchmarkRow]) -> str:
    lines = ["| " + " | ".join(COLUMNS) + " |", "|" + "|".join(["---"] + ["---:"] * (len(COLUMNS) - 1)) + "|"]
    for row in rows:
        values = (
            row.agent_name,
            f"{row.agent_tokens_only:,}",
            f"{row.prompt_tokens_processed:,}",
            f"{row.recall_score:.3f}",
            f"{row.response_quality:.2f}",
            f"{row.memory_growth_bytes:,}",
            str(row.compactions),
        )
        lines.append("| " + " | ".join(values) + " |")
    return "\n".join(lines)


def run_suite(name: str, conversations: list[dict[str, Any]], base_config) -> tuple[list[BenchmarkRow], list[dict[str, Any]]]:
    """State tạm mới cho từng suite; tự dọn khi xong."""

    details: list[dict[str, Any]] = []
    rows = []
    with tempfile.TemporaryDirectory(prefix=f"day18-{name}-") as tmp:
        config = replace(base_config, state_dir=Path(tmp))
        for agent_name, cls in (("Baseline", BaselineAgent), ("Advanced", AdvancedAgent)):
            agent = cls(config, force_offline=True)
            rows.append(run_agent_benchmark(agent_name, agent, conversations, config, details))
    return rows, details


def main() -> None:
    root = Path(__file__).resolve().parents[2]
    config = load_config(root)
    suites = (
        ("Standard", root / "lab/raw-data/conversations.json"),
        ("Long-Context Stress", root / "lab/raw-data/advanced_long_context.json"),
    )
    print("Day18 Track3 — Memory benchmark (offline, deterministic)")
    print(
        f"Estimator: ceil(len(NFC text)/4); compact threshold={config.compact_threshold_tokens} tokens, "
        f"keep={config.compact_keep_messages} messages"
    )
    for name, path in suites:
        conversations = load_conversations(path)
        turns = sum(len(c["turns"]) for c in conversations)
        questions = sum(len(c.get("recall_questions", [])) for c in conversations)
        rows, details = run_suite(name.split()[0].lower(), conversations, config)
        print()
        print(f"## {name} ({len(conversations)} conversations, {turns} turns, {questions} recall questions)")
        print()
        print(format_rows(rows))
        print()
        print("Recall answers (Advanced):")
        for item in details:
            if item["agent"] == "Advanced":
                print(f"- [{item['conversation']}] recall={item['recall']} quality={item['quality']:.0f} :: {item['answer']}")


if __name__ == "__main__":
    main()
