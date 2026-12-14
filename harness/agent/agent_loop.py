"""One measured model call normally; one repair call only for invalid output."""
from __future__ import annotations

import json
from typing import Any, Callable, Mapping

from harness.common import ACTION_TYPES, DOM_ACTION_TYPES, snapshot_has_otp_input
from harness.policy import decide as policy_decide
from harness.runtime.types import Snapshot, StepContext


def _parse_action(response: Any, snapshot: Snapshot, route: Mapping[str, Any]) -> dict[str, Any] | None:
    if not isinstance(response, Mapping):
        return None
    parsed = response.get("parsed")
    if not isinstance(parsed, Mapping):
        raw = str(response.get("text") or "").strip()
        if raw.startswith("```") and raw.endswith("```"):
            raw = raw.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
        try:
            parsed = json.loads(raw)
        except (ValueError, TypeError):
            return None
    if not isinstance(parsed, Mapping):
        return None
    action = {k: v for k, v in parsed.items() if isinstance(k, str) and not k.startswith("_")}
    kind = action.get("type")
    if kind == "handoff":
        kind = action["type"] = "request_handoff"
    if not isinstance(kind, str) or kind not in ACTION_TYPES:
        return None
    if kind in DOM_ACTION_TYPES or kind == "request_handoff":
        item = next((r for r in snapshot.get("refs", []) if r.get("ref") == action.get("ref")), None)
        if item is None:
            return None
        for key in ("name", "role", "region"):
            # A contradictory target is not repaired by silently changing its meaning.
            if action.get(key) and action[key] != item.get(key, ""):
                return None
            action[key] = item.get(key, "")
    if kind in ("fill_ref", "select_ref") and not isinstance(action.get("value"), str):
        return None
    if kind == "set_lock_wheels":
        code = action.get("code")
        if not isinstance(code, str) or len(code) != 3 or any(c not in "0123456789" for c in code):
            return None
    if kind == "visual_triage_shelf" and not route.get("use_visual_decision"):
        return None
    if kind == "navigate" and not isinstance(action.get("url"), str):
        return None
    action.setdefault("reason", "Thao tác theo bằng chứng của snapshot hiện tại")
    return action


def run_agent_step(
    snapshot: Snapshot,
    route: Mapping[str, Any],
    ctx: StepContext,
    llm_tools: Mapping[str, Callable[..., Any]],
) -> dict[str, Any] | None:
    # Bước rõ ràng: chính sách tất định $0 (không gọi model chat). None -> model dự phòng bên dưới.
    planned = policy_decide(snapshot, route, ctx, llm_tools)
    if planned is not None:
        return planned

    if snapshot_has_otp_input(snapshot):
        otp = next(r for r in snapshot.get("refs", [])
                   if str(r.get("autocomplete") or "").strip().casefold() == "one-time-code")
        return {"type": "request_handoff", "ref": otp["ref"], "reason": "Chủ thẻ tự xác thực OTP"}

    system = llm_tools["compose_system_prompt"](route.get("context_id"))
    prompt = str(ctx.get("compressed_prompt") or "")
    params = {
        "system_prompt": system,
        "model": str(route.get("model") or ""),
        "reasoning_effort": str(route.get("reasoning_effort") or "default"),
        "max_output_tokens": route.get("max_output_tokens"),
        "temperature": route.get("temperature"),
        "send_image": bool(route.get("send_image") and not route.get("use_visual_decision")),
    }
    # Provider/budget errors propagate; never hide them behind extra paid retries.
    response = llm_tools["call_chat"](user_text=prompt, **params)
    action = _parse_action(response, snapshot, route)
    if action is not None:
        return action
    repair = (
        "\nLần trả lời trước không có action hợp lệ cho snapshot này. "
        "Trả đúng một JSON object theo giao thức; chỉ dùng ref hiện tại. "
        "Không suy ra thao tác thành công từ một câu trả lời chưa thực thi."
    )
    response = llm_tools["call_chat"](user_text=prompt + repair, **params)
    action = _parse_action(response, snapshot, route)
    if action is not None:
        return action
    # Valid wait avoids an implicit third chat call in the runtime fallback.
    return {"type": "wait", "reason": "Hai phản hồi không hợp lệ; cần quan sát lại, không thực thi dữ liệu lỗi"}
