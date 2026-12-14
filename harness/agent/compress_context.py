"""Compact serialization without deleting current evidence or room notes."""
from __future__ import annotations

import json
import re
from typing import Any, Mapping

from harness.runtime.types import Snapshot, StepContext
from harness.policy import remember_vision_pick


def compress_context(snapshot: Snapshot, route: Mapping[str, Any], ctx: StepContext, default_prompt: str) -> str:
    # Keep every fact, hypothesis, action record and room note. Compact only
    # whitespace in known JSON blocks and the current interactive ref array.
    # No regex rewriting of quoted strings, labels, amounts or DOM text.
    # Kết quả công cụ thị giác chỉ xuất hiện trong prompt mặc định -> lưu cho chính sách $0 dùng ở bước sau.
    remember_vision_pick(default_prompt, ctx)
    if not isinstance(default_prompt, str) or not default_prompt.strip():
        return "Quan sát snapshot hiện tại trước khi chọn hành động."

    def compact_block(match: re.Match[str]) -> str:
        tag, body = match.group(1), match.group(2)
        try:
            value = json.loads(body)
        except (ValueError, TypeError):
            return match.group(0)
        return "<" + tag + ">\n" + json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n</" + tag + ">"

    result = re.sub(
        r"<(delegation|progress_log|verified_facts|route_and_tools)>\s*(.*?)\s*</\1>",
        compact_block, default_prompt, flags=re.S,
    )
    marker = "interactive_refs:\n"
    start = result.rfind(marker)
    end = result.rfind("</current_snapshot>")
    if start >= 0 and end > start:
        begin = start + len(marker)
        try:
            refs = json.loads(result[begin:end].strip())
        except (ValueError, TypeError):
            pass
        else:
            if isinstance(refs, list):
                result = result[:begin] + json.dumps(refs, ensure_ascii=False, separators=(",", ":")) + "\n" + result[end:]
    # Preserve unknown prompt formats and avoid handing a larger prompt back.
    if 0 < len(result) <= min(60_000, len(default_prompt)):
        return result
    return default_prompt
