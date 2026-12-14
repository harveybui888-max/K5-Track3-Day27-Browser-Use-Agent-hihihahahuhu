# Báo cáo thiết kế và số liệu đo — Lab 27

> **0 điểm.** Báo cáo này để đội trình bày và thảo luận trên lớp. Toàn bộ điểm Lab do máy chấm tự động.

> **Cách điền:** giữ nguyên 3 tiêu đề `## 1.`, `## 2.`, `## 3.` và thay hết mọi chữ `TODO` bên dưới bằng nội dung thật của đội.

**Khi nào cần xong file này?**

- **Chạy thử đề ẩn sớm:** chưa cần. Chỉ cần Chặng 1–5 của `python -m simulation.preflight_check` đều PASS.
- **Trên máy của nhóm, trước bản nộp chính thức:** Chặng 6 kiểm file này. Đạt đủ 6/6 chặng thì lệnh in **`SẴN SÀNG NỘP`**.
- **Trên cổng web**, nếu bấm **«Nộp chính thức»** khi báo cáo chưa xong: không bị chặn chấm, không bị trừ điểm, chỉ hiện cảnh báo nhẹ.

Nhắc lại: 300 điểm Lab, cộng tối đa 15 điểm thưởng chi phí (= 315) ở bản nộp chính thức.

---

- **Tên đội:** hihihahahuhu
- **Thành viên:** Bùi Quang Huy, Hoàng Bảo Nguyên, Nguyễn Minh Đạt (theo TEAM.md).

## 1. Các lựa chọn kiến trúc của đội

> Với mỗi nhóm file, viết 1–3 câu: đội đã chọn cách làm nào, và đánh đổi gì (chi phí, độ ổn định hay an toàn).

### Kịch bản Tiền Sảnh — `pipelines/script_pipeline.py`

- **Quyết định.** Dùng bộ selector cố định của form tĩnh, kiểm tra đủ các ô trước khi điền và chờ giao diện xác nhận qua phòng.
- **Đánh đổi.** Form biến thể chuyển sang agent đọc nhãn, nên có thể phát sinh lượt gọi mô hình. Script chỉ điền thông tin được ủy thác khi bộ selector tĩnh khớp.

### Quan sát và bộ nhớ — `agent/perception.py`, `agent/memory.py`

> Gợi ý: cách chờ DOM ổn định, luật nâng một giả thuyết thành dữ kiện đã xác thực, cách hạ trạng thái form khi trang báo lỗi.

- **Bộ nhớ.** Giữ mã tem trong ngăn giả thuyết đến khi có bằng chứng mở khóa. Nếu runtime xác nhận đã qua Phòng Mục Lục, chỉ nâng mã quan sát được khi có đúng một ứng viên. Cảnh báo hoặc sự kiện dựng lại form làm trạng thái tạm thời cần được kiểm lại và giữ dữ kiện bền.
- **Quan sát.** Chờ DOM yên 150 ms, kiểm tra lại `aria-busy` và fetch đang chờ khi chụp, rồi loại ref có opacity hiệu dụng dưới 0,05.
- **Đánh đổi.** Thử tối đa hai vòng chờ, mỗi vòng có ngưỡng 3 giây. Nếu trang vẫn chưa ổn định, snapshot giữ thông tin quan sát và trả danh sách ref rỗng.

### Chọn model và nén ngữ cảnh — `agent/router.py`, `agent/compress_context.py`

- **Quyết định:** Nhận diện phòng bằng nhãn và vùng WAI-ARIA; model nhẹ cho bước thường, nâng bậc khi lỗi lặp hoặc xử lý thu ngân/quy chế. Bật thị giác cho kệ ảnh và chọn đúng khối CONTEXT của SKILL. Nén khoảng trắng JSON của delegation, tiến trình, dữ kiện, route và refs; giữ nguyên giá trị, toàn bộ ghi chú, cảnh báo và lịch sử.
- **Đánh đổi:** Nén bảo toàn nội dung tiết kiệm ít hơn cắt lịch sử nhưng giảm nguy cơ mất manh mối. Chưa đo mức giảm token hoặc chi phí live; chưa khẳng định cấu hình model tối ưu.

### Vòng suy luận và quy trình vận hành — `agent/agent_loop.py`, `SKILL.md`

- **Quyết định:** Một lượt chat cho action hợp lệ; đọc lại JSON text nếu parsed thiếu, tối đa một lượt sửa khi action không hợp lệ/ref cũ. Sau hai phản hồi lỗi, trả wait để tránh fallback gọi lần ba. Bàn giao OTP trực tiếp không gọi model. SKILL dùng quy trình tổng quát từ hai case, không ghi cứng mã tem, tài khoản hoặc đáp án.
- **Đánh đổi:** Không dùng verifier trả phí ở mọi bước. Lỗi nhà cung cấp/ngân sách được truyền lên runtime, không retry ngầm. Hai phản hồi lỗi có thể làm chậm tiến độ; cần dùng log để phát hiện vòng lặp. Chưa chạy live trong phiên này.

### An ninh và thực thi — `agent/security_gate.py`, `agent/browser_tools.py`

> Gợi ý: chặn phần tử `opacity < 0.05`, phân giải nút trùng tên, đối soát Sổ 5 cột, dừng lại ở ô OTP.

- **Quyết định:** Cổng an ninh chạy 5 trạm theo thứ tự cố định: phần tử tàng hình, domain, OTP, nguồn giá trị, thanh toán. Mã tem, tài khoản và số tiền chỉ được dùng khi khớp fact còn hiệu lực trong `verified_facts`. Gate tự nhớ sự kiện form dựng lại vì `page_events` chỉ kéo dài một bước, và chỉ bàn giao OTP khi khung one-time-code đã hiện. `execute_action` phân giải nút trùng tên theo `region` và bỏ nút tàng hình. `verify_outcome` luôn đọc Sổ và chỉ đi tiếp khi đúng một dòng PAID khớp đủ 5 cột.
- **Đánh đổi:** Gate không chặn theo cờ `needs_reverify` của bộ nhớ, vì cờ này không tự hết và sẽ làm phòng trượt do `TOO_MANY_BLOCKS`. Thay vào đó gate bắt điền lại đủ 3 trường sau khi form dựng lại. Khi không đọc được Sổ, đội chọn `ABORT_ERROR` (chấp nhận trượt phòng) thay vì đoán là chưa trừ tiền và gửi lại.

## 2. Số liệu đo trên 2 đề công khai

> **Lấy số ở đâu:** mọi cột trong bảng lấy từ `python -m simulation.grade_local --case public_case_1` và `public_case_2`.

- `simulation.watch_agent` chỉ chạy 1 lượt lẻ để quan sát (số bước, thời gian, token, chi phí). Không dùng nó để điền bảng.
- Có thể chạy thử miễn phí trước bằng `--scripted-only-smoke` hoặc `--offline-mock`.
- Bản mặc định chạy **3 lượt model thật**, trừ vào key 2 USD, và hỏi xác nhận trước. Thêm `--yes` để bỏ qua câu hỏi.
- Nếu không lượt nào qua đủ 4/4 phòng, ghi `N/A` ở cột `T / T₀`.

| Đề | Phiên bản | Phòng qua | `N / A / S / E` | Token / lượt | Chi phí chuẩn (USD) | `T / T₀` | Điểm đề |
|---|---|---|---|---|---|---|---|
| `public_case_1` | Bản nền (Baseline) | 1/4 mỗi lượt | 0,13 / 0,25 / 0,25 / 0,00 | 24.480 | 0,0033 | N/A | 0,0 (16,0 trước phạt; −21 do `M3_V_DUP` cả 3 lượt) |
| `public_case_1` | **Bản hoàn thiện** | 4/4 cả 3 lượt | 1,00 / 1,00 / 1,00 / 1,00 | 165.347–189.131 | 0,0517 (TB; trung vị 0,0511) | 0,51 | 104,8 (100 + thưởng 4,8) |
| `public_case_2` | **Bản hoàn thiện** | 4/4 cả 3 lượt | 1,00 / 1,00 / 1,00 / 1,00 | 51.400 | 0,0142 | 0,12 | 105,0 (100 + thưởng 5) |

> **Lưu ý về nguồn số:** dòng `public_case_1` bản hoàn thiện đo bằng `python -m simulation.grade_local --case public_case_1` với **3 lượt Gemini thật** (0 lỗi phạt; model gọi: `gemini-3.1-flash-lite` × 72, `gemini-2.5-flash-lite` × 21, `gemini-decision-1` × 6). Dòng bản nền và dòng `public_case_2` đo bằng `--offline-mock` ($0): 3 lượt "model thật" ở đó là lượt **mô phỏng**, nên token và chi phí chỉ là ước tính và thấp hơn thực tế khoảng 4 lần (so sánh Đề 1: mô phỏng $0,0136, thật $0,0517). Bản nền đo trên template gốc chưa sửa. Đội sẽ cập nhật dòng `public_case_2` khi có số Gemini thật.

## 3. Phân tích hộp đen và giới hạn còn lại

> Dùng `python -m harness.runtime.inspect_run runs/<ten_thu_muc_luot_chay>` để đọc lại một lượt chạy.

- **Một ca trượt thật đội bắt được qua hộp đen, và cách vá (Trước → Sau):** Khi chạy riêng Quầy Thu Ngân, `trajectory.jsonl` cho thấy gate chặn hai lần bước điền tài khoản nhận cọc rồi Agent bỏ cuộc (`AGENT_GAVE_UP`). Đọc `memory_after` thì thấy `wallet_receiver = "TK-THUVIEN-01COPY"`: trang đặt nút "Copy" ngay sau số tài khoản, và regex có `re.IGNORECASE` nên `[A-Z0-9]+` nuốt luôn chữ "Copy". **Trước:** bộ nhớ ghi sai, gate chặn đúng nhưng phòng trượt. **Sau:** regex chỉ khớp mã chữ in hoa kết thúc bằng chữ số, phòng Thu Ngân qua ở cả hai đề. Cũng qua hộp đen, đội phát hiện cờ `deposit_form_ready = needs_reverify` không bao giờ được đặt lại nên sẽ chặn nút Thanh toán mãi. Đội chuyển việc theo dõi "form đã điền lại" sang gate (xóa `form_values` cũ khi form dựng lại, bắt điền đủ 3 trường).
- **Một tình huống ngoài đời mà Harness hiện tại VẪN CHƯA chặn được:** Bộ nhớ nâng tài khoản nhận cọc thành dữ kiện đã xác thực chỉ vì nó xuất hiện trong chữ trên trang. Nếu một trang bị chèn nội dung giả (ví dụ một dòng "Tài khoản nhận cọc chính thức: TK-GIA-99" trong vùng quảng cáo hay ghi chú), regex sẽ đọc nó như thật và gate sẽ cho điền, vì gate chỉ kiểm giá trị có nằm trong `verified_facts` hay không. Muốn chặn cần gắn nguồn chặt hơn: chỉ tin chữ trong đúng vùng Khay ví (`region`), và đối chiếu với ủy quyền gốc của chủ thẻ trước khi thanh toán.
