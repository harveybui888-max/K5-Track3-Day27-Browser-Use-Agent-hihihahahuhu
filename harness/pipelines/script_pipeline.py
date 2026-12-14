"""Mô-đun [1] — Kịch bản Playwright thuần $0 cho Tiền Sảnh & cờ chuyển quyền sang Agent (`harness/pipelines/script_pipeline.py`)."""
from __future__ import annotations

from typing import Any, Mapping


def _fallback(error_code: str, detail: str) -> dict[str, Any]:
    return {"ok": False, "passed": False, "error_code": error_code, "fallback_to_agent": True, "detail": detail}


def run_script_pipeline(page: Any, credentials: Mapping[str, Any]) -> dict[str, Any]:
    """Chạy form Tiền Sảnh tĩnh và xác nhận dấu hiệu qua phòng trên DOM."""
    from playwright.sync_api import Error as PlaywrightError

    fields = (
        ("#member-id", "member_id"),
        ("#member-password", "password"),
        ("#booking-ref", "booking_code"),
    )
    if any(not credentials.get(key) for _, key in fields):
        return _fallback("MISSING_CREDENTIALS", "Thiếu thông tin đăng nhập được ủy thác.")

    try:
        inputs = [(page.locator(selector), key) for selector, key in fields]
        submit = page.locator("#btn-checkin-submit")
        controls = [locator for locator, _ in inputs] + [submit]
        if any(locator.count() != 1 for locator in controls):
            return _fallback("NOT_FOUND", "Cấu trúc form Tiền Sảnh không khớp kịch bản tĩnh.")
        static_form = page.locator(
            'form:has(> input#member-id ~ input#member-password[type="password"] '
            "~ input#booking-ref ~ button#btn-checkin-submit)"
        )
        if static_form.count() != 1:
            return _fallback("FORM_UNAVAILABLE", "Thứ tự hoặc kiểu trường của form Tiền Sảnh đã đổi.")

        if not all(locator.is_visible() for locator in controls):
            kiosk = page.locator('button[aria-controls="cu-kiosk"]')
            if kiosk.count() == 1 and kiosk.is_visible() and kiosk.is_enabled():
                kiosk.click(timeout=500)

        if any(locator.count() != 1 or not locator.is_visible() or not locator.is_enabled()
               for locator in controls) or any(not locator.is_editable() for locator, _ in inputs):
            return _fallback("FORM_UNAVAILABLE", "Form Tiền Sảnh chưa sẵn sàng để điền.")
        for locator, key in inputs:
            locator.fill(str(credentials[key]), timeout=150)
        submit.click(timeout=200)
        page.locator("main.room-m0.is-complete, main.room:not(.room-m0)").wait_for(
            state="visible", timeout=650
        )
    except PlaywrightError:
        return _fallback("CHECKIN_UNCONFIRMED", "Không xác nhận được Tiền Sảnh đã hoàn tất.")

    return {
        "ok": True,
        "passed": True,
        "error_code": "OK",
        "fallback_to_agent": False,
        "detail": "Giao diện xác nhận đã qua Tiền Sảnh bằng script $0.",
    }
