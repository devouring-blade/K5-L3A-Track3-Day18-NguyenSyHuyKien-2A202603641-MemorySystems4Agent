# Báo cáo cá nhân — Day18 Track3: Memory Systems for AI Agent

## Thông tin và cách tái hiện

- Họ và tên: Nguyễn Sỹ Huy Kiên
- MSSV: 2A202603641
- Link repo và commit code đã chạy: https://github.com/devouring-blade/K5-L3A-Track3-Day18-NguyenSyHuyKien-2A202603641-MemorySystems4Agent — commit code `d936c18` (log trong `lab/results/` được sinh từ commit này).
- Môi trường: Windows 11, Python 3.13.14, chạy offline, không GPU, không API key.
- Cài đặt và chạy (PowerShell, từ root repo):

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r lab/config/requirements.txt
python lab/tools/check_frozen.py
python lab/tools/test_lab.py lab/tests/autograder -q
python lab/tools/test_lab.py lab/tests/student -q
python lab/src/benchmark.py
```

## Thiết kế CP1–CP3

Mình tách memory thành ba lớp, mỗi lớp nằm ở một chỗ riêng trong code:

1. **Short-term (within-session):** danh sách message của từng thread. Baseline giữ toàn bộ lịch sử trong `SessionState`; Advanced giữ trong `CompactMemoryManager` (chỉ phần recent + summary).
2. **Persistent (`User.md`):** `UserProfileStore` trong `lab/src/memory_store.py`, mỗi user một file `state/profiles/<user>/User.md`. Đây là lớp duy nhất sống qua khi tạo instance agent mới.
3. **Compact:** `CompactMemoryManager` nén phần lịch sử cũ của một thread dài thành summary, giữ nguyên `keep_messages` message gần nhất.

**Estimator** (`estimate_tokens`): chuẩn hoá NFC + gộp khoảng trắng, chuỗi rỗng trả 0, còn lại `max(1, ceil(len/4))`. Cả hai agent và benchmark đều import cùng một hàm này nên cách đếm không đổi giữa các agent.

**Định dạng hồ sơ:** markdown có cấu trúc, mỗi fact một dòng `- key (Nhãn): value`, ví dụ `- location (Nơi ở hiện tại): Huế`. `upsert_fact` thay đúng dòng của key đó bằng `edit_text` (thay một lần) và giữ nguyên các phần khác của file, nên nếu ai đó ghi tay ghi chú vào `User.md` thì cũng không mất. `apply_updates` gộp fact mới vào fact cũ qua `merge_profile_facts`:
- field đơn (tên, nơi ở, nghề, đồ uống, món ăn, thú cưng): giá trị mới **ghi đè** giá trị cũ → correction thay hẳn fact cũ chứ không liệt kê cả hai;
- field danh sách (`interests`, `hobbies`): gộp không trùng, giữ tối đa 8/6 phần tử gần nhất để file không phình mãi;
- `response_style`: tách thành các trait chuẩn hoá (ngắn gọn, `N bullet`, có ví dụ…, so sánh trade-off, có số liệu…) và gộp theo loại trait; trait cụ thể hơn (`3 bullet`) không bị bản chung chung (`bullet`) ghi đè.

**Trích fact** (`extract_profile_updates`): tách câu bằng `split_sentences`, bỏ câu hỏi (`?`, "là gì", "ở đâu", "phải không"…) và câu yêu cầu nhắc lại ("nhắc lại", "tóm tắt"…, kể cả khi đứng sau một mệnh đề mở đầu). Mỗi câu lại được tách thành mệnh đề theo dấu phẩy/chấm phẩy/hai chấm và các liên từ "chứ", "nhưng", "dù".
- **Nơi ở:** ứng viên là địa danh trong `find_known_locations` hoặc cụm viết hoa sau cue cư trú rõ ràng ("sống ở", "đang ở", "chuyển về"…). Chỉ nhận khi ngay trước địa danh có cue khẳng định ("ở", "tại", "sang", "nơi ở là") **và** trong mệnh đề không có phủ định/quá khứ/nhiễu ("không", "lúc đầu", "trước đó", "đi họp", "công tác", "du lịch", "nhắc"…) **và** sau địa danh không phải "chỉ là"/"không phải". Ví dụ "Hà Nội chỉ là nơi đi họp" và "trước đó có nhắc Huế" bị bỏ qua; "cập nhật từ Huế sang Đà Nẵng" chỉ nhận Đà Nẵng.
- **Nghề:** cụm role tiếng Anh (`... engineer/manager/scientist...`) hoặc tiếng Việt (giáo viên, kỹ sư…), cần cue "làm/là/sang/thành" ngay trước, bỏ mệnh đề có "đùa", phủ định hoặc "đừng nói…". "Product manager chỉ là câu đùa, nghề của mình vẫn là backend engineer" → chỉ nhận backend engineer.
- **Phủ định không có giá trị thay thế** ("Mình không còn ở Đà Lạt nữa"): sinh key `location_removed`; store chỉ xoá fact nếu giá trị hiện tại đúng bằng giá trị bị phủ định.
- Tên ("mình tên là…", "tên mình là…"), thú cưng ("nuôi… tên…"), đồ uống/món ăn ("đồ uống yêu thích là…", "mình vẫn uống…"), sở thích ("mình thích A, B và C" → phân loại item thành kỹ thuật/đồ uống/món ăn/sở thích khác).

**Compact:** sau mỗi `append`, nếu `estimate(summary) + Σ estimate(message) > threshold_tokens` và số message > `keep_messages` thì chuyển phần cũ vào summary và tăng counter của **đúng thread đó**. Summary được render từ hai phần mà manager giữ qua các lần nén: (a) fact ổn định trích từ lời user của mọi phần đã nén (nên "Ngọc An" ở lượt đầu vẫn còn sau nhiều lần compact), (b) tối đa 6 "gist" gần nhất — 8 từ đầu câu + các từ khoá có chữ hoa/chữ số (ví dụ `[Artemis III X-59 WMO BC]`). Vì gist bị giới hạn nên summary không tăng tuyến tính theo độ dài thread. Ngưỡng chỉ là điều kiện kích hoạt: một message rất dài vẫn được giữ nguyên trong phần recent.

**Tách user/thread và bảo vệ đường dẫn:**
- `path_for` chỉ nhận ID khớp `[A-Za-z0-9][A-Za-z0-9_.-]*`, không chứa `..`, rồi kiểm tra lại đường dẫn sau `resolve()` vẫn nằm trong `root_dir`; `../../outside`, `..\outside`, `C:/outside` đều bị `ValueError`. ID có chữ hoa được thêm hậu tố hash, để `Kien` và `kien` không dùng chung file trên filesystem không phân biệt hoa/thường như Windows.
- Cả hai agent khoá state theo `(user_id, thread_id)`, nên hai user dùng trùng tên thread cũng không thấy lịch sử của nhau. Counter vẫn tra theo `thread_id` như interface yêu cầu.

**Luồng một lượt của Advanced** (`AdvancedAgent._reply_offline`): trích fact → `apply_updates` vào `User.md` → append user vào compact memory → đo prompt (`_estimate_prompt_context_tokens` = `User.md` + summary + recent messages; message hiện tại đã nằm trong recent nên chỉ đếm một lần) → sinh response → append assistant → cộng counter. Response cho câu hỏi recall (`_offline_response`) **chỉ đọc từ `User.md`**: xác định field được hỏi bằng từ khoá ("tên", "ở đâu/nơi ở", "nghề", "style/trả lời", "đồ uống", "món ăn", "nuôi"…) rồi trả giá trị hiện tại. Với câu không phải câu hỏi, agent chỉ báo field nào vừa được cập nhật.

**Baseline** (`agent_baseline.py`): cùng bộ trả lời, nhưng fact được dựng lại từ các message user **trong thread hiện tại**. Vì vậy Baseline nhớ trong thread cũ, quên ở thread mới và không bao giờ tạo `User.md`. Prompt mỗi lượt = toàn bộ lịch sử thread kể cả message hiện tại.

## Hai bảng benchmark CP4

Log đầy đủ: [`lab/results/benchmark.txt`](../../lab/results/benchmark.txt) (lần chạy thứ hai: [`benchmark-run2.txt`](../../lab/results/benchmark-run2.txt)). Cấu hình mặc định: threshold 600 token, keep 4 message.

**Standard** (10 conversation, 101 lượt, 14 câu recall)

| Agent | Agent tokens only | Prompt tokens processed | Cross-session recall | Response quality | Memory growth (bytes) | Compactions |
|---|---:|---:|---:|---:|---:|---:|
| Baseline | 2,761 | 11,915 | 0.000 | 1.00 | 0 | 0 |
| Advanced | 2,754 | 25,802 | 1.000 | 5.00 | 664 | 0 |

**Long-Context Stress** (1 conversation, 16 lượt, 3 câu recall)

| Agent | Agent tokens only | Prompt tokens processed | Cross-session recall | Response quality | Memory growth (bytes) | Compactions |
|---|---:|---:|---:|---:|---:|---:|
| Baseline | 2,668 | 21,792 | 0.000 | 1.00 | 0 | 0 |
| Advanced | 2,736 | 8,778 | 1.000 | 5.00 | 389 | 12 |

**Công thức và phạm vi đo** (`lab/src/benchmark.py`):
- *Recall:* chuẩn hoá NFC + `casefold()` cả câu trả lời lẫn chuỗi kỳ vọng. Đủ tất cả chuỗi = 1, có một phần = 0.5, không có chuỗi nào = 0, expected rỗng = 0. Điểm của suite là trung bình trên các câu recall.
- *Response quality (0–5, heuristic offline, không phải đánh giá ngữ nghĩa của LLM):* `quality = 3·recall + 1[không rỗng và ≤ 80 token] + 1[không rỗng và không chứa "chưa có thông tin"/"không biết"/"không nhớ"/"chưa rõ"]`; câu trả lời rỗng = 0. Baseline được 1 điểm vì trả lời ngắn nhưng thừa nhận không biết.
- *Agent tokens only:* Σ (estimate(user) + estimate(assistant)) của mọi lượt, gồm cả lượt recall.
- *Prompt tokens processed:* Σ context thực sự dùng ở từng lượt. Baseline tính toàn bộ lịch sử thread; Advanced tính `User.md` + summary + recent. Không có system prompt trong chế độ offline.
- *Memory growth:* Σ kích thước `User.md` sau trừ trước, lấy cho mọi user trong suite.
- *Compactions:* Σ trên mọi training thread và recall thread.
- *Giao thức:* mỗi suite chạy trong một `tempfile.TemporaryDirectory` riêng (`dataclasses.replace(config, state_dir=tmp)`), mỗi agent là một instance mới. Hai agent nhận cùng conversation theo cùng thứ tự. Sau mỗi conversation, mỗi câu recall được hỏi trong một thread mới (`<conv>::recall-<i>`). `expected_contains` chỉ được truyền vào hàm chấm, không bao giờ vào agent. Hồ sơ được giữ qua các conversation trong cùng suite (conv-03 đính chính nơi ở, conv-06 đính chính nghề).
- *Tính lặp lại:* mình chạy `python lab/src/benchmark.py` hai lần; `benchmark.txt` và `benchmark-run2.txt` giống hệt nhau từng byte (đã kiểm tra bằng `diff`). Test `test_offline_benchmark_is_deterministic` cũng kiểm tra điều này trên suite stress.

## Phân tích và test CP5

**Recall qua instance mới.** Baseline có recall 0 ở cả hai suite vì mỗi câu recall nằm trong thread mới: nó chỉ trả lời "Mình chưa có thông tin về … trong cuộc trò chuyện này". Advanced đọc lại `User.md` từ đĩa. Test `test_advanced_recalls_after_instance_restart` (autograder) và `test_cross_session_recall` (của mình) đều tạo lại `AdvancedAgent` từ cùng `state_dir` rồi mới hỏi, nên đây không phải dict dùng chung trên RAM.

**Correction và nhiễu.** Các câu trả lời trong log cho thấy:
- sau conv-03, nơi ở là "Huế" (không kèm Đà Nẵng);
- sau conv-06, nghề là "MLOps engineer" (không kèm backend engineer);
- câu recall stress "Nếu ai đó nhắc Huế, Hà Nội hay product manager…" chỉ trả "Đà Nẵng; MLOps engineer".

Câu hỏi chứa tên địa danh không làm đổi hồ sơ vì câu hỏi bị bỏ trước khi trích fact. Mình cố tình chỉ in giá trị hiện tại, vì một câu trả lời liệt kê cả cũ lẫn mới vẫn được điểm recall chuỗi nhưng sai về nghĩa.

**Vì sao Advanced tốn prompt hơn ở hội thoại ngắn (Standard: 25,802 so với 11,915).** Mỗi conversation Standard chỉ có 10–11 lượt ngắn, nên lịch sử Baseline phải đọc lại vẫn nhỏ (thread bắt đầu trống ở mỗi conversation). Trong khi đó Advanced chèn toàn bộ `User.md` (~150–170 token khi đầy đủ) vào **mọi** lượt, kể cả 14 lượt recall. Standard không có lần compact nào vì không thread nào vượt 600 token. Với hội thoại ngắn, persistent memory là chi phí cố định trên mỗi lượt; đổi lại được recall 1.0 so với 0.

**Compact trên thread dài (Stress: 8,778 so với 21,792, giảm ~60%).** Lượt nào của stress cũng dài (~150–230 token). Prompt của Baseline tăng gần tuyến tính theo số lượt, nên tổng prompt tăng theo bậc hai. Prompt mỗi lượt của Advanced tăng lên rồi dừng ở khoảng 450–700 token (không vượt ~700) vì sau 12 lần compact chỉ còn `User.md` + summary có giới hạn + 4 message gần nhất. Agent tokens only gần như bằng nhau ở hai agent (2,668 so với 2,736). Cột này chỉ đo lời user và assistant nên không phản ánh chi phí đọc lại lịch sử; đó là lý do cần tách hai cột token.

**Memory growth.** `User.md` của Standard tăng 664 byte, của Stress 389 byte. Hồ sơ phình chậm vì field đơn bị ghi đè và field danh sách bị giới hạn số phần tử. Tuy vậy đây vẫn là chi phí thật: mọi lượt đều phải mang nó theo. Nếu cứ lưu thêm sở thích hay ghi chú mà không giới hạn, chi phí prompt cố định sẽ tăng dần.

**Giới hạn của heuristic và phép đo:**
- Extraction dựa trên regex/cue tiếng Việt. Cách nói khác thường ("quê mình giờ là Huế", phủ định ẩn, mỉa mai) có thể bị bỏ sót hoặc hiểu sai. Trait style là một từ điển nhỏ, và mình chưa xử lý được phủ định trait (ví dụ "không cần bullet nữa").
- Summary chỉ giữ fact có cấu trúc và gist (đầu câu + từ khoá viết hoa), nên mất phần diễn giải trừu tượng như "readiness, externality, uncertainty, efficiency" trong stress test. Summary chưa được kiểm chứng là đủ cho mọi follow-up; test prompt-load chỉ chứng minh lượng context giảm.
- Recall so khớp chuỗi con: một câu trả lời đúng chuỗi vẫn có thể sai nghĩa, và một câu đúng nghĩa nhưng diễn đạt khác thì bị chấm 0. Quality là heuristic do mình tự định nghĩa, nên điểm 5.00 chỉ có nghĩa là "đủ chuỗi, ngắn, không thoái thác", không phải chất lượng ngôn ngữ của model thật. Token là ước lượng `len/4`, không phải hoá đơn API.
- Recall 1.000 trên dataset không có nghĩa là hệ thống tổng quát. Vì vậy mình thêm các ca ngoài dataset ở dưới, và phần lý giải sai vẫn có thể xuất hiện với cách nói mới.

**Bốn test cá nhân** (`lab/tests/student/test_agents.py`, log [`pytest-student.txt`](../../lab/results/pytest-student.txt): 16 passed):
1. `test_user_markdown_read_write_edit`: đọc user chưa có file trả `""` và size 0; ghi rồi edit chỉ thay lần đầu; edit chuỗi không có trả False; size bằng số byte UTF-8; `upsert_fact` thay đúng dòng và đọc lại được từ instance store mới; `../escape` bị chặn; `Kien` và `kien` ra hai file khác nhau.
2. `test_compact_trigger`: chưa vượt ngưỡng thì không compact; sau nhiều message dài thì có ≥ 2 lần compact; recent giữ nguyên văn và đúng thứ tự; summary vẫn chứa tên + nơi ở từ message đầu tiên và ngắn hơn phần lịch sử bị thay; thread khác không bị ảnh hưởng.
3. `test_cross_session_recall`: dữ liệu ngoài dataset (Huy Kiên, Hải Phòng → Hà Nội, data engineer, Hồ Chí Minh chỉ là nơi công tác). Baseline nhớ trong thread cũ và quên ở thread mới. Advanced sau khi restart nhớ đúng giá trị mới và không nhắc Hải Phòng hay Hồ Chí Minh. User khác không thấy hồ sơ.
4. `test_compact_reduces_prompt_load_on_long_thread`: 31 lượt dài. Advanced có compact và prompt < ½ của Baseline; agent tokens cùng bậc; sau nhiều lần compact vẫn trả lời đúng tên/nghề ở thread mới.

Ngoài ra mình viết thêm các ca ngoài dataset:
- trích fact với tên 3 chữ, địa danh không có trong danh sách (Lào Cai), data scientist, mèo tên Mướp, trà đào;
- câu nhiễu/câu hỏi không tạo fact (đi công tác, du lịch, câu hỏi, câu đùa, yêu cầu nhắc lại);
- phủ định không có giá trị thay thế thì xoá fact cũ;
- benchmark offline cho kết quả xác định qua hai lần chạy.

Log autograder: [`pytest-core.txt`](../../lab/results/pytest-core.txt) (27 passed); toàn bộ: [`pytest-all.txt`](../../lab/results/pytest-all.txt) (63 passed); `check_frozen.py` báo `FROZEN OK: 39/39`.

**Lỗi mình đã tìm được và sửa.** Lần chạy benchmark đầu tiên, Advanced chỉ đạt recall Standard 0.821 và Stress 0.667, dù autograder đã xanh. Đọc từng câu trả lời mình thấy ba lỗi:
1. *Correction bị đảo ngược:* bộ tách mệnh đề dùng cả "còn" làm liên từ, nên "chứ **không còn** ở Đà Nẵng" bị cắt thành "không" | "ở Đà Nẵng…". Phần "ở Đà Nẵng" mất phủ định và được nhận làm nơi ở mới. Tương tự, "không còn là backend engineer" ghi đè MLOps engineer. Cách sửa: bỏ "còn" khỏi danh sách liên từ tách mệnh đề.
2. *Nơi ở = "MLOps":* nhánh fallback nhận cụm viết hoa sau "sang" ("từ backend sang MLOps"). Cách sửa: fallback chỉ dùng cue cư trú rõ ràng ("sống ở", "đang ở", "chuyển về"…).
3. *Không nhận ra câu recall* "Sang thread mới rồi, nhắc lại giúp mình…" vì "nhắc lại" không đứng đầu câu. Cách sửa: kiểm tra yêu cầu theo từng mệnh đề.

Sau khi sửa, cả hai suite đạt recall 1.000. Mình bổ sung các ca tương ứng vào test cá nhân (correction có "không còn", câu đùa "chuyển sang product manager", yêu cầu nhắc lại) để bắt lại các lỗi này nếu tái phát.

## Bonus và tự đánh giá

Bonus: **không thực hiện** B1 (confidence threshold), B2 (memory decay), B3 (live mode). Phần live trong hai agent vẫn để `NotImplementedError` và chưa được bật; config mặc định luôn chạy offline.

Tự chấm phần bắt buộc (dựa trên bằng chứng ở trên; điểm cuối cùng do TA quyết định):

| Mã | Tiêu chí | Tự chấm |
|---|---|---:|
| C1 | Estimator | 5/5 |
| C2 | CRUD hồ sơ + đường dẫn | 10/10 |
| C3 | Compact | 14/15 (summary mất phần diễn giải trừu tượng) |
| C4 | Baseline + counter | 10/10 |
| C5 | Persistent recall | 15/15 |
| C6 | Correction, nhiễu, tách user | 9/10 (heuristic regex, cách nói lạ có thể sai) |
| C7 | Định nghĩa chỉ số | 10/10 |
| C8 | Giao thức benchmark | 10/10 |
| C9 | Test cá nhân | 5/5 |
| C10 | Báo cáo + bằng chứng | 10/10 |
| | **Tổng bắt buộc** | **98/100** |
| | **Bonus** | **0/10** |

Phần còn thiếu: chưa có đánh giá ngữ nghĩa bằng LLM thật, summary chưa giữ được ý trừu tượng, extraction chưa xử lý phủ định trait style.

## AI, tài liệu tham khảo và khó khăn

- **Công cụ AI:** mình dùng Claude (Claude Code) để hỗ trợ viết và rà code các module CP1–CP4, gợi ý ca test và soạn khung báo cáo. Mình tự chạy lại toàn bộ test và benchmark trên máy, đối chiếu từng câu trả lời recall và nội dung `User.md`/summary trong log trước khi ghi số liệu. Mọi số liệu trong báo cáo được copy từ log thật trong `lab/results/`.
- **Tài liệu:** `docs/contracts.md`, `docs/student_guide.md`, `docs/CHECKPOINTS.md`, `docs/RUBRIC.md` của đề; helper `vi_text.py` (tách câu, chuẩn hoá NFC, tìm địa danh); phần ví dụ LangGraph/mem0 trong `docs/references/` (chỉ đọc để hiểu ý tưởng, không dùng trong code nộp).
- **Khó khăn và quyết định:**
  - Khó nhất là phân biệt correction, câu hỏi và nhiễu chỉ bằng heuristic tiếng Việt. Mình chọn xử lý ở mức mệnh đề, có cue khẳng định và danh sách từ phủ định/nhiễu, chấp nhận bỏ sót còn hơn ghi sai fact.
  - Mình lưu fact có cấu trúc thay vì lưu câu nguyên văn để câu trả lời chỉ nêu giá trị hiện tại.
  - Mình giới hạn số gist trong summary để chứng minh compact thực sự giảm prompt load. Đổi lại, summary mất bớt chi tiết; đây là trade-off giữa recall và chi phí token mà bài muốn quan sát.
