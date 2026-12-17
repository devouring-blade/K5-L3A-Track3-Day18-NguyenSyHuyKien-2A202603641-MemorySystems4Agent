from __future__ import annotations

import unicodedata
from dataclasses import replace
from pathlib import Path

import pytest

from agent_advanced import AdvancedAgent
from agent_baseline import BaselineAgent
from config import load_config
from memory_store import (
    CompactMemoryManager,
    UserProfileStore,
    estimate_tokens,
    extract_profile_updates,
)


def norm(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def make_config(tmp_path: Path):
    """Config cô lập: state nằm trong tmp_path, ngưỡng compact nhỏ để test nhanh."""

    base = load_config(tmp_path)
    state_dir = tmp_path / "student_state"
    state_dir.mkdir(parents=True, exist_ok=True)
    return replace(base, state_dir=state_dir, compact_threshold_tokens=120, compact_keep_messages=2, live_mode=False)


# ---------------------------------------------------------------------------
# 4 test cốt lõi (CP5)
# ---------------------------------------------------------------------------


def test_user_markdown_read_write_edit(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    store = UserProfileStore(config.state_dir / "profiles")
    assert store.read_text("kien") == ""
    assert store.file_size("kien") == 0

    path = store.write_text("kien", "# User.md\n- location: Hà Nội\n- note: Hà Nội\n")
    assert path.name == "User.md" and path.parent.name == "kien"
    assert path.resolve().is_relative_to((config.state_dir / "profiles").resolve())

    # edit chỉ thay lần xuất hiện đầu tiên
    assert store.edit_text("kien", "Hà Nội", "Hội An") is True
    assert store.read_text("kien") == "# User.md\n- location: Hội An\n- note: Hà Nội\n"
    assert store.edit_text("kien", "Sài Gòn", "x") is False
    assert store.file_size("kien") == len(store.read_text("kien").encode("utf-8"))

    # upsert có cấu trúc + đọc lại từ instance mới
    store.upsert_fact("kien", "pet", "mèo tên Mướp")
    store.upsert_fact("kien", "pet", "chó tên Mực")
    fresh = UserProfileStore(config.state_dir / "profiles")
    assert fresh.facts("kien")["pet"] == "chó tên Mực"
    assert "Mướp" not in fresh.read_text("kien")

    # không thoát thư mục và không lẫn user khác hoa/thường
    with pytest.raises(ValueError):
        store.path_for("../escape")
    assert store.path_for("Kien") != store.path_for("kien")


def test_compact_trigger(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    manager = CompactMemoryManager(config.compact_threshold_tokens, config.compact_keep_messages)
    manager.append("t", "user", "Mình tên là Huy Kiên. Mình sống ở Vinh.")
    assert manager.compaction_count("t") == 0  # chưa vượt ngưỡng thì không compact

    long_texts = [f"Ghi chép buổi học số {i}: " + "nội dung kỹ thuật về agent memory " * 15 for i in range(6)]
    for text in long_texts:
        manager.append("t", "user", text)
    ctx = manager.context("t")
    assert ctx["compactions"] == manager.compaction_count("t") >= 2
    # phần recent giữ nguyên văn và đúng thứ tự
    assert ctx["messages"] == [{"role": "user", "content": t} for t in long_texts[-2:]]
    # summary kế thừa fact từ lần compact đầu và ngắn hơn phần lịch sử đã thay
    summary = norm(ctx["summary"])
    assert "huy kiên" in summary and "vinh" in summary
    replaced = sum(estimate_tokens(t) for t in long_texts[:-2])
    assert estimate_tokens(ctx["summary"]) < replaced
    # thread khác không bị ảnh hưởng
    assert manager.compaction_count("other") == 0
    assert manager.context("other") == {"messages": [], "summary": "", "compactions": 0}


def test_cross_session_recall(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    baseline = BaselineAgent(config, force_offline=True)
    advanced = AdvancedAgent(config, force_offline=True)
    teach = [
        "Chào bạn, mình tên là Huy Kiên.",
        "Mình đang sống ở Hải Phòng và làm data engineer.",
        "Mình không còn ở Hải Phòng nữa, giờ chuyển về Hà Nội rồi.",
        "Thành phố Hồ Chí Minh chỉ là nơi đi công tác thôi.",
    ]
    for turn in teach:
        baseline.reply("kien", "s1", turn)
        advanced.reply("kien", "s1", turn)

    question = "Mình tên gì, đang ở đâu và làm nghề gì?"
    # Baseline: nhớ trong cùng thread, quên ở thread mới
    same = norm(baseline.reply("kien", "s1", question)["response"])
    assert "huy kiên" in same and "hà nội" in same
    fresh_base = norm(baseline.reply("kien", "s2", question)["response"])
    assert "huy kiên" not in fresh_base and "hà nội" not in fresh_base

    # Advanced: tạo instance mới, thread mới vẫn nhớ, fact đã đính chính được thay
    restarted = AdvancedAgent(config, force_offline=True)
    answer = norm(restarted.reply("kien", "s2", question)["response"])
    assert "huy kiên" in answer and "hà nội" in answer and "data engineer" in answer
    assert "hải phòng" not in answer and "hồ chí minh" not in answer

    # user khác không thấy hồ sơ của kien
    other = norm(restarted.reply("lan", "s3", question)["response"])
    assert "huy kiên" not in other and "hà nội" not in other


def test_compact_reduces_prompt_load_on_long_thread(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    baseline = BaselineAgent(config, force_offline=True)
    advanced = AdvancedAgent(config, force_offline=True)
    advanced.reply("kien", "long", "Mình tên là Huy Kiên. Mình làm MLOps engineer.")
    baseline.reply("kien", "long", "Mình tên là Huy Kiên. Mình làm MLOps engineer.")
    for i in range(30):
        text = f"Đoạn tin dài số {i}: " + "bối cảnh vận hành pipeline và chi phí ngữ cảnh. " * 8
        baseline.reply("kien", "long", text)
        advanced.reply("kien", "long", text)

    assert advanced.compaction_count("long") > 0
    assert baseline.compaction_count("long") == 0
    assert 0 < advanced.prompt_token_usage("long") < baseline.prompt_token_usage("long") / 2
    # agent tokens (user + assistant) không phụ thuộc lịch sử nên cùng bậc độ lớn
    assert advanced.token_usage("long") < 2 * baseline.token_usage("long")
    # sau nhiều lần compact vẫn trả lời được từ hồ sơ trong thread mới
    answer = norm(advanced.reply("kien", "new", "Mình tên gì và làm nghề gì?")["response"])
    assert "huy kiên" in answer and "mlops engineer" in answer


# ---------------------------------------------------------------------------
# Ca bổ sung ngoài dataset
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "message,expected",
    [
        ("Tôi tên là Trần Minh Khoa và tôi sống ở Cần Thơ.", {"name": "Trần Minh Khoa", "location": "Cần Thơ"}),
        ("Em làm data scientist ở một ngân hàng.", {"profession": "data scientist"}),
        ("Mình nuôi hai con mèo tên Mướp.", {"pet": "mèo tên Mướp"}),
        ("Tôi thích uống trà đào.", {"favorite_drink": "trà đào"}),
        ("Mình sống ở Lào Cai.", {"location": "Lào Cai"}),
    ],
)
def test_extraction_outside_dataset(message: str, expected: dict[str, str]) -> None:
    facts = extract_profile_updates(message)
    for key, value in expected.items():
        assert facts.get(key) == value


@pytest.mark.parametrize(
    "message",
    [
        "Mình đi công tác ở Singapore tuần này.",
        "Đà Lạt chỉ là nơi mình đi du lịch.",
        "Mình có làm data scientist không?",
        "Có lúc mình đùa là sẽ chuyển sang product manager.",
        "Nhắc lại giúp mình nơi ở hiện tại.",
    ],
)
def test_noise_and_questions_do_not_create_facts(message: str) -> None:
    facts = extract_profile_updates(message)
    assert "location" not in facts and "profession" not in facts


def test_negation_without_replacement_removes_stale_fact(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    agent = AdvancedAgent(config, force_offline=True)
    agent.reply("kien", "a", "Mình đang ở Đà Lạt.")
    assert agent.profile_store.facts("kien")["location"] == "Đà Lạt"
    agent.reply("kien", "a", "Mình không còn ở Đà Lạt nữa.")
    assert "location" not in agent.profile_store.facts("kien")
    answer = norm(agent.reply("kien", "b", "Mình đang ở đâu?")["response"])
    assert "đà lạt" not in answer and "chưa có thông tin" in answer


def test_offline_benchmark_is_deterministic(tmp_path: Path) -> None:
    import benchmark

    root = Path(__file__).resolve().parents[3]
    conversations = benchmark.load_conversations(root / "lab/raw-data/advanced_long_context.json")
    base = make_config(tmp_path)
    rows = []
    for run in range(2):
        state = tmp_path / f"run{run}"
        state.mkdir()
        config = replace(base, state_dir=state, compact_threshold_tokens=600, compact_keep_messages=4)
        rows.append(benchmark.run_agent_benchmark("Advanced", AdvancedAgent(config, force_offline=True), conversations, config))
    assert rows[0] == rows[1]
    assert rows[0].recall_score > 0 and rows[0].compactions > 0
