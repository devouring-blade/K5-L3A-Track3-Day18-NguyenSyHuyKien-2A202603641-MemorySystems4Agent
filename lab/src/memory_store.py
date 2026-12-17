from __future__ import annotations

import hashlib
import math
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from vi_text import find_known_locations, normalize_text, split_sentences

# Schema gợi ý (CHO SẴN): các field mà câu hỏi recall trong `lab/raw-data/` cần tới.
# Không bắt buộc lưu đúng dạng key-value này (lưu câu khẳng định nguyên văn rồi truy xuất
# theo từ khoá cũng được); tách fact thành field có cấu trúc là hướng bonus "Entity extraction".
PROFILE_FIELDS = {
    "name": "Tên",
    "location": "Nơi ở hiện tại",
    "profession": "Nghề nghiệp hiện tại",
    "response_style": "Style trả lời mong muốn",
    "interests": "Mối quan tâm kỹ thuật",
    "favorite_drink": "Đồ uống yêu thích",
    "favorite_food": "Món ăn yêu thích",
    "pet": "Thú cưng",
}

# Field phụ (không nằm trong schema gợi ý) mà mình vẫn lưu vì là preference ổn định.
EXTRA_FIELDS = {"hobbies": "Sở thích ngoài kỹ thuật"}
ALL_FIELDS = {**PROFILE_FIELDS, **EXTRA_FIELDS}

# Field dạng danh sách: gộp (union) thay vì ghi đè; giữ tối đa N phần tử gần nhất.
LIST_FIELDS = {"interests": 8, "hobbies": 6}
REMOVAL_SUFFIX = "_removed"


# ---------------------------------------------------------------------------
# Estimator (C1)
# ---------------------------------------------------------------------------


def estimate_tokens(text: str) -> int:
    """Ước lượng token xác định, dùng chung cho mọi agent và benchmark.

    - Chuỗi rỗng / chỉ có khoảng trắng -> 0.
    - Ngược lại: ceil(số ký tự sau khi chuẩn hoá NFC + gộp khoảng trắng / 4), tối thiểu 1.
    Đây chỉ là xấp xỉ (~4 ký tự/token), không phải tokenizer của provider thật.
    """

    cleaned = normalize_text(text or "")
    if not cleaned:
        return 0
    return max(1, math.ceil(len(cleaned) / 4))


# ---------------------------------------------------------------------------
# User.md store (C2)
# ---------------------------------------------------------------------------

_SAFE_USER_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_FACT_LINE = re.compile(r"^- (?P<key>[a-z_]+)(?: \([^)]*\))?: (?P<value>.*)$")
PROFILE_HEADER = "# User.md\n\n## Facts\n"


def _norm(text: str) -> str:
    return unicodedata.normalize("NFC", text or "").casefold()


@dataclass
class UserProfileStore:
    """Persistent storage for `User.md` (một file riêng cho từng user dưới `root_dir`)."""

    root_dir: Path

    def __post_init__(self) -> None:
        self.root_dir = Path(self.root_dir)

    # ---- đường dẫn ------------------------------------------------------
    def path_for(self, user_id: str) -> Path:
        """Ánh xạ user id -> `<root>/<thư mục user>/User.md`.

        Chỉ chấp nhận [A-Za-z0-9_.-], không có `..`, không dấu phân cách đường dẫn hay
        ổ đĩa. ID có chữ hoa được thêm hậu tố hash để hai ID khác nhau chỉ ở hoa/thường
        không dùng chung file trên filesystem không phân biệt hoa/thường (Windows/macOS).
        """

        if not isinstance(user_id, str) or not _SAFE_USER_ID.match(user_id) or ".." in user_id:
            raise ValueError(f"User id không an toàn: {user_id!r}")
        folder = user_id
        if user_id != user_id.lower():
            digest = hashlib.sha256(user_id.encode("utf-8")).hexdigest()[:8]
            folder = f"{user_id.lower()}~{digest}"
        root = self.root_dir.resolve()
        path = (root / folder / "User.md").resolve()
        if not path.is_relative_to(root):  # phòng thủ thêm một lớp
            raise ValueError(f"User id thoát khỏi thư mục profile: {user_id!r}")
        return path

    # ---- CRUD -----------------------------------------------------------
    def read_text(self, user_id: str) -> str:
        path = self.path_for(user_id)
        if not path.exists():
            return ""
        return path.read_text(encoding="utf-8")

    def write_text(self, user_id: str, content: str) -> Path:
        path = self.path_for(user_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        # newline="" để không đổi \n thành \r\n trên Windows -> file_size khớp số byte UTF-8.
        with path.open("w", encoding="utf-8", newline="") as handle:
            handle.write(content)
        return path

    def edit_text(self, user_id: str, search_text: str, replacement: str) -> bool:
        if not search_text:
            return False
        current = self.read_text(user_id)
        if search_text not in current:
            return False
        self.write_text(user_id, current.replace(search_text, replacement, 1))
        return True

    def file_size(self, user_id: str) -> int:
        path = self.path_for(user_id)
        return path.stat().st_size if path.exists() else 0

    # ---- helper có cấu trúc ----------------------------------------------
    def facts(self, user_id: str) -> dict[str, str]:
        return parse_profile_facts(self.read_text(user_id))

    def upsert_fact(self, user_id: str, key: str, value: str) -> None:
        """Thêm hoặc thay một dòng `- key (Nhãn): value`, giữ nguyên phần còn lại của file."""

        current = self.read_text(user_id)
        line = f"- {key} ({ALL_FIELDS.get(key, key)}): {value}"
        for existing in current.splitlines():
            match = _FACT_LINE.match(existing)
            if match and match.group("key") == key:
                if existing != line:
                    self.edit_text(user_id, existing, line)
                return
        if "## Facts" not in current:
            current = (current.rstrip() + "\n\n" if current.strip() else "") + PROFILE_HEADER
        elif not current.endswith("\n"):
            current += "\n"
        self.write_text(user_id, current + line + "\n")

    def delete_fact(self, user_id: str, key: str) -> bool:
        for existing in self.read_text(user_id).splitlines():
            match = _FACT_LINE.match(existing)
            if match and match.group("key") == key:
                return self.edit_text(user_id, existing + "\n", "")
        return False

    def apply_updates(self, user_id: str, updates: dict[str, str]) -> dict[str, str]:
        """Gộp `updates` vào hồ sơ (correction, list, style) và trả về các field đã đổi."""

        old = self.facts(user_id)
        new = merge_profile_facts(old, updates)
        changed: dict[str, str] = {}
        for key in old:
            if key not in new:
                self.delete_fact(user_id, key)
        for key, value in new.items():
            if old.get(key) != value:
                self.upsert_fact(user_id, key, value)
                changed[key] = value
        return changed


def parse_profile_facts(text: str) -> dict[str, str]:
    facts: dict[str, str] = {}
    for line in (text or "").splitlines():
        match = _FACT_LINE.match(line.strip())
        if match:
            facts[match.group("key")] = match.group("value").strip()
    return facts


# ---------------------------------------------------------------------------
# Trích fact (C2/C6)
# ---------------------------------------------------------------------------

_QUESTION_END = re.compile(
    r"(là gì|là ai|ở đâu|như thế nào|thế nào|bao nhiêu|phải không|đúng không|hay không|không nhỉ|chưa nhỉ)\s*[.!…]*$",
    re.IGNORECASE,
)
_REQUEST_START = re.compile(
    r"^(?:hãy\s+|bạn\s+)?(?:nhắc lại|tóm tắt|kể lại|cho mình biết|cho tôi biết|bạn có biết)",
    re.IGNORECASE,
)
_CLAUSE_SPLIT = re.compile(r"[,;:]|\s+(?:chứ|nhưng|dù|mặc dù|tuy nhiên)\s+", re.IGNORECASE)
_SUBJECT = r"(?:mình|tôi|em|tớ|tui)"

# --- location ---
_LOC_CUE = re.compile(
    r"(?:\bở|\btại|\bsang|chuyển về|chuyển đến|chuyển tới|chuyển vào|chuyển ra|nơi ở(?: hiện tại)?(?: của \w+)?(?: vẫn)? là)\s+$",
    re.IGNORECASE,
)
# Địa danh ngoài danh sách KNOWN_LOCATIONS: chỉ nhận cụm viết hoa sau cue cư trú rõ ràng.
_LOC_FALLBACK_CUE = re.compile(
    r"(?:sống ở|sống tại|đang ở|hiện ở|vẫn ở|\b(?:mình|tôi|em|tớ) ở|chuyển (?:về|đến|tới|sang)(?: sống)?(?: ở)?|nơi ở(?: hiện tại)? là)\s+",
    re.IGNORECASE,
)
_LOC_NOISE_BEFORE = re.compile(
    r"\b(không|chẳng|chưa|chả|đừng|lúc đầu|trước đó|trước đây|từng|đi họp|họp|công tác|du lịch|bay ra|ví dụ|giả sử|nếu)\b",
    re.IGNORECASE,
)
_LOC_REMOVE = re.compile(r"\b(không còn|chẳng còn|không|chẳng)\s+(?:sống\s+|ở\s+)*(?:ở|tại)\s+$", re.IGNORECASE)
_NOISE_AFTER = re.compile(r"^\s*(chỉ là|không phải|như ví dụ|là thông tin cũ)", re.IGNORECASE)
_INVALIDATE_PREV = re.compile(
    r"^(?:nhưng\s+)?(?:đó|cái đó|chỗ đó|nơi đó|chuyện đó|điều đó)\s+(?:chỉ là|không phải)", re.IGNORECASE
)

# --- profession ---
_ROLE_WORDS = (
    "engineer|developer|manager|scientist|analyst|designer|researcher|architect|consultant|"
    "tester|intern|administrator|admin|specialist|officer|founder|lead"
)
_ROLE = re.compile(
    r"(?<!\w)((?:[A-Za-z][A-Za-z0-9+#./-]*\s+){0,2}(?:" + _ROLE_WORDS + r"))(?!\w)"
    r"|(lập trình viên|kỹ sư(?: phần mềm| dữ liệu| hệ thống| AI| ML)?|giáo viên|giảng viên|bác sĩ|y tá|kế toán|luật sư|"
    r"nhà thiết kế|nhà nghiên cứu|sinh viên|quản lý sản phẩm|trưởng nhóm)",
    re.IGNORECASE,
)
_ASCII_STOP = {
    "sang", "cho", "thanh", "nghe", "lam", "la", "con", "van", "dang", "tu", "mot", "ve", "a", "an", "the",
    "o", "va", "hay", "voi", "nhu", "case", "role",
}
_ROLE_CUE = re.compile(r"(?:\blàm|\blà|\bsang|\bthành|\bnghề|công việc)(?:\s+(?:một|nghề|việc))?\s+$", re.IGNORECASE)
_ROLE_NOISE_BEFORE = re.compile(
    r"\b(không|chẳng|chưa|đừng|cũ|trước đây|từng|đùa|giả sử|hay là|ví dụ|nếu|nói)\b", re.IGNORECASE
)
_ROLE_REMOVE = re.compile(r"\b(không còn|chẳng còn|không|chẳng)\s+(?:làm|là)(?:\s+nghề)?\s+$", re.IGNORECASE)

# --- name / pet / drink / food ---
_NAME = re.compile(
    rf"(?:\b{_SUBJECT}\s+tên(?:\s+là)?|\btên\s+(?:của\s+)?{_SUBJECT}\s+là|gọi\s+{_SUBJECT}\s+là)\s+(.+)", re.IGNORECASE
)
_PET = re.compile(r"\bnuôi\s+(?!dưỡng)(.+)", re.IGNORECASE)
_DRINK = re.compile(
    rf"(?:đồ uống|thức uống|nước uống)\s+(?:yêu thích|ưa thích|ruột|khoái khẩu)(?:\s+(?:của|nhất của)\s+{_SUBJECT})?\s+(?:vẫn\s+)?là\s+(.+)"
    rf"|\b{_SUBJECT}\s+(?:(?:vẫn|hay|thường|rất|cũng|chỉ|đặc biệt)\s+)*(?:thích\s+)?uống\s+(.+)",
    re.IGNORECASE,
)
_FOOD = re.compile(
    rf"món(?:\s+ăn)?\s+(?:yêu thích|ưa thích|ruột|khoái khẩu)(?:\s+(?:của|nhất của)\s+{_SUBJECT})?\s+(?:vẫn\s+)?là\s+(.+)"
    rf"|\b{_SUBJECT}\s+(?:(?:vẫn|rất|cũng|đặc biệt)\s+)*thích\s+ăn\s+(.+)",
    re.IGNORECASE,
)
_VALUE_STOP = re.compile(
    r"\s+(?:như|nhưng|mỗi|vì|để|khi|lúc|rồi|cho|mà|nên|từ|và đang|và thấy)\b|[,.;!?:]", re.IGNORECASE
)

# --- interests / hobbies ---
_LIKE = re.compile(
    rf"\b{_SUBJECT}\s+(?:(?:vẫn|còn|rất|cũng|đặc biệt|đang|hay)\s+)*(?:thích|mê|đam mê)\s+(.+)", re.IGNORECASE
)
_INTEREST = re.compile(
    r"\b(?:quan tâm(?:\s+nhiều|\s+nhất)?(?:\s+(?:đến|tới|về))?|học(?:\s+thêm)?\s+về|nghiên cứu về)\s+(.+)",
    re.IGNORECASE,
)
_TECH = re.compile(
    r"\b(python|ai|ml|mlops|llm|llms|rag|agent|agents|evaluation|benchmark|memory|data|devops|cloud|java|javascript|"
    r"typescript|rust|golang|c\+\+|sql|kubernetes|docker|backend|frontend|web|nlp|react|node|markdown|"
    r"machine learning|deep learning|học máy|trí tuệ nhân tạo|computer vision|pipeline|mlops)\b",
    re.IGNORECASE,
)
_DRINK_WORDS = re.compile(r"\b(cà phê|trà|sữa|nước ép|sinh tố|bia|rượu|soda|matcha|coca|cacao|ca cao)\b", re.IGNORECASE)
_FOOD_WORDS = re.compile(r"\b(mì|phở|bún|cơm|bánh|cháo|hủ tiếu|lẩu|gỏi|nem|chả)\b", re.IGNORECASE)
_NOT_ITEM = re.compile(
    r"^(cách|câu|kiểu|style|việc|khi|nếu|không|là)\b|\b(trả lời|giải thích|trình bày|hơn là|này|đó|kia|ấy)\b",
    re.IGNORECASE,
)
_ITEM_SPLIT = re.compile(r",\s*|\s+và\s+|\s+hoặc\s+", re.IGNORECASE)
_ITEM_CUT = re.compile(r"\s+(?:vì|để|khi|hơn là|hơn|nên|nhưng)\b|[.;!?:]", re.IGNORECASE)

# --- response style ---
_STYLE_CONTEXT = re.compile(r"trả lời|giải thích|style|trình bày|bullet|văn phong|gạch đầu dòng", re.IGNORECASE)
_STYLE_TRAITS: list[tuple[str, re.Pattern[str]]] = [
    ("brevity", re.compile(r"ngắn gọn|\bgọn\b|lan man|súc tích|\bngắn\b", re.IGNORECASE)),
    ("bullet", re.compile(r"(?:(\d+)\s*)?(?:bullet|gạch đầu dòng)", re.IGNORECASE)),
    ("structure", re.compile(r"có cấu trúc", re.IGNORECASE)),
    ("clarity", re.compile(r"rõ ý|rõ ràng", re.IGNORECASE)),
    ("example", re.compile(r"ví dụ(?:\s+(thực tế|thực chiến|cụ thể))?", re.IGNORECASE)),
    ("tradeoff", re.compile(r"trade-?off|đánh đổi", re.IGNORECASE)),
    ("quant", re.compile(r"định lượng|số liệu", re.IGNORECASE)),
]


def is_question(sentence: str) -> bool:
    text = normalize_text(sentence)
    return text.endswith("?") or bool(_QUESTION_END.search(text)) or " là gì" in text.casefold()


def is_request(sentence: str) -> bool:
    """Câu yêu cầu nhắc lại/tóm tắt (có thể đứng sau một mệnh đề mở đầu như "Sang thread mới rồi, ...")."""

    return any(_REQUEST_START.search(clause) for clause in _clauses(normalize_text(sentence)))


def _clauses(sentence: str) -> list[str]:
    return [c.strip() for c in _CLAUSE_SPLIT.split(sentence) if c and c.strip()]


def _cut_value(raw: str) -> str:
    value = _VALUE_STOP.split(raw, maxsplit=1)[0]
    return normalize_text(value)


def _capitalized_words(raw: str, limit: int = 4) -> str:
    words = []
    for word in normalize_text(raw).split():
        clean = word.strip(".,;:!?\"'()")
        if not clean or not clean[0].isupper():
            break
        words.append(clean)
        if clean != word or len(words) >= limit:
            break
    return " ".join(words)


def _location_candidates(clause: str) -> list[tuple[str, int]]:
    found = list(find_known_locations(clause))
    # chuẩn hoá vị trí theo clause đã normalize
    text = normalize_text(clause)
    covered = [(pos, pos + len(name)) for name, pos in found]
    for match in _LOC_FALLBACK_CUE.finditer(text):
        start = match.end()
        if any(a <= start < b for a, b in covered):
            continue
        name = _capitalized_words(text[start:], limit=3)
        if name:
            found.append((name, start))
    return sorted(found, key=lambda item: item[1])


def _extract_location(sentence: str) -> tuple[str | None, list[str]]:
    accepted: str | None = None
    removed: list[str] = []
    clauses = _clauses(sentence)
    for idx, clause in enumerate(clauses):
        text = normalize_text(clause)
        later = clauses[idx + 1 :]
        if any(_INVALIDATE_PREV.search(normalize_text(c)) for c in later):
            continue
        for name, pos in _location_candidates(text):
            before, after = text[:pos], text[pos + len(name) :]
            if _LOC_REMOVE.search(before):
                removed.append(name)
                continue
            if not _LOC_CUE.search(before) or _LOC_NOISE_BEFORE.search(before) or _NOISE_AFTER.search(after):
                continue
            accepted = name
    return accepted, removed


def _extract_profession(sentence: str) -> tuple[str | None, list[str]]:
    accepted: str | None = None
    removed: list[str] = []
    clauses = _clauses(sentence)
    for idx, clause in enumerate(clauses):
        text = normalize_text(clause)
        if "đùa" in text.casefold():
            continue
        if any(_INVALIDATE_PREV.search(normalize_text(c)) for c in clauses[idx + 1 :]):
            continue
        for match in _ROLE.finditer(text):
            role = match.group(0)
            start = match.start()
            words = role.split()
            while len(words) > 1 and words[0].casefold() in _ASCII_STOP:
                start += len(words[0]) + 1
                words = words[1:]
            role = " ".join(words)
            before, after = text[:start], text[start + len(role) :]
            if _ROLE_REMOVE.search(before):
                removed.append(role)
                continue
            if not _ROLE_CUE.search(before) or _ROLE_NOISE_BEFORE.search(before) or _NOISE_AFTER.search(after):
                continue
            accepted = role
    return accepted, removed


def _list_items(raw: str) -> list[str]:
    if re.match(r"^\s*(?:hơn|nhất)\b", raw, re.IGNORECASE):
        return []  # "mình thích hơn là ..." là so sánh, không phải đối tượng yêu thích
    raw = _ITEM_CUT.split(raw, maxsplit=1)[0]
    items = []
    for item in _ITEM_SPLIT.split(raw):
        item = normalize_text(item).strip(" .")
        if item and len(item.split()) <= 5 and not _NOT_ITEM.search(item):
            items.append(item)
    return items


def style_traits(text: str) -> dict[str, str]:
    """Rút trait về style trả lời từ một câu/chuỗi; key = loại trait, value = cách diễn đạt chuẩn."""

    traits: dict[str, str] = {}
    for key, pattern in _STYLE_TRAITS:
        match = pattern.search(text)
        if not match:
            continue
        if key == "brevity":
            traits[key] = "ngắn gọn"
        elif key == "bullet":
            traits[key] = f"{match.group(1)} bullet" if match.group(1) else "bullet"
        elif key == "structure":
            traits[key] = "có cấu trúc"
        elif key == "clarity":
            traits[key] = "rõ ý"
        elif key == "example":
            traits[key] = f"có ví dụ {match.group(1)}" if match.group(1) else "có ví dụ"
        elif key == "tradeoff":
            traits[key] = "so sánh trade-off"
        elif key == "quant":
            traits[key] = "có số liệu"
    return traits


def extract_profile_updates(message: str) -> dict[str, str]:
    """Chuyển lời người dùng thành các fact ổn định (dict str -> str).

    - Bỏ câu hỏi và câu yêu cầu nhắc lại (không phải lời khẳng định).
    - Nơi ở / nghề: chỉ nhận khi có cue khẳng định ("ở", "sống ở", "làm", "là", "sang"...),
      bỏ khi có phủ định / thời quá khứ / nhiễu ("chỉ là nơi đi họp", "câu đùa").
      Câu phủ định rõ ("không còn ở X") sinh key `location_removed` để store xoá fact cũ
      nếu không có giá trị mới thay thế.
    - Style trả lời được lưu dạng danh sách trait chuẩn hoá.
    """

    updates: dict[str, str] = {}
    interests: list[str] = []
    hobbies: list[str] = []
    style: dict[str, str] = {}
    removed: dict[str, list[str]] = {"location": [], "profession": []}

    for sentence in split_sentences(message or ""):
        if is_question(sentence) or is_request(sentence):
            continue
        text = normalize_text(sentence)

        match = _NAME.search(text)
        if match:
            name = _capitalized_words(match.group(1))
            if name:
                updates["name"] = name

        location, loc_removed = _extract_location(text)
        removed["location"].extend(loc_removed)
        if location:
            updates["location"] = location

        profession, prof_removed = _extract_profession(text)
        removed["profession"].extend(prof_removed)
        if profession:
            updates["profession"] = profession

        match = _PET.search(text)
        if match and not re.search(r"\b(không|chưa|chẳng)\s+nuôi", text, re.IGNORECASE):
            rest = normalize_text(match.group(1))
            rest = re.sub(r"^(?:một|hai|1|2)\s+", "", rest, flags=re.IGNORECASE)
            rest = re.sub(r"^(?:bé|con|chú|cô|em|bạn)\s+", "", rest, flags=re.IGNORECASE)
            species_part, _, name_part = rest.partition(" tên ")
            species = " ".join(_cut_value(species_part).split()[:2])
            pet_name = _capitalized_words(re.sub(r"^là\s+", "", name_part), limit=2) if name_part else ""
            if species:
                updates["pet"] = f"{species} tên {pet_name}" if pet_name else species

        match = _DRINK.search(text)
        if match:
            value = _cut_value(match.group(1) or match.group(2) or "")
            if value:
                updates["favorite_drink"] = value
        match = _FOOD.search(text)
        if match:
            value = _cut_value(match.group(1) or match.group(2) or "")
            if value:
                updates["favorite_food"] = value

        like = _LIKE.search(text)
        if like:
            for item in _list_items(like.group(1)):
                if _DRINK_WORDS.search(item):
                    updates.setdefault("favorite_drink", item)
                elif _FOOD_WORDS.search(item):
                    updates.setdefault("favorite_food", item)
                elif _TECH.search(item):
                    interests.append(item)
                elif len(item.split()) <= 4:
                    hobbies.append(item)
        interest = _INTEREST.search(text)
        if interest:
            interests.extend(item for item in _list_items(interest.group(1)) if _TECH.search(item))

        if _STYLE_CONTEXT.search(text):
            style.update(style_traits(text))

    if interests:
        updates["interests"] = ", ".join(dict.fromkeys(interests))
    if hobbies:
        updates["hobbies"] = ", ".join(dict.fromkeys(hobbies))
    if style:
        updates["response_style"] = ", ".join(style.values())
    for key, values in removed.items():
        if values and key not in updates:
            updates[key + REMOVAL_SUFFIX] = ", ".join(dict.fromkeys(values))
    return updates


def _merge_list(old: str, new: str, limit: int) -> str:
    items = [x.strip() for x in old.split(",") if x.strip()] if old else []
    for item in (x.strip() for x in new.split(",")):
        if not item:
            continue
        items = [x for x in items if _norm(x) != _norm(item)] + [item]
    return ", ".join(items[-limit:])


def merge_style(old: str, new: str) -> str:
    merged = style_traits(old or "")
    for key, value in style_traits(new or "").items():
        if key in merged and key in ("bullet", "example") and value in ("bullet", "có ví dụ"):
            continue  # giữ bản cụ thể hơn ("3 bullet", "có ví dụ thực chiến")
        merged[key] = value
    order = [key for key, _ in _STYLE_TRAITS]
    return ", ".join(merged[key] for key in order if key in merged)


def merge_profile_facts(old: dict[str, str], updates: dict[str, str]) -> dict[str, str]:
    """Gộp update vào fact cũ: correction ghi đè, list gộp, style gộp theo trait."""

    result = dict(old)
    for key, value in updates.items():
        if key.endswith(REMOVAL_SUFFIX):
            field_name = key[: -len(REMOVAL_SUFFIX)]
            stale = {_norm(x.strip()) for x in value.split(",")}
            if field_name in result and _norm(result[field_name]) in stale:
                del result[field_name]
    for key, value in updates.items():
        if key.endswith(REMOVAL_SUFFIX) or not value:
            continue
        if key in LIST_FIELDS:
            result[key] = _merge_list(result.get(key, ""), value, LIST_FIELDS[key])
        elif key == "response_style":
            result[key] = merge_style(result.get(key, ""), value)
        else:
            result[key] = value
    return result


# ---------------------------------------------------------------------------
# Trả lời recall từ fact (dùng chung cho Baseline và Advanced offline)
# ---------------------------------------------------------------------------

_QUERY_FIELDS: list[tuple[str, re.Pattern[str]]] = [
    ("name", re.compile(r"\btên\b", re.IGNORECASE)),
    ("location", re.compile(r"ở đâu|nơi ở|\bsống\b|còn ở|đang ở|thành phố", re.IGNORECASE)),
    ("profession", re.compile(r"nghề|làm gì|công việc|vị trí", re.IGNORECASE)),
    ("response_style", re.compile(r"style|kiểu trả lời|cách trả lời|phong cách|trả lời", re.IGNORECASE)),
    ("favorite_drink", re.compile(r"đồ uống|thức uống|\buống\b", re.IGNORECASE)),
    ("favorite_food", re.compile(r"món ăn|\bmón\b|ăn gì", re.IGNORECASE)),
    ("pet", re.compile(r"\bnuôi\b|thú cưng|\bpet\b", re.IGNORECASE)),
    ("interests", re.compile(r"quan tâm|sở thích|thích gì|chủ đề", re.IGNORECASE)),
]
_WHO = re.compile(r"là ai|tóm tắt|về mình|giới thiệu|mô tả", re.IGNORECASE)


def is_recall_request(message: str) -> bool:
    sentences = split_sentences(message or "")
    return any(is_question(s) or is_request(s) for s in sentences)


def requested_fields(message: str) -> list[str]:
    text = normalize_text(message)
    fields = [key for key, pattern in _QUERY_FIELDS if pattern.search(text)]
    if _WHO.search(text):
        for key in ("name", "profession", "interests"):
            if key not in fields:
                fields.append(key)
    return fields


def answer_from_facts(facts: dict[str, str], message: str, scope: str = "hồ sơ") -> str:
    """Câu trả lời xác định: chỉ nêu giá trị hiện tại của các field được hỏi."""

    fields = requested_fields(message) or ["name", "location", "profession"]
    known = [f"{ALL_FIELDS[key]}: {facts[key]}" for key in fields if facts.get(key)]
    missing = [ALL_FIELDS[key].lower() for key in fields if not facts.get(key)]
    parts = []
    if known:
        parts.append("; ".join(known) + ".")
    if missing:
        parts.append(f"Mình chưa có thông tin về {', '.join(missing)} trong {scope}.")
    return " ".join(parts)


# ---------------------------------------------------------------------------
# Summary + compact memory (C3)
# ---------------------------------------------------------------------------


_STOP_KEYWORDS = {"mình", "tôi", "bạn", "nếu", "khi", "đây", "điều", "tin", "giờ", "trong", "với", "còn", "thứ"}


def _gist(text: str, max_words: int = 8, max_keywords: int = 8) -> str:
    """Đầu câu + các từ khoá có chữ hoa/chữ số (tên riêng, mốc thời gian, con số) của phần còn lại."""

    words = normalize_text(text).split()
    head = " ".join(words[:max_words])
    if len(words) <= max_words:
        return head
    keywords: list[str] = []
    for word in words[max_words:]:
        clean = word.strip(".,;:!?\"'()")
        if (
            clean
            and (any(ch.isdigit() for ch in clean) or any(ch.isupper() for ch in clean))
            and clean.casefold() not in _STOP_KEYWORDS
            and clean not in keywords
            and clean not in head
        ):
            keywords.append(clean)
        if len(keywords) >= max_keywords:
            break
    return head + " …" + (f" [{' '.join(keywords)}]" if keywords else "")


def render_summary(facts: dict[str, str], notes: list[str]) -> str:
    lines = []
    if facts:
        lines.append("Fact đã nêu: " + "; ".join(f"{ALL_FIELDS.get(k, k)}: {v}" for k, v in facts.items()))
    if notes:
        lines.append("Ý chính trước đó: " + " | ".join(notes))
    return "\n".join(lines)


def summarize_messages(messages: list[dict[str, str]], max_items: int = 6) -> str:
    """Summary heuristic: fact ổn định trích từ lời user + gist ngắn của tối đa `max_items` lượt user gần nhất."""

    facts: dict[str, str] = {}
    notes: list[str] = []
    for message in messages:
        if message.get("role") != "user":
            continue
        facts = merge_profile_facts(facts, extract_profile_updates(message.get("content", "")))
        notes.append(_gist(message.get("content", "")))
    if not facts and not notes and messages:
        notes = [_gist(m.get("content", "")) for m in messages]
    return render_summary(facts, notes[-max_items:])


@dataclass
class CompactMemoryManager:
    """Compact memory cho thread dài.

    - Giữ nguyên `keep_messages` message gần nhất.
    - Khi tổng token(summary + messages) > `threshold_tokens` và còn message cũ hơn phần
      recent, chuyển phần cũ vào summary. Summary kế thừa fact + ghi chú của summary trước.
    - Đếm số lần compact riêng cho từng thread.
    """

    threshold_tokens: int
    keep_messages: int
    max_notes: int = 6
    state: dict[str, dict[str, object]] = field(default_factory=dict)

    def _thread(self, thread_id: str) -> dict[str, object]:
        if thread_id not in self.state:
            self.state[thread_id] = {"messages": [], "summary": "", "compactions": 0, "facts": {}, "notes": []}
        return self.state[thread_id]

    def _load(self, thread: dict[str, object]) -> int:
        messages = thread["messages"]
        return estimate_tokens(str(thread["summary"])) + sum(estimate_tokens(m["content"]) for m in messages)  # type: ignore[index]

    def append(self, thread_id: str, role: str, content: str) -> None:
        thread = self._thread(thread_id)
        messages: list[dict[str, str]] = thread["messages"]  # type: ignore[assignment]
        messages.append({"role": role, "content": content})
        keep = max(0, self.keep_messages)
        if self._load(thread) > self.threshold_tokens and len(messages) > keep:
            self._compact(thread, keep)

    def _compact(self, thread: dict[str, object], keep: int) -> None:
        messages: list[dict[str, str]] = thread["messages"]  # type: ignore[assignment]
        old, recent = messages[: len(messages) - keep], messages[len(messages) - keep :]
        facts: dict[str, str] = thread["facts"]  # type: ignore[assignment]
        notes: list[str] = thread["notes"]  # type: ignore[assignment]
        for message in old:
            if message["role"] == "user":
                facts = merge_profile_facts(facts, extract_profile_updates(message["content"]))
                notes.append(_gist(message["content"]))
        if not any(m["role"] == "user" for m in old):
            notes.extend(_gist(m["content"]) for m in old)
        thread["facts"] = facts
        thread["notes"] = notes[-self.max_notes :]
        thread["summary"] = render_summary(facts, thread["notes"])  # type: ignore[arg-type]
        thread["messages"] = list(recent)
        thread["compactions"] = int(thread["compactions"]) + 1  # type: ignore[arg-type]

    def context(self, thread_id: str) -> dict[str, object]:
        thread = self.state.get(thread_id)
        if thread is None:
            return {"messages": [], "summary": "", "compactions": 0}
        return {
            "messages": [dict(m) for m in thread["messages"]],  # type: ignore[union-attr]
            "summary": str(thread["summary"]),
            "compactions": int(thread["compactions"]),  # type: ignore[arg-type]
        }

    def compaction_count(self, thread_id: str) -> int:
        thread = self.state.get(thread_id)
        return int(thread["compactions"]) if thread else 0  # type: ignore[arg-type]
