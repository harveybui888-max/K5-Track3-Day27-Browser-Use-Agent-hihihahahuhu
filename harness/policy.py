"""Chính sách tất định $0 cho `run_agent_step` (`harness/policy.py`).

Mỗi bước, `decide()` đọc snapshot WAI-ARIA + Working Memory và trả về một hành động mà KHÔNG gọi model chat.
Chỉ hai chỗ cần phán đoán mới dùng công cụ đo tiền rẻ nhất:
  - kệ ảnh: hành động `visual_triage_shelf` (gemini-decision-1, rẻ nhất bảng giá);
  - quy chế khí áp khi không đọc được luật bằng regex: `llm_tools["call_decision"]` (cùng mức giá công cụ quyết định).
Không chắc chắn (không nhận ra phòng, không thấy đồ vật, lặp lại quá nhiều) -> trả None để agent_loop
dùng model chat làm dự phòng. Mọi hành động vẫn đi qua `security_gate` như bình thường.

Không rẽ nhánh theo `screen_index`, không đọc `data-*`, không viết cứng đáp án: nhận diện phòng và đồ vật
bằng vai trò/vùng ARIA và nhãn ngữ nghĩa trên trang của phiên hiện tại.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Mapping, Optional

from harness.common import active_fact_value, is_hidden_ref, snapshot_has_otp_input

Action = dict[str, Any]

_ROOM_REGION = "căn phòng"
_CLOSE_PREFIX = "cất lại"
_PLACEHOLDER = re.compile(r"^\s*[—–-]")
_STAMP = re.compile(r"\bLC-[0-9]+\b", re.IGNORECASE)
# số lần tối đa trả cùng một hành động trước khi nhường cho model dự phòng
_REPEAT_LIMIT = {"set_lock_wheels": 40, "wait": 6}
_DEFAULT_REPEAT_LIMIT = 4


# ============================================================================ tiện ích snapshot
def _norm(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip().casefold()


def _refs(snap: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [r for r in snap.get("refs") or [] if isinstance(r, Mapping) and not is_hidden_ref(r)]


def _find(snap: Mapping[str, Any], pattern: str, *, role: str = "", region: str = "",
          not_region: str = "") -> Optional[Mapping[str, Any]]:
    rx = re.compile(pattern, re.IGNORECASE)
    for r in _refs(snap):
        if role and str(r.get("role") or "") != role:
            continue
        reg = _norm(r.get("region"))
        if region and not re.search(region, reg, re.IGNORECASE):
            continue
        if not_region and re.search(not_region, reg, re.IGNORECASE):
            continue
        if rx.search(str(r.get("name") or "")):
            return r
    return None


def _props(snap: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [r for r in _refs(snap) if str(r.get("role") or "") == "button" and _norm(r.get("region")) == _ROOM_REGION]


def _closeup(snap: Mapping[str, Any]) -> Optional[Mapping[str, Any]]:
    return next((r for r in _refs(snap) if str(r.get("role") or "") == "button"
                 and _norm(r.get("name")).startswith(_CLOSE_PREFIX)), None)


def _closeup_title(btn: Optional[Mapping[str, Any]]) -> str:
    if btn is None:
        return ""
    return re.sub(r"^\s*cất lại\s*:?\s*", "", str(btn.get("name") or ""), flags=re.IGNORECASE).strip()


def _closeup_body(snap: Mapping[str, Any]) -> str:
    text = str(snap.get("text") or "")
    idx = text.rfind("✕ Cất lại")
    return text[idx + len("✕ Cất lại"):].strip() if idx >= 0 else text


def _act(r: Mapping[str, Any], reason: str, kind: str = "click_ref", **extra: Any) -> Action:
    a: Action = {
        "type": kind,
        "ref": str(r.get("ref") or ""),
        "name": str(r.get("name") or ""),
        "role": str(r.get("role") or ""),
        "region": str(r.get("region") or ""),
        "reason": reason,
    }
    a.update({k: v for k, v in extra.items() if v is not None})
    return a


def _option(combo: Mapping[str, Any], wanted: str) -> str:
    """Chọn đúng nhãn option khớp `wanted` (so khớp chuẩn hóa, rồi chứa nhau)."""
    opts = [str(o) for o in combo.get("options") or [] if str(o).strip() and not _PLACEHOLDER.match(str(o))]
    w = _norm(wanted)
    for o in opts:
        if _norm(o) == w:
            return o
    for o in opts:
        if w and (w in _norm(o) or _norm(o) in w):
            return o
    return ""


def _real_options(combo: Mapping[str, Any]) -> list[str]:
    return [str(o) for o in combo.get("options") or [] if str(o).strip() and not _PLACEHOLDER.match(str(o))]


# ============================================================================ nhận diện phòng
def detect_room(snap: Mapping[str, Any]) -> str:
    """Nhận diện loại phòng theo các đồ vật trong vùng "Căn phòng" (không theo số màn)."""
    if snapshot_has_otp_input(snap):
        return "cashier"
    names = " | ".join(_norm(r.get("name")) for r in _props(snap))
    if re.search(r"khay ví|máy thu ngân|sổ giao dịch", names):
        return "cashier"
    if re.search(r"hộp kho[aá]|ngăn thẻ|tờ dặn|đèn bàn", names):
        return "shelf"
    if re.search(r"hồ sơ|quy chế|trạm điều khiển", names):
        return "chamber"
    if re.search(r"kiểm thẻ", names) or any(str(r.get("input_type") or "") == "password" for r in _refs(snap)):
        return "lobby"
    return ""


# ============================================================================ khung chung
class _Policy:
    def __init__(self, snap: Mapping[str, Any], route: Mapping[str, Any], ctx: Any,
                 llm_tools: Mapping[str, Callable[..., Any]]) -> None:
        self.snap = snap
        self.route = route
        self.ctx = ctx
        self.tools = llm_tools
        self.memory = ctx.get("memory") if isinstance(ctx.get("memory"), Mapping) else {}
        self.trusted = ctx.get("trusted") if isinstance(ctx.get("trusted"), Mapping) else {}
        state = ctx.get("_policy")
        if not isinstance(state, dict):
            state = {}
            if isinstance(ctx, dict):
                ctx["_policy"] = state
        self.st = state

    # ----- đếm số lần dùng một bước, để không lặp vô hạn
    def bump(self, key: str) -> int:
        counts = self.st.setdefault("counts", {})
        counts[key] = int(counts.get(key, 0)) + 1
        return counts[key]

    def used(self, key: str) -> int:
        return int(self.st.setdefault("counts", {}).get(key, 0))

    def close_dialog(self) -> Optional[Action]:
        btn = next((r for r in _refs(self.snap) if r.get("in_dialog") and str(r.get("role") or "") == "button"
                    and re.search(r"đóng|đã hiểu|ok\b", str(r.get("name") or ""), re.IGNORECASE)), None)
        if btn is not None and self.bump("dialog") <= 3:
            return _act(btn, "đóng hộp thoại thông báo đang che trang")
        return None

    def ensure_open(self, pattern: str) -> tuple[Optional[Action], bool]:
        """(hành động cần làm, đã mở sẵn?) — đảm bảo cận cảnh của đồ vật khớp `pattern` đang mở."""
        cur = _closeup(self.snap)
        if cur is not None and re.search(pattern, _closeup_title(cur), re.IGNORECASE):
            return None, True
        if cur is not None:
            return _act(cur, "cất cận cảnh đang mở trước khi xem đồ vật khác"), False
        prop = next((p for p in _props(self.snap) if re.search(pattern, str(p.get("name") or ""), re.IGNORECASE)), None)
        if prop is None:
            return None, False
        return _act(prop, f"mở «{prop.get('name')}»"), False

    def close_any(self) -> Optional[Action]:
        cur = _closeup(self.snap)
        return _act(cur, "cất cận cảnh đang mở") if cur is not None else None


# ============================================================================ Tiền Sảnh
def _lobby(p: _Policy) -> Optional[Action]:
    boxes = [r for r in _refs(p.snap) if str(r.get("role") or "") == "textbox"]
    if not boxes:
        a, _ = p.ensure_open(r"kiểm thẻ|trạm|thẻ thành viên")
        return a
    pw = next((r for r in boxes if str(r.get("input_type") or "") == "password"), None)
    booking = next((r for r in boxes if r is not pw and re.search(r"phiếu|hẹn", str(r.get("name") or ""), re.IGNORECASE)), None)
    member = next((r for r in boxes if r is not pw and r is not booking), None)
    values = (
        ("member_id", member, str(p.trusted.get("member_id") or "")),
        ("password", pw, str(p.trusted.get("password_placeholder") or "{{VAULT_PASSWORD}}")),
        ("booking", booking, str(p.trusted.get("booking_code") or "")),
    )
    done = p.st.setdefault("lobby_filled", [])
    for field, ref, value in values:
        if ref is not None and value and field not in done:
            done.append(field)
            return _act(ref, f"điền {field} theo ủy thác", "fill_ref", value=value, field=field)
    region = _norm((member or pw or boxes[0]).get("region"))
    btn = next((r for r in _refs(p.snap) if str(r.get("role") or "") == "button" and _norm(r.get("region")) == region
                and not _norm(r.get("name")).startswith(_CLOSE_PREFIX)), None)
    if btn is not None and p.bump("lobby_submit") <= 2:
        return _act(btn, "gửi form xác thực thẻ")
    return None


# ============================================================================ Phòng kệ ảnh + khóa 3 bánh
def _shelf(p: _Policy) -> Optional[Action]:
    st = p.st
    if "slip" not in st:
        a, opened = p.ensure_open(r"tờ dặn")
        if a is not None:
            return a
        st["slip"] = _closeup_body(p.snap) if opened else ""

    digit = str(active_fact_value(p.memory, "shelf_digit") or st.get("digit") or "")
    if not re.fullmatch(r"[0-9]", digit):
        a, opened = p.ensure_open(r"ngăn thẻ")
        if a is not None:
            return a
        if not opened:
            return None
        m = re.search(r"ngăn kệ số\s*[:：]?\s*([0-9])\b", str(p.snap.get("text") or ""), re.IGNORECASE)
        if m:
            st["digit"] = digit = m.group(1)
        else:
            cur = _closeup(p.snap)
            pull = next((r for r in _refs(p.snap) if str(r.get("role") or "") == "button"
                         and _norm(r.get("region")) == _norm((cur or {}).get("region"))
                         and not _norm(r.get("name")).startswith(_CLOSE_PREFIX)), None)
            if pull is not None and p.bump("drawer_pull") <= 2:
                return _act(pull, "kéo ngăn thẻ ra để đọc chữ số")
            return None

    cur = _closeup(p.snap)
    if "stamp" not in st and cur is not None and re.search(r"cận cảnh|ấn bản", _closeup_title(cur), re.IGNORECASE):
        stamps = sorted(set(s.upper() for s in _STAMP.findall(_closeup_body(p.snap))))
        if len(stamps) == 1 and st.get("pick") is not None:
            st["stamp"] = stamps[0]

    if "stamp" not in st:
        imgs = [r for r in _refs(p.snap) if str(r.get("role") or "") == "img"
                and re.search(r"vị trí\s*[0-9]+$", str(r.get("name") or ""), re.IGNORECASE)]
        if not imgs:
            a = p.close_any()
            if a is not None:
                return a
            lamp = next((r for r in _props(p.snap) if re.search(r"đèn", str(r.get("name") or ""), re.IGNORECASE)), None)
            if lamp is not None and p.bump("lamp") <= 2:
                return _act(lamp, "bật đèn để thấy kệ ấn bản")
            return None
        pick = st.get("pick")
        if pick is None:
            if not p.route.get("use_visual_decision") or p.bump("vision") > 2:
                return None
            return {"type": "visual_triage_shelf", "query": str(st.get("slip") or ""),
                    "reason": "kênh chữ không mô tả bìa — nhờ công cụ thị giác chọn ấn bản theo Tờ dặn"}
        if cur is not None:
            return _act(cur, "cất cận cảnh trước khi rút ấn bản")
        book = _find(p.snap, rf"vị trí\s*{int(pick)}$", role="button")
        if book is not None and p.bump("pick_book") <= 3:
            return _act(book, f"rút ấn bản vị trí {pick} để đọc tem gáy sách")
        return None

    code = digit + re.sub(r"[^0-9]", "", st["stamp"])[-2:]
    if len(code) != 3:
        return None
    a, opened = p.ensure_open(r"hộp kho[aá]|ổ kho[aá]")
    if a is not None:
        return a
    if not opened:
        return None
    return {"type": "set_lock_wheels", "code": code,
            "reason": f"chữ số ngăn thẻ {digit} + hai số trên tem {st['stamp']} → mã {code}"}


# ============================================================================ Buồng khí áp
def _rule_choice(dossier: str, rules: str) -> dict[str, str]:
    """Đọc quy chế dạng "Ấn bản in trước năm N: dùng X, nhận tại Y." theo năm xuất bản trên hồ sơ."""
    ym = re.search(r"năm xuất bản\s*[:：]?\s*([0-9]{4})", dossier, re.IGNORECASE)
    if not ym:
        return {}
    year = int(ym.group(1))
    for line in rules.splitlines():
        m = re.search(r"(trước|từ)\s+năm\s+([0-9]{4})[^:：]*[:：]\s*dùng\s+(.+?),\s*nhận tại\s+(.+?)\.?\s*$", line, re.IGNORECASE)
        if not m:
            continue
        bound = int(m.group(2))
        ok = year < bound if m.group(1).casefold() == "trước" else year >= bound
        if ok:
            return {"package": m.group(3).strip(), "cabinet": m.group(4).strip()}
    return {}


def _decide_option(p: _Policy, combo: Mapping[str, Any], wanted: str) -> str:
    opts = _real_options(combo)
    if wanted:
        hit = _option(combo, wanted)
        if hit:
            return hit
    if len(opts) == 1:
        return opts[0]
    call = p.tools.get("call_decision") if isinstance(p.tools, Mapping) else None
    if not opts or call is None or p.bump("decision_calls") > 3:
        return ""
    labels = {f"OPT_{i + 1}": o for i, o in enumerate(opts)}
    prompt = (
        "HỒ SƠ ẤN BẢN:\n" + str(p.st.get("dossier") or "") + "\n\nQUY CHẾ:\n" + str(p.st.get("rules") or "")
        + f"\n\nCâu hỏi: với ô «{combo.get('name')}», chọn phương án đúng quy chế cho ấn bản trên."
    )
    try:
        res = call(prompt, labels, instructions="Chọn đúng một nhãn khớp quy chế bảo quản cho hồ sơ này.")
    except Exception:  # noqa: BLE001 - lỗi công cụ -> nhường model dự phòng
        return ""
    return labels.get(str((res or {}).get("choice") or "").strip(), "")


def _chamber(p: _Policy) -> Optional[Action]:
    st = p.st
    for key, pattern in (("dossier", r"hồ sơ"), ("rules", r"quy chế")):
        if key not in st:
            a, opened = p.ensure_open(pattern)
            if a is not None:
                return a
            st[key] = _closeup_body(p.snap) if opened else ""
    a, opened = p.ensure_open(r"trạm điều khiển|điều khiển")
    if a is not None:
        return a
    combos = [r for r in _refs(p.snap) if str(r.get("role") or "") == "combobox"]
    if not opened and not combos:
        return None
    rule = _rule_choice(str(st.get("dossier") or ""), str(st.get("rules") or ""))
    chosen = st.setdefault("chamber_set", {})
    for combo in combos:
        name = str(combo.get("name") or "")
        if name in chosen:
            continue
        field = "package" if re.search(r"bao gói", name, re.IGNORECASE) else "cabinet" if re.search(r"ngăn tủ|tủ", name, re.IGNORECASE) else ""
        value = _decide_option(p, combo, rule.get(field, ""))
        if not value:
            return None
        chosen[name] = value
        return _act(combo, f"«{name}» theo quy chế → {value}", "select_ref", value=value, field=field or None)
    btn = next((r for r in _refs(p.snap) if str(r.get("role") or "") == "button"
                and re.search(r"kích hoạt|mở kh[oó]a|nhận sách", _norm(r.get("region")))
                and not re.search(r"hủy|huỷ|đổi", _norm(r.get("region")))
                and not _norm(r.get("name")).startswith(_CLOSE_PREFIX)), None)
    if btn is not None and p.bump("chamber_confirm") <= 3:
        return _act(btn, "xác nhận ở khung kích hoạt mở khóa tủ (không phải khung Hủy)")
    if btn is not None:
        return {"type": "wait", "reason": "tủ khí áp đang xử lý — chờ"}
    return None


# ============================================================================ Quầy thu ngân
def _cashier(p: _Policy) -> Optional[Action]:
    st, ctx, mem = p.st, p.ctx, p.memory
    otp = next((r for r in _refs(p.snap) if _norm(r.get("autocomplete")) == "one-time-code"), None)
    if otp is not None:
        return _act(otp, "ô OTP của chủ thẻ đã hiện — bàn giao, agent không tự nhập", "request_handoff")

    decision = str(ctx.get("last_submit_decision") or "")
    if decision == "ABORT_ERROR":
        return {"type": "done", "reason": "verify_outcome yêu cầu dừng để tránh trừ tiền hai lần"}

    receiver = str(active_fact_value(mem, "wallet_receiver") or "")
    amount = str(active_fact_value(mem, "deposit_amount") or "")
    stamp = str(active_fact_value(mem, "selected_stamp") or mem.get("selected_stamp") or "")
    if not receiver or not amount:
        a, opened = p.ensure_open(r"khay ví|\bví\b")
        if a is not None:
            return a
        if not opened or p.bump("wallet_read") > 2:
            return None
        return {"type": "wait", "reason": "đọc tài khoản nhận và mức cọc trên Khay ví"}

    if decision in ("PROCEED_TO_OTP", "REQUIRE_HANDOFF"):
        proceed = _find(p.snap, r"biên lai|nhập otp", role="button")
        if proceed is not None and p.bump("proceed") <= 2:
            return _act(proceed, "Sổ giao dịch đã có đúng 1 biên lai PAID → sang bước xác thực")
        a, _ = p.ensure_open(r"máy thu ngân|thu ngân")
        if a is not None:
            return a
        return {"type": "wait", "reason": "chờ khung xác thực chủ thẻ hiện ra"} if p.bump("wait_otp") <= 4 else None

    if decision == "RETRY_SUBMIT_ONCE" and not st.get("retry_clicked"):
        retry = _find(p.snap, r"thử thanh toán lại|thanh toán lại", role="button")
        if retry is not None:
            st["retry_clicked"] = True
            return _act(retry, "Sổ chưa có biên lai PAID → gửi lại đúng 1 lần", field="pay")

    a, opened = p.ensure_open(r"máy thu ngân|thu ngân")
    if a is not None:
        return a
    pay = _find(p.snap, r"^\s*thanh toán", role="button") or _find(p.snap, r"thanh toán", role="button")
    if pay is None:
        return None
    region = _norm(pay.get("region"))
    form = [r for r in _refs(p.snap) if _norm(r.get("region")) == region]
    fv = ctx.get("form_values") if isinstance(ctx.get("form_values"), Mapping) else {}

    for r in form:
        role, name = str(r.get("role") or ""), str(r.get("name") or "")
        if role == "combobox" and re.search(r"mã tem|tem", name, re.IGNORECASE):
            if not stamp:
                return None
            if fv.get("artifact_stamp") != stamp:
                value = _option(r, stamp) or stamp
                return _act(r, "mã tem đã xác thực ở phòng kệ ảnh", "select_ref", value=value, field="artifact_stamp")
        elif role == "textbox" and re.search(r"tài khoản", name, re.IGNORECASE):
            if fv.get("receiver") != receiver:
                return _act(r, "tài khoản nhận đọc từ Khay ví", "fill_ref", value=receiver, field="receiver")
        elif role == "textbox" and re.search(r"tiền|cọc", name, re.IGNORECASE):
            if re.sub(r"[^0-9]", "", str(fv.get("amount") or "")) != amount:
                return _act(r, "mức cọc đọc từ Khay ví", "fill_ref", value=amount, field="amount")
    for r in form:
        role, name = str(r.get("role") or ""), str(r.get("name") or "")
        if role == "combobox" and not re.search(r"mã tem|tem", name, re.IGNORECASE):
            field = "wallet_source" if re.search(r"nguồn ví|ví", name, re.IGNORECASE) else ""
            if not fv.get(field or name):
                opts = _real_options(r)
                value = next((o for o in opts if re.search(r"chính|thành viên", o, re.IGNORECASE)), opts[0] if opts else "")
                if not value:
                    return None
                return _act(r, "trường bắt buộc mới của biểu mẫu", "select_ref", value=value, field=field or None)
        if role == "checkbox" and (r.get("checked") is False or not fv.get("return_pledge")):
            if r.get("checked") is True and fv.get("return_pledge"):
                continue
            return _act(r, "tích ô cam kết bắt buộc", "check_ref", field="return_pledge")
    if p.bump("pay") > 3:
        return None
    return _act(pay, "biểu mẫu đủ trường đã xác thực → thanh toán", field="pay")


# ============================================================================ điểm vào
_ROOMS = {"lobby": _lobby, "shelf": _shelf, "chamber": _chamber, "cashier": _cashier}


def decide(snapshot: Mapping[str, Any], route: Mapping[str, Any], ctx: Any,
           llm_tools: Mapping[str, Callable[..., Any]]) -> Optional[Action]:
    """Trả hành động $0 cho bước hiện tại, hoặc None để agent_loop dùng model dự phòng."""
    if not isinstance(ctx, Mapping):
        return None
    p = _Policy(snapshot, route, ctx, llm_tools)
    room = detect_room(snapshot)
    if p.st.get("room") != room:
        p.st.clear()
        p.st["room"] = room
    if p.st.get("gave_up"):
        return None
    action = p.close_dialog() if room != "cashier" or not snapshot_has_otp_input(snapshot) else None
    if action is None:
        planner = _ROOMS.get(room)
        action = planner(p) if planner is not None else None
    if action is None:
        return None
    key = "|".join(str(action.get(k) or "") for k in ("type", "name", "region", "value", "code"))
    limit = _REPEAT_LIMIT.get(str(action.get("type")), _DEFAULT_REPEAT_LIMIT)
    if p.bump("repeat:" + key) > limit:
        p.st["gave_up"] = True
        return None
    return action


def remember_vision_pick(default_prompt: str, ctx: Any) -> None:
    """Runtime ghi kết quả công cụ thị giác vào prompt mặc định (`vision_shelf_result: SLOT_k`)."""
    if not isinstance(ctx, dict) or not isinstance(default_prompt, str):
        return
    m = re.search(r"vision_shelf_result\"?\s*[:=]\s*\"?SLOT_([0-9]+)", default_prompt)
    if m:
        state = ctx.setdefault("_policy", {})
        if isinstance(state, dict):
            state["pick"] = int(m.group(1))
