"""Mô-đun [3] — Chưng cất Bộ nhớ 3 ngăn thuần Python (`harness/agent/memory.py`, 0 cần trình duyệt, 0 import `perception`)."""
from __future__ import annotations

import re
from typing import Any, Mapping

from harness.runtime.memory_schema import ensure_memory_structure
from harness.runtime.types import Snapshot

_STAMP = r"\b(LC-[0-9]+)\b"
_BOOK_STAMP = re.compile(
    rf"(?:gáy sách in mã tem|tem lưu chiểu in trên gáy)"
    rf"(?:[^\S\n]*·[^\S\n]*vị trí[^\S\n]+[0-9]+)?\s*[:：]?\s*{_STAMP}",
    re.IGNORECASE,
)
_CARRIED_STAMP = re.compile(rf"ấn bản đang cầm\s*[:：]\s*{_STAMP}", re.IGNORECASE)
_LOCK_OPEN = re.compile(
    r"(?:hộp kh[oó]a đồng\s*:?\s*đã mở|đã mở kh[oó]a thành công|xác nhận ấn bản)",
    re.IGNORECASE,
)
_SHELF_ROOM_TITLE = re.compile(r"(?:màn\s+[0-9]+\s*·\s*)?phòng mục lục", re.IGNORECASE)
_WALLET_RECEIVER = re.compile(
    r"tài khoản nhận cọc(?: chính thức(?: của thư viện)?)?\s*[:：]?\s*"
    r"((?-i:TK-(?:[A-Z0-9]+-)*[0-9]+))(?=Copy\b|\b)",
    re.IGNORECASE,
)
_DEPOSIT_AMOUNT = re.compile(
    r"mức cọc quy định\s*[:：]?\s*([0-9]+(?:[., \u00a0][0-9]{3})*)"
    r"\s*(?:đồng|VNĐ|VND|đ)(?=\b|Copy\b)",
    re.IGNORECASE,
)
_SHELF_DIGIT = re.compile(r"ngăn kệ số\s*[:：]\s*([0-9])\b", re.IGNORECASE)


def _entries(container: Any) -> list[Any]:
    return list(container.values()) if isinstance(container, dict) else container


def _remove_unverified(memory: dict[str, Any], key: str, value: str) -> None:
    container = memory["unverified_hypotheses"]
    items = container.items() if isinstance(container, dict) else enumerate(container)
    for index, entry in reversed(list(items)):
        if isinstance(entry, dict) and entry.get("key") == key and entry.get("value") == value:
            del container[index]


def _read_page_events(memory: Mapping[str, Any], ctx: Mapping[str, Any] | None = None) -> dict[str, bool]:
    """Đọc 3 cờ chuyển trạng thái DOM khách quan (`room_changed`, `alert_appeared`, `form_rebuilt`)."""
    out = {"room_changed": False, "alert_appeared": False, "form_rebuilt": False}
    prog = memory.get("progress_log")
    sources = [
        memory.get("page_events"),
        prog.get("page_events") if isinstance(prog, Mapping) else None,
        ctx.get("page_events") if isinstance(ctx, Mapping) else None,
    ]
    for src in sources:
        if isinstance(src, Mapping):
            for k in out:
                if src.get(k):
                    out[k] = True
    return out


def _put_unverified(
    memory: dict[str, Any],
    key: str,
    value: str,
    *,
    step: int,
    exact_text: str = "",
    channel: str = "dom_text",
) -> None:
    """Ghi một quan sát/ứng viên CHƯA qua xác nhận vào ngăn `unverified_hypotheses`."""
    _remove_unverified(memory, key, value)
    entry = {
        "key": key,
        "value": value,
        "status": "unverified",
        "evidence": {"channel": channel, "exact_text": exact_text or value, "step": step},
    }
    hypotheses = memory["unverified_hypotheses"]
    if isinstance(hypotheses, dict):
        hypotheses[f"{key}:{value}"] = entry
    else:
        hypotheses.append(entry)


def _put_verified(
    memory: dict[str, Any],
    key: str,
    value: str | bool,
    *,
    durability: str,
    channel: str,
    step: int,
    exact_text: str = "",
    status: str = "verified_active",
) -> None:
    """Ghi một dữ kiện ĐÃ XÁC THỰC vào ngăn `verified_facts` (`durability`: `"durable"` | `"ephemeral"`)."""
    ev: dict[str, Any] = {"channel": channel, "step": step}
    if exact_text:
        ev["exact_text"] = exact_text
    entry = {
        "key": key,
        "value": value,
        "durability": durability,
        "status": status,
        "evidence": ev,
    }
    facts = memory["verified_facts"]
    if isinstance(facts, dict):
        facts[key] = entry
    else:
        facts[:] = [item for item in facts if not (isinstance(item, dict) and item.get("key") == key)]
        facts.append(entry)


def _remember_stamp(memory: dict[str, Any], text: str, statuses: list[str], step: int) -> None:
    if memory.get("selected_stamp"):
        return

    candidate = _BOOK_STAMP.search(text)
    if candidate:
        _put_unverified(
            memory, "selected_stamp", candidate[1].upper(), step=step, exact_text=candidate[0]
        )

    held = _CARRIED_STAMP.search(text)
    evidence = held or _LOCK_OPEN.search(text)
    status_evidence = next(
        (line for line in statuses if _CARRIED_STAMP.search(line) or _LOCK_OPEN.search(line)), ""
    )
    candidates = {
        entry["value"] for entry in _entries(memory["unverified_hypotheses"])
        if isinstance(entry, dict) and entry.get("key") == "selected_stamp"
        and isinstance(entry.get("value"), str)
    }
    rooms_completed = memory["progress_log"]["rooms_completed"]
    shelf_completed = any(_SHELF_ROOM_TITLE.fullmatch(str(room).strip()) for room in rooms_completed)
    confirmed = held or (re.search(_STAMP, status_evidence, re.IGNORECASE) if status_evidence else None)
    stamp = confirmed[1].upper() if confirmed else None
    if stamp is None and (evidence or status_evidence or shelf_completed) and len(candidates) == 1:
        stamp = next(iter(candidates))
    if stamp is None:
        return

    if evidence:
        channel, exact_text = "dom_text", evidence[0]
    elif status_evidence:
        channel, exact_text = "dom_status", status_evidence
    else:
        channel, exact_text = "room_progress", "Phòng Mục Lục"
    _put_verified(
        memory, "selected_stamp", stamp, durability="durable", channel=channel, step=step,
        exact_text=exact_text,
    )
    _remove_unverified(memory, "selected_stamp", stamp)


def update_memory(
    snapshot: Snapshot,
    memory: dict[str, Any],
    ctx: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Cập nhật dữ kiện và giả thuyết từ snapshot, giữ tiến trình do runtime quản lý."""
    ensure_memory_structure(memory)
    text = str(snapshot.get("text") or "")
    snapshot_id = re.fullmatch(r"s(\d+)", snapshot.get("snapshot_id") or "")
    step = int(snapshot_id[1]) if snapshot_id else int((ctx or {}).get("step_index") or 0)
    events = _read_page_events(memory, ctx)

    if re.search(r"khay ví|thẻ ví thành viên", text, re.IGNORECASE):
        for key, pattern in (("wallet_receiver", _WALLET_RECEIVER), ("deposit_amount", _DEPOSIT_AMOUNT)):
            if match := pattern.search(text):
                value = match[1].upper() if key == "wallet_receiver" else re.sub(r"[^0-9]", "", match[1])
                _put_verified(memory, key, value, durability="durable", channel="dom_text",
                              step=step, exact_text=match[0])
    if digit := _SHELF_DIGIT.search(text):
        _put_verified(memory, "shelf_digit", digit[1], durability="durable", channel="dom_text",
                      step=step, exact_text=digit[0])
    _remember_stamp(memory, text, snapshot.get("statuses") or [], step)

    invalid = any(ref.get("aria_invalid") for ref in snapshot.get("refs") or [])
    form_rebuilt = events["form_rebuilt"] or snapshot.get("form_rebuilt")
    if events["alert_appeared"] or form_rebuilt or snapshot.get("alerts") or invalid:
        for entry in _entries(memory["verified_facts"]):
            if isinstance(entry, dict) and entry.get("durability") == "ephemeral":
                entry["status"] = "needs_reverify"
        _put_verified(memory, "deposit_form_ready", False, durability="ephemeral",
                      channel="form_state", step=step, status="needs_reverify")
    return memory
