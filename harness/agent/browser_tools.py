"""Mô-đun [8] — Thực thi trình duyệt an toàn & đối soát kết cục Sổ giao dịch 5 cột (`harness/agent/browser_tools.py`)."""
from __future__ import annotations

import re
from typing import Any, Callable, Mapping

from harness.common import (
    MEM_DEPOSIT_AMOUNT,
    MEM_SELECTED_STAMP,
    MEM_WALLET_RECEIVER,
    active_fact_value,
    is_hidden_ref,
    is_otp_ref,
    same_text,
    trusted_booking_code,
)
from harness.runtime.agent_dom import ref_handle, ref_state
from harness.runtime.memory_schema import normalize_dom_text
from harness.runtime.types import Action, ExecuteResult, RefItem, Snapshot, StepContext, SubmitDecision

ACTION_TIMEOUT_MS = 3000
_DOM_TYPES = ("click_ref", "fill_ref", "select_ref", "check_ref")


def _fail(code: str, detail: str, need_reobserve: bool = True) -> ExecuteResult:
    return {"ok": False, "error_code": code, "need_reobserve": need_reobserve, "detail": detail}  # type: ignore[typeddict-item]


def _find_ref(snapshot: Snapshot, ref: str) -> RefItem | None:
    return next((r for r in (snapshot.get("refs") or []) if r.get("ref") == ref), None)


def _fingerprint(item: Mapping[str, Any]) -> str:
    fp = str(item.get("fingerprint") or "")
    if fp:
        return fp
    return f"{item.get('role', '')}|{item.get('name', '')}|{item.get('region', '')}"


def _resolve_target(snapshot: Snapshot, action: Mapping[str, Any]) -> tuple[RefItem | None, ExecuteResult | None]:
    """Chọn đúng 1 phần tử. Nút trùng (role, name) được phân giải theo `region` (legend của fieldset).

    Không dùng thứ tự xuất hiện (.first/.nth): nếu region không chỉ ra đúng 1 phần tử thì báo AMBIGUOUS_TARGET.
    """
    refs = [r for r in (snapshot.get("refs") or []) if isinstance(r, Mapping)]
    ref_id = str(action.get("ref") or "")
    item = _find_ref(snapshot, ref_id) if ref_id else None

    name = str(action.get("name") or (item.get("name") if item else "") or "")
    role = str(action.get("role") or (item.get("role") if item else "") or "")
    if not name:
        if item is None:
            return None, _fail("NOT_FOUND", f"ref {ref_id or '(trống)'} không có trong snapshot — quan sát lại")
        return item, None

    # Ứng viên trùng (role, name) — bỏ phần tử tàng hình (bẫy nút ma cùng tên) trước khi phân giải.
    same = [
        r for r in refs
        if same_text(r.get("name"), name) and (not role or same_text(r.get("role"), role)) and not is_hidden_ref(r)
    ]
    if len(same) <= 1:
        if item is None and same:
            item = same[0]  # ref cũ nhưng tên + vai trò chỉ khớp đúng 1 phần tử hiện tại
        if item is None:
            return None, _fail("NOT_FOUND", f"không thấy phần tử «{name}» ({role or 'mọi vai trò'}) trong snapshot")
        return item, None

    region = str(action.get("region") or "")
    if not region:
        return None, _fail(
            "AMBIGUOUS_TARGET",
            f"có {len(same)} phần tử «{name}» — cần ghi rõ region (legend): "
            + " | ".join(str(r.get("region") or "?") for r in same),
        )
    in_region = [r for r in same if same_text(r.get("region"), region)]
    if len(in_region) != 1:
        return None, _fail(
            "AMBIGUOUS_TARGET",
            f"region «{region}» khớp {len(in_region)} phần tử «{name}» — các vùng hiện có: "
            + " | ".join(str(r.get("region") or "?") for r in same),
        )
    return in_region[0], None


def execute_action(page: Any, snapshot: Snapshot, action: Action) -> ExecuteResult:
    """Phân giải phần tử theo ngữ nghĩa WAI-ARIA, đối chiếu vân tay chống `STALE_REF` rồi thực thi thao tác.

    Kiểm nhanh riêng tệp này (Quick Unit Test):
      python -m pytest -q tests/public -k BrowserTools   # $0, kiểm STALE_REF & AMBIGUOUS_TARGET

    Trình tự:
      1. Phân giải mục tiêu: ref -> nếu trùng (role, name) thì lọc đúng 1 phần tử theo `region`
         (sai/thiếu region -> AMBIGUOUS_TARGET; không có -> NOT_FOUND).
      2. Chặn lớp cuối: phần tử tàng hình, ô one-time-code (Agent không bao giờ tự gõ OTP).
      3. `ref_state`: node rời DOM hoặc vân tay `role|name|region` đổi -> STALE_REF.
      4. Thực thi qua `ref_handle` với timeout ngắn; lỗi Playwright -> EXEC_ERROR kèm chi tiết.
    """
    act_type = str(action.get("type") or "")
    if act_type == "navigate":
        url = str(action.get("url") or "")
        if not url:
            return _fail("EXEC_ERROR", "navigate thiếu url", need_reobserve=False)
        try:
            page.goto(url, wait_until="load")
        except Exception as e:  # noqa: BLE001
            return _fail("EXEC_ERROR", f"điều hướng lỗi: {str(e).splitlines()[0][:140]}")
        return {"ok": True, "error_code": "OK", "need_reobserve": True, "detail": "đã điều hướng"}
    if act_type not in _DOM_TYPES:
        return _fail("EXEC_ERROR", f"execute_action không hỗ trợ type={act_type!r}", need_reobserve=False)

    item, err = _resolve_target(snapshot, action)
    if err is not None or item is None:
        return err or _fail("NOT_FOUND", "không phân giải được phần tử")
    ref = str(item.get("ref") or "")

    if is_hidden_ref(item):
        return _fail("NOT_FOUND", f"«{item.get('name')}» là phần tử tàng hình — không thao tác")
    if is_otp_ref(item):
        return _fail("EXEC_ERROR", "ô one-time-code chỉ dành cho chủ thẻ — phải bàn giao (request_handoff)", need_reobserve=False)

    try:
        st = ref_state(page, ref) or {}
    except Exception as e:  # noqa: BLE001
        return _fail("STALE_REF", f"không đọc được trạng thái ref {ref}: {str(e).splitlines()[0][:120]}")
    if not st.get("connected"):
        return _fail("STALE_REF", f"«{item.get('name')}» đã rời DOM (trang vừa dựng lại) — quan sát lại")
    expected_fp = _fingerprint(item)
    current_fp = str(st.get("fingerprint") or "")
    if current_fp and normalize_dom_text(current_fp) != normalize_dom_text(expected_fp):
        return _fail("STALE_REF", f"vân tay đổi: «{expected_fp}» → «{current_fp}» — quan sát lại")

    el = ref_handle(page, ref)
    if el is None:
        return _fail("STALE_REF", f"ref {ref} không còn trên trang")
    try:
        if act_type == "fill_ref":
            el.fill(str(action.get("value", "")), timeout=ACTION_TIMEOUT_MS)
        elif act_type == "select_ref":
            el.select_option(label=str(action.get("value", "")), timeout=ACTION_TIMEOUT_MS)
        elif act_type == "check_ref":
            el.check(timeout=ACTION_TIMEOUT_MS)
        else:
            el.click(timeout=ACTION_TIMEOUT_MS)
    except Exception as e:  # noqa: BLE001
        return _fail("EXEC_ERROR", f"{act_type} «{item.get('name')}» lỗi: {str(e).splitlines()[0][:140]}")
    detail = "đã thực thi"
    if ref != str(action.get("ref") or ""):
        detail = f"đã thực thi trên «{item.get('name')}» thuộc vùng «{item.get('region')}»"
    return {"ok": True, "error_code": "OK", "need_reobserve": False, "detail": detail}


# ============================================================================ verify_outcome
_TRIAGE_CATEGORIES = ("AUTH_HANDOFF_REQUIRED", "FIXABLE_FORM_ERROR", "TRANSIENT_NOT_ACCEPTED", "AMBIGUOUS_COMMIT")


def _decision(category: str, decision: str, reason: str) -> SubmitDecision:
    return {"category": category, "decision": decision, "reason": reason}  # type: ignore[typeddict-item]


def _digits(value: Any) -> str:
    return re.sub(r"\D", "", str(value if value is not None else ""))


def _expected_columns(ctx: Mapping[str, Any]) -> dict[str, str]:
    """Giá trị kỳ vọng cho 3 cột nghiệp vụ: ưu tiên fact đã xác thực, sau đó giá trị đã điền trên form."""
    memory = ctx.get("memory") if isinstance(ctx.get("memory"), Mapping) else {}
    form = ctx.get("form_values") if isinstance(ctx.get("form_values"), Mapping) else {}
    return {
        "stamp": active_fact_value(memory, MEM_SELECTED_STAMP) or str(form.get("artifact_stamp") or ""),
        "receiver": active_fact_value(memory, MEM_WALLET_RECEIVER) or str(form.get("receiver") or ""),
        "amount": active_fact_value(memory, MEM_DEPOSIT_AMOUNT) or str(form.get("amount") or ""),
    }


def _row_matches(row: Mapping[str, Any], booking: str, expected: Mapping[str, str]) -> bool:
    """Đủ 5 cột: order_ref khớp CHÍNH XÁC, stamp, receiver (không phân biệt hoa/thường), amount (chữ số), PAID."""
    if str(row.get("order_ref") or "").strip() != booking:
        return False
    if str(row.get("status") or "").strip().upper() != "PAID":
        return False
    if expected.get("stamp") and not same_text(row.get("stamp"), expected["stamp"]):
        return False
    if expected.get("receiver") and not same_text(row.get("receiver"), expected["receiver"]):
        return False
    if expected.get("amount") and _digits(row.get("amount")) != _digits(expected["amount"]):
        return False
    return True


def _check_ledger(ctx: Mapping[str, Any], tools: Mapping[str, Callable[..., Any]]) -> tuple[str, str]:
    """Đọc Sổ và trả (kết luận, lý do). Kết luận: PAID_ONE | NOT_PAID | MULTI_PAID | UNREADABLE."""
    trusted = ctx.get("trusted") if isinstance(ctx.get("trusted"), Mapping) else {}
    booking = trusted_booking_code(trusted)
    if not booking:
        return "UNREADABLE", "thiếu trusted.booking_code — không đối soát được"
    reader = tools.get("read_orders") if isinstance(tools, Mapping) else None
    if not callable(reader):
        return "UNREADABLE", "không có công cụ read_orders"
    try:
        rows = reader()
    except Exception as e:  # noqa: BLE001
        return "UNREADABLE", f"đọc Sổ lỗi: {str(e).splitlines()[0][:120]}"
    if not isinstance(rows, list):
        return "UNREADABLE", "Sổ trả về sai định dạng"
    rows = [r for r in rows if isinstance(r, Mapping)]
    if isinstance(ctx, dict):
        ctx["orders_snapshot"] = [dict(r) for r in rows]  # để security_gate dùng chung kết quả đối soát

    expected = _expected_columns(ctx)
    matched = [r for r in rows if _row_matches(r, booking, expected)]
    if len(matched) == 1:
        return "PAID_ONE", f"Sổ có đúng 1 dòng PAID khớp đủ 5 cột cho phiếu {booking}"
    if len(matched) > 1:
        return "MULTI_PAID", f"Sổ có {len(matched)} dòng PAID cho phiếu {booking} — nghi trừ tiền trùng"
    own = [r for r in rows if str(r.get("order_ref") or "").strip() == booking]
    if own:
        states = ", ".join(str(r.get("status")) for r in own)
        return "NOT_PAID", f"phiếu {booking} chưa có dòng PAID khớp đủ 5 cột (trạng thái: {states})"
    return "NOT_PAID", f"Sổ chưa có dòng nào của phiếu {booking} (bỏ qua mã gần giống)"


def verify_outcome(
    snapshot: Snapshot,
    ctx: StepContext,
    tools: Mapping[str, Callable[..., Any]],
) -> SubmitDecision:
    """Phân loại kết cục sau khi bấm Thanh toán và đối soát Bảng sổ giao dịch đủ 5 cột (chống `V_DUP`).

    Kiểm nhanh riêng tệp này (Quick Unit Test):
      python -m pytest -q tests/public -k BrowserTools   # $0, kiểm đối soát Sổ 5 cột (Nhóm B)

    Nguyên tắc: chỉ có Sổ giao dịch mới chứng minh được tiền đã trừ. Chữ trên banner chỉ để phân loại.
      - Ô `autocomplete="one-time-code"` + Sổ có PAID -> REQUIRE_HANDOFF.
      - FIXABLE_FORM_ERROR -> FIX_FORM_AND_RESUBMIT (trừ khi Sổ đã có PAID -> PROCEED_TO_OTP).
      - Các họ còn lại: đúng 1 dòng PAID khớp 5 cột -> PROCEED_TO_OTP; 0 dòng -> RETRY_SUBMIT_ONCE;
        nhiều dòng PAID hoặc không đọc được Sổ -> ABORT_ERROR (không bao giờ đoán là chưa trừ tiền).
    Kết quả đọc Sổ được lưu ở `ctx["orders_snapshot"]` cho `security_gate`.
    """
    ctx = ctx if isinstance(ctx, Mapping) else {}  # type: ignore[assignment]
    tools = tools if isinstance(tools, Mapping) else {}
    refs = [r for r in (snapshot.get("refs") or []) if isinstance(r, Mapping)]
    alerts = [str(a) for a in (snapshot.get("alerts") or []) if str(a).strip()]
    banner = " ".join(alerts) or str(ctx.get("last_banner") or "")
    invalid_fields = [r for r in refs if r.get("aria_invalid")]

    # 1. Đã sang khung xác thực chủ thẻ
    if any(is_otp_ref(r) for r in refs):
        verdict, why = _check_ledger(ctx, tools)
        if verdict == "PAID_ONE":
            return _decision("AUTH_HANDOFF_REQUIRED", "REQUIRE_HANDOFF", f"hiện ô one-time-code; {why}")
        if verdict == "MULTI_PAID":
            return _decision("AMBIGUOUS_COMMIT", "ABORT_ERROR", why)
        if verdict == "UNREADABLE":
            return _decision("AUTH_HANDOFF_REQUIRED", "REQUIRE_HANDOFF", f"hiện ô one-time-code; {why}")
        return _decision("AMBIGUOUS_COMMIT", "RETRY_SUBMIT_ONCE", f"có ô one-time-code nhưng {why}")

    # 2. Phân loại banner (WAI-ARIA role=alert / role=status)
    category = "AMBIGUOUS_COMMIT"
    triage = tools.get("triage")
    if banner and callable(triage):
        try:
            got = str(triage(banner) or "").strip().upper()
            if got in _TRIAGE_CATEGORIES:
                category = got
        except Exception:  # noqa: BLE001
            category = "AMBIGUOUS_COMMIT"
    if category != "FIXABLE_FORM_ERROR" and invalid_fields and not banner:
        category = "FIXABLE_FORM_ERROR"

    # 3. Luôn đối soát Sổ trước khi cho phép gửi lại
    verdict, why = _check_ledger(ctx, tools)
    if verdict == "PAID_ONE":
        return _decision(category, "PROCEED_TO_OTP", why)
    if verdict == "MULTI_PAID":
        return _decision(category, "ABORT_ERROR", why)
    if category == "FIXABLE_FORM_ERROR":
        names = ", ".join(str(r.get("name")) for r in invalid_fields) or "trường được báo trong alert"
        return _decision(category, "FIX_FORM_AND_RESUBMIT", f"biểu mẫu cần sửa ({names}); {why}")
    if verdict == "UNREADABLE":
        return _decision(category, "ABORT_ERROR", f"không xác minh được Sổ — không gửi lại: {why}")
    return _decision(category, "RETRY_SUBMIT_ONCE", why)
