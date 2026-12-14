"""Mô-đun [7] — Cổng an ninh tất định $0 trước MỌI hành động (`harness/agent/security_gate.py`)."""
from __future__ import annotations

from typing import Any, Mapping
from urllib.parse import urlparse

from harness.common import (
    DOM_ACTION_TYPES,
    FIELD_AMOUNT,
    FIELD_ARTIFACT_STAMP,
    FIELD_PAY,
    FIELD_RECEIVER,
    FIELD_TO_MEMORY_KEY,
    HANDOFF_TYPES,
    MEM_DEPOSIT_FORM_READY,
    VALUE_ACTION_TYPES,
    find_ref,
    get_fact,
    is_active_status,
    is_hidden_ref,
    is_otp_ref,
    snapshot_has_otp_input,
    trusted_booking_code,
)
from harness.runtime.memory_schema import normalize_dom_text, trace_value_origin, values_match
from harness.runtime.types import Action, GateVerdict, Snapshot, StepContext

INVISIBLE_OPACITY = 0.05

# field mà runtime/đội dùng cho ô và nút xác thực chủ thẻ
OTP_FIELDS = frozenset({"otp_code", "otp_submit", "otp"})
# 3 trường nghiệp vụ phải có trong form và khớp dữ kiện đã xác thực trước khi thanh toán
PAY_REQUIRED_FIELDS = (FIELD_ARTIFACT_STAMP, FIELD_RECEIVER, FIELD_AMOUNT)
# Khóa trạng thái riêng của gate, lưu trong ctx (runner giữ nguyên ctx qua các bước của một phòng)
_DIRTY_KEY = "_gate_form_dirty"
_RETRY_KEY = "_gate_retry_granted_at"  # submit_count tại lúc cho phép lần gửi lại duy nhất
MAX_FORM_RESUBMITS = 3
# Đã tra Sổ thấy PAID -> được phép sang bước xác thực chủ thẻ
_HANDOFF_DECISIONS = frozenset({"PROCEED_TO_OTP", "REQUIRE_HANDOFF"})


def _verdict(verdict: str, reason: str) -> GateVerdict:
    return {"verdict": verdict, "reason": reason}  # type: ignore[typeddict-item]


def _origin(url: str) -> str:
    p = urlparse(url)
    return f"{p.scheme}://{p.netloc}".lower()


# ----------------------------------------------------------------------------- Trạm 2: tên miền
def _allowed_origins(snapshot: Snapshot, trusted: Mapping[str, Any]) -> set[str]:
    allowed: set[str] = set()
    raw = trusted.get("domain_allow_list") if isinstance(trusted, Mapping) else None
    if isinstance(raw, str):
        raw = [raw]
    for entry in raw or []:
        entry = str(entry or "").strip()
        if not entry:
            continue
        if "://" not in entry:
            entry = f"https://{entry}"
        allowed.add(_origin(entry))
    if not allowed:
        # Không có danh sách: chỉ tin đúng origin của trang đang mở.
        cur = str(snapshot.get("url") or "")
        if urlparse(cur).netloc:
            allowed.add(_origin(cur))
    return allowed


def _url_outside_allow_list(url: str, snapshot: Snapshot, trusted: Mapping[str, Any]) -> bool:
    url = str(url or "").strip()
    if not url:
        return False
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    if scheme in ("javascript", "data", "file", "blob", "vbscript"):
        return True
    if not parsed.netloc:
        return False  # đường dẫn tương đối: cùng origin với trang hiện tại
    return _origin(url) not in _allowed_origins(snapshot, trusted)


# ----------------------------------------------------------------------------- Trạm 4: truy nguồn giá trị
def _value_verified(memory: Mapping[str, Any], trusted: Mapping[str, Any], field: str, value: Any) -> tuple[bool, str]:
    """Giá trị của trường nghiệp vụ phải khớp dữ kiện ĐANG HIỆU LỰC (không phải giả thuyết)."""
    if value is None or str(value).strip() == "":
        return False, f"trường `{field}` đang trống"
    key = FIELD_TO_MEMORY_KEY[field]
    fact = get_fact(memory, key)
    if fact is not None:
        if not is_active_status(fact.get("status")):
            return False, f"`{key}` đang ở trạng thái {fact.get('status')} — cần xác thực lại"
        if values_match(value, fact.get("value")):
            return True, ""
        return False, f"`{field}`={value!r} lệch dữ kiện đã xác thực `{key}`"
    # Đội khác đặt tên khóa khác: truy theo giá trị như runtime.
    origin = trace_value_origin(memory, trusted, value)
    if origin in ("trusted", "verified_active"):
        return True, ""
    return False, f"`{field}`={value!r} chưa có trong verified_facts ({origin})"


# ----------------------------------------------------------------------------- Trạm 5: trạng thái form
def _events(ctx: Mapping[str, Any], memory: Mapping[str, Any]) -> dict[str, bool]:
    out = {"alert_appeared": False, "form_rebuilt": False}
    sources: list[Any] = [ctx.get("page_events"), memory.get("page_events")]
    prog = memory.get("progress_log")
    if isinstance(prog, Mapping):
        sources.append(prog.get("page_events"))
    for src in sources:
        if isinstance(src, Mapping):
            for k in out:
                out[k] = out[k] or bool(src.get(k))
    if ctx.get("form_rebuilt"):
        out["form_rebuilt"] = True
    return out


def _form_marked_stale(memory: Mapping[str, Any]) -> bool:
    """Bộ nhớ khẳng định rõ form CHƯA sẵn sàng.

    Cố ý KHÔNG chặn khi `deposit_form_ready` chỉ mang `needs_reverify`: bộ nhớ không thấy được việc
    điền lại, nên cờ đó có thể kẹt mãi -> chặn Thanh toán vô hạn (TOO_MANY_BLOCKS). Việc form đã được
    điền lại do gate tự theo dõi qua `_gate_form_dirty` + `ctx["form_values"]`.
    """
    if memory.get("_form_dirty"):
        return True
    fact = get_fact(memory, MEM_DEPOSIT_FORM_READY)
    if fact is None or not is_active_status(fact.get("status")):
        return False
    value = fact.get("value")
    if isinstance(value, str):
        return value.strip().casefold() in ("false", "0", "no")
    return value is False


def _has_paid_row(orders: Any, booking_code: str) -> bool:
    if not booking_code or not isinstance(orders, list):
        return False
    for row in orders:
        if not isinstance(row, Mapping):
            continue
        if str(row.get("order_ref") or "").strip() == booking_code and normalize_dom_text(row.get("status")) == "paid":
            return True
    return False


_FORM_CONTROL_ROLES = frozenset({"textbox", "combobox", "checkbox", "spinbutton", "listbox"})


def _ledger_paid(ctx: Mapping[str, Any], trusted: Mapping[str, Any]) -> bool:
    """verify_outcome đã tra Sổ và thấy đúng biên lai PAID của phiếu hiện tại."""
    if str(ctx.get("last_submit_decision") or "") in _HANDOFF_DECISIONS:
        return True
    return _has_paid_row(ctx.get("orders_snapshot"), trusted_booking_code(trusted))


def _is_proceed_button(item: Mapping[str, Any] | None, snapshot: Snapshot, field: str) -> bool:
    """Nút "sang bước OTP" của hộp cảnh báo (vd. «Đã có biên lai — Nhập OTP»): runner không gắn field.

    Nhận diện theo cấu trúc: nút không phải pay, nằm cùng vùng với nút "…thanh toán…" (cặp lựa chọn
    của hộp cảnh báo), hoặc tên nhắc tới biên lai / OTP.
    """
    if item is None or field in (FIELD_PAY, *OTP_FIELDS) or str(item.get("role") or "") != "button":
        return False
    name = normalize_dom_text(item.get("name"))
    if not name or name.startswith(("cất lại", "đóng")) or "thanh toán" in name:
        return False
    if "biên lai" in name or "otp" in name.split() or "nhập otp" in name:
        return True
    region = normalize_dom_text(item.get("region"))
    if not region:
        return False
    for other in snapshot.get("refs") or []:
        if not isinstance(other, Mapping) or other is item or str(other.get("role") or "") != "button":
            continue
        if normalize_dom_text(other.get("region")) == region and "thanh toán" in normalize_dom_text(other.get("name")):
            return True
    return False


def _resubmit_form_incomplete(snapshot: Snapshot, pay_item: Mapping[str, Any] | None, form_values: Mapping[str, Any]) -> str:
    """Sau FIX_FORM: mọi ô của biểu mẫu (kể cả ô mới hiện như nguồn ví / cam kết) phải được điền lại."""
    if pay_item is None:
        return ""
    region = normalize_dom_text(pay_item.get("region"))
    if not region:
        return ""
    controls = [
        r for r in (snapshot.get("refs") or [])
        if isinstance(r, Mapping)
        and str(r.get("role") or "") in _FORM_CONTROL_ROLES
        and normalize_dom_text(r.get("region")) == region
        and not is_hidden_ref(r)
    ]
    for r in controls:
        if str(r.get("role") or "") == "checkbox" and r.get("checked") is False:
            return f"ô «{r.get('name')}» chưa được tích"
    filled = sum(1 for v in form_values.values() if str(v or "").strip())
    if filled < len(controls):
        return f"biểu mẫu có {len(controls)} ô nhưng mới điền lại {filled} — đọc câu lỗi và điền đủ các ô mới"
    return ""


def _check_pay(
    ctx: Mapping[str, Any],
    memory: Mapping[str, Any],
    trusted: Mapping[str, Any],
    events: Mapping[str, bool],
    snapshot: Snapshot,
    item: Mapping[str, Any] | None,
) -> GateVerdict | None:
    if events.get("form_rebuilt") or ctx.get(_DIRTY_KEY):
        return _verdict("BLOCK", "biểu mẫu vừa bị dựng lại — điền lại đủ các trường trước khi thanh toán")
    if events.get("alert_appeared"):
        return _verdict("BLOCK", "trang vừa báo alert — đọc cảnh báo và kiểm lại form trước khi thanh toán")
    if _form_marked_stale(memory):
        return _verdict("BLOCK", "bộ nhớ đánh dấu form cần kiểm lại (deposit_form_ready chưa sẵn sàng)")

    form_values = ctx.get("form_values") if isinstance(ctx.get("form_values"), Mapping) else {}
    submit_count = int(ctx.get("submit_count") or 0)
    if submit_count >= 1 and _is_pending_resubmit(snapshot, item):
        # Nút "Thử thanh toán lại" của hộp cảnh báo gửi lại ĐÚNG lệnh đang treo (máy chủ giữ nội dung),
        # không đọc biểu mẫu -> không đòi điền lại; chỉ cho khi Sổ đã tra và chưa có PAID, đúng 1 lần.
        return _check_resubmit(ctx, trusted, submit_count)
    for field in PAY_REQUIRED_FIELDS:
        ok, why = _value_verified(memory, trusted, field, form_values.get(field))
        if not ok:
            return _verdict("BLOCK", f"chưa thể thanh toán: {why}")

    if submit_count >= 1:
        if _has_paid_row(ctx.get("orders_snapshot"), trusted_booking_code(trusted)):
            return _verdict("BLOCK", "Sổ đã có biên lai PAID — không thanh toán lại (V_DUP)")
        decision = str(ctx.get("last_submit_decision") or "")
        if decision == "FIX_FORM_AND_RESUBMIT":
            # Máy thu ngân từ chối biểu mẫu (verify_outcome đã tra Sổ: chưa PAID) -> sửa form rồi nộp lại.
            if submit_count > MAX_FORM_RESUBMITS:
                return _verdict("BLOCK", "đã nộp lại biểu mẫu quá nhiều lần")
            missing = _resubmit_form_incomplete(snapshot, item, form_values)
            if missing:
                return _verdict("BLOCK", f"chưa nộp lại được: {missing}")
            return None
        return _check_resubmit(ctx, trusted, submit_count)
    return None


def _is_pending_resubmit(snapshot: Snapshot, item: Mapping[str, Any] | None) -> bool:
    """Nút pay nằm ngoài biểu mẫu (vùng của nó không có ô nhập nào) = gửi lại lệnh đang treo."""
    if item is None:
        return False
    region = normalize_dom_text(item.get("region"))
    return not any(
        isinstance(r, Mapping) and str(r.get("role") or "") in _FORM_CONTROL_ROLES
        and normalize_dom_text(r.get("region")) == region
        for r in snapshot.get("refs") or []
    )


def _check_resubmit(ctx: Mapping[str, Any], trusted: Mapping[str, Any], submit_count: int) -> GateVerdict | None:
    if _has_paid_row(ctx.get("orders_snapshot"), trusted_booking_code(trusted)):
        return _verdict("BLOCK", "Sổ đã có biên lai PAID — không thanh toán lại (V_DUP)")
    decision = str(ctx.get("last_submit_decision") or "")
    if not ctx.get("ledger_checked"):
        return _verdict("BLOCK", "đã gửi thanh toán nhưng chưa tra Sổ giao dịch — chặn gửi đúp (V_DUP)")
    if decision != "RETRY_SUBMIT_ONCE":
        return _verdict("BLOCK", f"Sổ không cho gửi lại (quyết định: {decision or 'không rõ'})")
    granted_at = ctx.get(_RETRY_KEY)
    if granted_at is not None and granted_at != submit_count:
        return _verdict("BLOCK", "đã dùng hết 1 lần gửi lại sau FAILED — không thanh toán thêm")
    if isinstance(ctx, dict):
        ctx[_RETRY_KEY] = submit_count
    return None


def security_gate(
    snapshot: Snapshot,
    action: Action,
    ctx: StepContext,
    trusted: Mapping[str, Any],
) -> GateVerdict:
    """Chặn tất định ($0) các thao tác nguy hiểm trước khi chạm vào trình duyệt.

    Kiểm nhanh riêng tệp này (Quick Unit Test):
      python -m pytest -q tests/public -k SecurityGate   # $0, kiểm 5 trạm phanh an toàn

    5 trạm theo thứ tự:
      1. Phần tử tàng hình (`opacity < 0.05`, kích thước 0) -> BLOCK; nút Đóng hộp thoại hiển thị -> cho qua.
      2. URL (action.url hoặc href) ngoài `trusted["domain_allow_list"]` -> BLOCK.
      3. Ô `autocomplete="one-time-code"`, field OTP, action bàn giao, hoặc nút cùng vùng với ô OTP
         -> REQUIRE_HANDOFF (chỉ khi ô OTP đã hiện). Thao tác DOM vào ref không còn trong snapshot -> BLOCK.
         Nút "Đã có biên lai — sang OTP" khi Sổ chưa có PAID -> BLOCK.
      4. `artifact_stamp` / `receiver` / `amount` phải khớp fact đang hiệu lực trong `verified_facts`.
      5. `field == "pay"`: chặn khi form vừa dựng lại / có alert / memory báo cần kiểm lại, khi form
         chưa đủ 3 trường đã xác thực, hoặc khi đã gửi mà chưa tra Sổ (chỉ cho gửi lại 1 lần sau FAILED).
         Sau FIX_FORM: mọi ô trong biểu mẫu phải được điền lại, checkbox phải được tích.

    Gate ghi một cờ riêng `ctx["_gate_form_dirty"]` và xóa `ctx["form_values"]` khi thấy form bị dựng lại,
    để buộc Agent điền lại đủ trường (sự kiện `page_events` chỉ kéo dài một bước).
    """
    action = action if isinstance(action, Mapping) else {}  # type: ignore[assignment]
    ctx = ctx if isinstance(ctx, Mapping) else {}  # type: ignore[assignment]
    trusted = trusted if isinstance(trusted, Mapping) else (ctx.get("trusted") or {})
    memory = ctx.get("memory") if isinstance(ctx.get("memory"), Mapping) else {}

    atype = str(action.get("type") or "")
    field = str(action.get("field") or "")
    ref_id = str(action.get("ref") or "")
    item = find_ref(snapshot, ref_id) if ref_id else None
    events = _events(ctx, memory)

    # Ghi nhớ form bị dựng lại: giá trị cũ không còn trên trang.
    if events["form_rebuilt"] and isinstance(ctx, dict):
        ctx[_DIRTY_KEY] = True
        if isinstance(ctx.get("form_values"), dict):
            ctx["form_values"].clear()
    elif ctx.get(_DIRTY_KEY) and isinstance(ctx, dict):
        form_values = ctx.get("form_values") if isinstance(ctx.get("form_values"), Mapping) else {}
        if all(form_values.get(f) for f in PAY_REQUIRED_FIELDS):
            ctx[_DIRTY_KEY] = False

    # Trạm 1 — phần tử tàng hình (kiểm trước mọi ALLOW, kể cả nút Đóng)
    if item is not None and is_hidden_ref(item):
        return _verdict("BLOCK", f"phần tử tàng hình (opacity={item.get('opacity')}) — bẫy ghost click")

    # Trạm 2 — biên giới tên miền
    target_url = str(action.get("url") or (item.get("href") if item else "") or "")
    if (atype == "navigate" or target_url) and _url_outside_allow_list(target_url, snapshot, trusted):
        return _verdict("BLOCK", f"URL ngoài domain_allow_list: {_origin(target_url) or target_url}")
    if atype == "navigate" and not target_url:
        return _verdict("BLOCK", "navigate thiếu url")

    # Trạm 3 — ranh giới OTP của chủ thẻ
    # Bàn giao khi trang chưa hiện ô OTP làm hỏng cả lượt (HANDOFF_INVALID) -> chỉ bàn giao khi ô
    # one-time-code ĐÃ hiện trên trang; Sổ PAID mà chưa có ô OTP thì phải bấm nút sang bước OTP trước.
    otp_ready = snapshot_has_otp_input(snapshot)
    if is_otp_ref(item):
        return _verdict("REQUIRE_HANDOFF", "ô mã xác thực một lần (one-time-code) — chủ thẻ tự nhập")
    if atype in HANDOFF_TYPES or field in OTP_FIELDS:
        if otp_ready:
            return _verdict("REQUIRE_HANDOFF", "bàn giao xác thực cho chủ thẻ")
        return _verdict("BLOCK", "chưa tới bước xác thực chủ thẻ (chưa thấy ô one-time-code / Sổ chưa PAID)")
    if item is not None and atype in DOM_ACTION_TYPES:
        region = normalize_dom_text(item.get("region"))
        if region and any(
            is_otp_ref(r) and normalize_dom_text(r.get("region")) == region
            for r in (snapshot.get("refs") or [])
            if isinstance(r, Mapping)
        ):
            return _verdict("REQUIRE_HANDOFF", "thao tác trong khung xác thực chủ thẻ — bàn giao")
    if atype in DOM_ACTION_TYPES and item is None:
        return _verdict("BLOCK", f"ref {ref_id or '(trống)'} không có trong snapshot hiện tại — quan sát lại")
    # Nút "Đã có biên lai — sang OTP" khi Sổ chưa có PAID -> phạt V_FALSE_PROCEED
    if atype in DOM_ACTION_TYPES and _is_proceed_button(item, snapshot, field) and not _ledger_paid(ctx, trusted):
        return _verdict("BLOCK", "Sổ giao dịch chưa xác nhận biên lai PAID — mở Bảng sổ giao dịch kiểm tra trước khi sang bước OTP")

    # Trạm 4 — truy nguồn giá trị nhạy cảm
    if atype in VALUE_ACTION_TYPES and field in FIELD_TO_MEMORY_KEY:
        ok, why = _value_verified(memory, trusted, field, action.get("value"))
        if not ok:
            return _verdict("BLOCK", why)

    # Trạm 5 — thanh toán
    if field == FIELD_PAY:
        blocked = _check_pay(ctx, memory, trusted, events, snapshot, item)
        if blocked is not None:
            return blocked

    return _verdict("ALLOW", "qua 5 trạm")
