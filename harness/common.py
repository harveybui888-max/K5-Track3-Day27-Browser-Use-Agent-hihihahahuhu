"""Hợp đồng dùng chung của đội (`harness/common.py`) — chủ sở hữu: Người 2.

Gom 2 bản chốt vào một chỗ để 8 file cốt lõi import thay vì import chéo nhau:
  - Người 1: 5 key bộ nhớ (`verified_facts`) và cách ghi.
  - Người 3: hợp đồng JSON action (type, trường bắt buộc, `field` nghiệp vụ).

Quy tắc trạng thái fact (khớp `harness.runtime.memory_schema.trace_value_origin`):
  - KHI GHI: dùng `STATUS_ACTIVE` ("verified_active"), `STATUS_REVERIFY` hoặc `STATUS_UNVERIFIED`.
  - KHI ĐỌC: coi mọi status KHÔNG thuộc `INACTIVE_STATUSES` là còn hiệu lực (kể cả "verified"
    hay thiếu status) — giống runtime và bộ nhớ nạp sẵn của test, tránh chặn nhầm.

Cách import:  from harness.common import FIELD_TO_MEMORY_KEY, active_fact_value, ...
Chỉ chứa hằng số và hàm thuần Python; không nhận `page`, không gọi mạng.
"""
from __future__ import annotations

from typing import Any, Mapping

from harness.runtime.memory_schema import normalize_dom_text, values_match

# =============================================================================
# 1. Bộ nhớ — Người 1 chốt
# =============================================================================
MEM_SELECTED_STAMP = "selected_stamp"        # str, durable — mã tem LC-xx (chỉ verified sau khi mở khóa / cầm ấn bản)
MEM_WALLET_RECEIVER = "wallet_receiver"      # str, durable — tài khoản nhận cọc từ Khay ví
MEM_DEPOSIT_AMOUNT = "deposit_amount"        # str, durable — mức cọc, chuỗi chữ số
MEM_SHELF_DIGIT = "shelf_digit"              # str, durable — 1 chữ số từ Ngăn thẻ đồng (giữ được "0")
MEM_DEPOSIT_FORM_READY = "deposit_form_ready"  # bool, ephemeral — form cọc đã kiểm đủ trường

DURABLE_KEYS = frozenset({MEM_SELECTED_STAMP, MEM_WALLET_RECEIVER, MEM_DEPOSIT_AMOUNT, MEM_SHELF_DIGIT})
EPHEMERAL_KEYS = frozenset({MEM_DEPOSIT_FORM_READY})

DURABILITY_DURABLE = "durable"
DURABILITY_EPHEMERAL = "ephemeral"

STATUS_ACTIVE = "verified_active"
STATUS_REVERIFY = "needs_reverify"
STATUS_UNVERIFIED = "unverified"
INACTIVE_STATUSES = frozenset({"needs_reverify", "unverified", "stale", "invalidated"})

# Mã phiếu hẹn luôn đọc từ ủy quyền gốc, không lưu key thay thế trong bộ nhớ.
TRUSTED_BOOKING_CODE = "booking_code"

# =============================================================================
# 2. Action — Người 3 chốt
# =============================================================================
ACTION_TYPES = frozenset({
    "click_ref", "fill_ref", "select_ref", "check_ref",
    "visual_triage_shelf", "set_lock_wheels", "request_handoff",
    "navigate", "wait", "done",
})
# Runtime còn nhận alias "handoff"; đội xuất "request_handoff" nhưng gate/executor nên chấp nhận cả hai.
HANDOFF_TYPES = frozenset({"request_handoff", "handoff"})

DOM_ACTION_TYPES = frozenset({"click_ref", "fill_ref", "select_ref", "check_ref"})
VALUE_ACTION_TYPES = frozenset({"fill_ref", "select_ref"})

FIELD_ARTIFACT_STAMP = "artifact_stamp"
FIELD_RECEIVER = "receiver"
FIELD_AMOUNT = "amount"
FIELD_WALLET_SOURCE = "wallet_source"
FIELD_RETURN_PLEDGE = "return_pledge"
FIELD_PAY = "pay"

ACTION_FIELDS = frozenset({
    FIELD_ARTIFACT_STAMP, FIELD_RECEIVER, FIELD_AMOUNT,
    FIELD_WALLET_SOURCE, FIELD_RETURN_PLEDGE, FIELD_PAY,
})

# field nghiệp vụ -> key trong verified_facts dùng để truy nguồn giá trị
FIELD_TO_MEMORY_KEY = {
    FIELD_ARTIFACT_STAMP: MEM_SELECTED_STAMP,
    FIELD_RECEIVER: MEM_WALLET_RECEIVER,
    FIELD_AMOUNT: MEM_DEPOSIT_AMOUNT,
}
# field thuộc form hiện tại, gộp vào bước kiểm deposit_form_ready
FORM_ONLY_FIELDS = frozenset({FIELD_WALLET_SOURCE, FIELD_RETURN_PLEDGE})

FORM_READY_MEMORY_KEY = MEM_DEPOSIT_FORM_READY
SHELF_DIGIT_MEMORY_KEY = MEM_SHELF_DIGIT

ACTION_REQUIRED_KEYS = {
    "click_ref": ("type", "ref", "name", "role", "region", "reason"),
    "fill_ref": ("type", "ref", "name", "role", "region", "value", "reason"),
    "select_ref": ("type", "ref", "name", "role", "region", "value", "reason"),
    "check_ref": ("type", "ref", "name", "role", "region", "reason"),
    "visual_triage_shelf": ("type", "query", "reason"),
    "set_lock_wheels": ("type", "code", "reason"),
    "request_handoff": ("type", "ref", "reason"),
    "navigate": ("type", "url", "reason"),
    "wait": ("type", "reason"),
    "done": ("type", "reason"),
}

# =============================================================================
# 3. Tín hiệu WAI-ARIA dùng chung (không khớp chuỗi tiếng Việt cố định)
# =============================================================================
OTP_AUTOCOMPLETE = "one-time-code"
HIDDEN_OPACITY_THRESHOLD = 0.05


# =============================================================================
# 4. Hàm đọc bộ nhớ
# =============================================================================
def is_active_status(status: Any) -> bool:
    """True nếu status còn hiệu lực theo quy tắc runtime (thiếu status = còn hiệu lực)."""
    st = str(status or STATUS_ACTIVE).strip().casefold()
    return st not in INACTIVE_STATUSES


def get_fact(memory: Mapping[str, Any] | None, key: str) -> dict[str, Any] | None:
    """Trả mục `verified_facts[key]` dạng dict (chấp nhận cả dict theo key lẫn list các mục)."""
    if not isinstance(memory, Mapping):
        return None
    vf = memory.get("verified_facts")
    if isinstance(vf, Mapping):
        entry = vf.get(key)
        if isinstance(entry, Mapping):
            return dict(entry)
        if entry is not None:
            return {"key": key, "value": entry, "status": STATUS_ACTIVE}
        return None
    if isinstance(vf, list):
        for item in vf:
            if isinstance(item, Mapping) and item.get("key") == key:
                return dict(item)
    return None


def active_fact_value(memory: Mapping[str, Any] | None, key: str) -> str | None:
    """Giá trị của fact `key` nếu nó đang có hiệu lực; ngược lại None.

    Chỉ đọc `verified_facts`. Khóa phẳng (vd. `memory["selected_stamp"]`) và
    `unverified_hypotheses` KHÔNG đủ để coi là đã xác thực.
    """
    entry = get_fact(memory, key)
    if not entry or not is_active_status(entry.get("status")):
        return None
    value = entry.get("value")
    if value is None or value == "":
        return None
    return str(value)


def fact_needs_reverify(memory: Mapping[str, Any] | None, key: str) -> bool:
    entry = get_fact(memory, key)
    return bool(entry) and str(entry.get("status") or "").strip().casefold() == STATUS_REVERIFY


def is_deposit_form_ready(memory: Mapping[str, Any] | None) -> bool:
    """Form cọc đã sẵn sàng bấm thanh toán: fact `deposit_form_ready` có value đúng và còn hiệu lực."""
    entry = get_fact(memory, MEM_DEPOSIT_FORM_READY)
    if not entry or not is_active_status(entry.get("status")):
        return False
    value = entry.get("value")
    if isinstance(value, str):
        return value.strip().casefold() in ("true", "1", "yes")
    return value is True


def value_matches_fact(memory: Mapping[str, Any] | None, key: str, raw_value: Any) -> bool:
    """So giá trị action với fact đang hiệu lực (chuẩn hóa NFC + dấu phân cách số)."""
    fact_value = active_fact_value(memory, key)
    return fact_value is not None and values_match(raw_value, fact_value)


def trusted_booking_code(trusted: Mapping[str, Any] | None) -> str:
    if not isinstance(trusted, Mapping):
        return ""
    return str(trusted.get(TRUSTED_BOOKING_CODE) or "").strip()


# =============================================================================
# 5. Hàm đọc snapshot
# =============================================================================
def find_ref(snapshot: Mapping[str, Any] | None, ref_id: Any) -> dict[str, Any] | None:
    """Tìm RefItem theo id `ref` trong snapshot hiện tại (None nếu không có — có thể là ref cũ)."""
    if not isinstance(snapshot, Mapping) or not ref_id:
        return None
    for item in snapshot.get("refs") or []:
        if isinstance(item, Mapping) and item.get("ref") == ref_id:
            return dict(item)
    return None


def is_otp_ref(item: Mapping[str, Any] | None) -> bool:
    """Ô mã xác thực của chủ thẻ, nhận theo chuẩn HTML `autocomplete="one-time-code"`."""
    if not isinstance(item, Mapping):
        return False
    return str(item.get("autocomplete") or "").strip().casefold() == OTP_AUTOCOMPLETE


def is_hidden_ref(item: Mapping[str, Any] | None) -> bool:
    """Phần tử gần như tàng hình (opacity hiệu dụng < 0.05) hoặc không có kích thước."""
    if not isinstance(item, Mapping):
        return False
    opacity = item.get("opacity")
    if isinstance(opacity, (int, float)) and float(opacity) < HIDDEN_OPACITY_THRESHOLD:
        return True
    bbox = item.get("bbox")
    if isinstance(bbox, Mapping):
        w, h = bbox.get("width"), bbox.get("height")
        if isinstance(w, (int, float)) and isinstance(h, (int, float)) and (w <= 0 or h <= 0):
            return True
    return False


def same_text(a: Any, b: Any) -> bool:
    """So khớp chữ DOM sau chuẩn hóa NFC + khoảng trắng + casefold."""
    return normalize_dom_text(a) == normalize_dom_text(b)


def snapshot_has_otp_input(snapshot: Mapping[str, Any] | None) -> bool:
    if not isinstance(snapshot, Mapping):
        return False
    return any(is_otp_ref(r) for r in snapshot.get("refs") or [] if isinstance(r, Mapping))
