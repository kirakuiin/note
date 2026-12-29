#!/usr/bin/env python3
"""Claude 的 PreToolUse 钩子：拦住直接调编辑器 MCP 打开、保存文件，改走 ux_editor.py call。

直接调时弹了窗没人关，编辑器的 MCP 服务会断。写在 ~/.claude/settings.json，matcher 用 MATCHER。
"""
import json
from pathlib import Path
import re
import sys

MATCHER = "mcp__neox-editor__document_(open|open_mhprefab|set_working_document|save_mhprefab)"


def reason(event):
    """要拦的返回原因和该跑的命令，其他返回 None。"""
    name = str(event.get("tool_name") or "")
    if not re.fullmatch(MATCHER, name):
        return None
    tool = "document." + name.split("__document_")[1]
    script = Path(__file__).resolve().with_name("ux_editor.py").as_posix()
    arguments = json.dumps(event.get("tool_input") or {}, ensure_ascii=False)
    return f"直接调会弹窗卡住编辑器，改用 Bash 跑（弹窗会自动关）：python \"{script}\" call {tool} '{arguments}'"


def main():
    try:
        event = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        why = reason(event)
    except (ValueError, AttributeError):  # 读不懂就放行，不影响别的工具
        return 0
    if why:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": why}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
