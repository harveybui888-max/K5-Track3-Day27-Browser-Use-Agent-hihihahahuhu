"""Route by current WAI-ARIA evidence, independently of room order."""
from __future__ import annotations

from harness.runtime.models_catalog import cheapest_chat_model
from harness.runtime.types import ModelRoute, Snapshot, StepContext


def select_model(snapshot: Snapshot, ctx: StepContext) -> ModelRoute:
    refs = snapshot.get("refs") or []
    # Controls describe the current scene more reliably than long page text
    # which can include navigation labels for all four rooms.
    controls = " ".join(
        str(r.get(k) or "") for r in refs for k in ("name", "region")
    ).casefold()
    text = " ".join((str(snapshot.get("text") or ""), controls)).casefold()
    images = [r for r in refs if r.get("role") == "img"
              and float(r.get("opacity", 1.0)) >= 0.05]
    shelf = len(images) >= 2 and any(
        word in text for word in ("kệ", "giá trưng bày", "ấn bản", "bìa sách", "shelf")
    )
    otp = any(r.get("autocomplete") == "one-time-code" for r in refs)

    def detect(source: str) -> str | None:
        if any(w in source for w in ("thu ngân", "nhận cọc", "thanh toán", "nguồn ví", "giao dịch")):
            return "thu_ngan"
        if any(w in source for w in ("khí áp", "bao gói", "quy chế bảo quản", "hồ sơ ấn bản")):
            return "khi_ap"
        if any(w in source for w in ("tờ dặn", "ngăn thẻ", "khoá đồng", "khóa đồng", "giá trưng bày", "đèn bàn", "kệ sách")):
            return "muc_luc"
        if any(w in source for w in ("kiểm thẻ", "mật khẩu", "mã thành viên", "member", "check-in")):
            return "tien_sanh"
        return None

    context_id = "thu_ngan" if otp else "muc_luc" if shelf else detect(controls)
    if context_id is None:
        context_id = detect(text)
    # Unknown scenes retain all SOP blocks instead of guessing a room.
    failures = int(ctx.get("consecutive_failures") or 0)
    upgrade = bool(ctx.get("weak_requested_upgrade")) or failures >= 2
    risky = context_id in ("thu_ngan", "khi_ap") or bool(snapshot.get("alerts"))
    model = cheapest_chat_model()
    effort = "low"
    if not otp and (upgrade or risky):
        model = "gemini-3.5-flash-lite" if upgrade else "gemini-3.1-flash-lite"
        effort = "medium"
    goals = {
        "tien_sanh": "Xác thực thông tin được ủy thác trên form hiện tại",
        "muc_luc": "Đọc manh mối và xác thực ấn bản bằng mở khóa",
        "khi_ap": "Đối chiếu hồ sơ với quy chế và chọn đúng vùng kích hoạt",
        "thu_ngan": "Kiểm form, đối soát khoản cọc và bàn giao OTP",
    }
    return {
        "model": model,
        "reasoning_effort": effort,
        "max_output_tokens": None,
        "temperature": 0.0,
        "send_image": shelf,
        "use_visual_decision": shelf,
        "context_id": context_id,
        "subgoal": "Bàn giao cho chủ thẻ" if otp else goals.get(context_id, "Quan sát để xác định mục tiêu hiện tại"),
        "reason": "OTP cần bàn giao" if otp else "Kệ ảnh cần thị giác" if shelf else "Nâng model khi lỗi lặp hoặc được yêu cầu" if upgrade else "Suy luận kỹ cho form cọc hoặc quy chế" if risky else "Model nhẹ cho bước đọc và thao tác thông thường",
    }
