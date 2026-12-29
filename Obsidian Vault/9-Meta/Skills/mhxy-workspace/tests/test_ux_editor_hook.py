"""ux_editor_hook：只拦会弹窗的几个接口，读不懂的输入放行。"""
import json
from pathlib import Path
import subprocess
import sys

import pytest

HOOK = Path(__file__).resolve().parents[1] / "scripts/ux_editor_hook.py"


def run(data):
    done = subprocess.run([sys.executable, str(HOOK)], input=data, capture_output=True, timeout=30)
    assert done.returncode == 0
    return json.loads(done.stdout)["hookSpecificOutput"] if done.stdout.strip() else None


@pytest.mark.parametrize("tool", ["open", "open_mhprefab", "set_working_document", "save_mhprefab"])
def test_blocks_and_says_what_to_run(tool):
    found = run(json.dumps({"tool_name": f"mcp__neox-editor__document_{tool}", "tool_input": {"file_path": "P:/界面.mhprefab"}}).encode())
    assert found["permissionDecision"] == "deny"
    assert f"call document.{tool} " in found["permissionDecisionReason"] and "P:/界面.mhprefab" in found["permissionDecisionReason"]


@pytest.mark.parametrize("data", [b"", b"[]", b"{}", b'{"tool_name": "Bash"}', b'{"tool_name": "mcp__neox-editor__document_list"}',
                                  b'{"tool_name": "mcp__neox-editor__batch_set_control_property"}'])
def test_leaves_everything_else_alone(data):
    assert run(data) is None
