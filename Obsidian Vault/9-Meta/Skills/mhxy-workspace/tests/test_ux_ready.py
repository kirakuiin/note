"""ux_ready：提测前的界面检查；同步和重验用假的结果，只测汇总和本地比对。"""
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ux_ready as r  # noqa: E402


@pytest.fixture
def work(tmp_path, monkeypatch):
    root, project, local = tmp_path / "code", tmp_path / "M1x.nxgui", tmp_path / "_test"
    figma = root / r.workspace.DIRECTORY / "figma/KEY"
    for one in (figma, project, local / "ui_ht"):
        one.mkdir(parents=True)
    (project / "A.mhprefab").write_bytes(b'{"a":\r\n1}')
    (local / "ui_ht/A.mhprefab").write_bytes(b'{"a":\n1}')
    (figma / "样式-HT.json").write_text(json.dumps({"dir": str(project)}), encoding="utf-8")

    def items(*results):
        (figma / "验收-HT.json").write_text(json.dumps({"items": [{"id": f"A{n}", **one} for n, one in enumerate(results)]}), encoding="utf-8")
    items({"result": "通过"})
    state = {"sync": {"problems": [], "notes": []}, "retest": {"retest": {}, "why": {}, "notes": []}}
    monkeypatch.setattr(r.ux_sync, "test_url", lambda root: "u")
    monkeypatch.setattr(r.ux_sync, "check", lambda *a: state["sync"])
    monkeypatch.setattr(r.ux_retest, "check", lambda *a: state["retest"])
    return root, project, local, items, state


def test_nothing_registered_is_not_a_problem(tmp_path):
    assert r.gate(tmp_path) == ([], [])


def test_passes_when_everything_is_done(work):
    assert r.gate(work[0]) == ([], [])


def test_each_unfinished_part_blocks(work):
    root, project, local, items, state = work
    (local / "ui_ht/A.mhprefab").write_bytes(b"old")
    state["sync"] = {"problems": ["ui_ht/A.mhprefab：和工程里的不一样"], "notes": ["工程里还有 1 个文件没提交：A.mhprefab"]}
    state["retest"] = {"retest": {"A0": "点标题"}, "why": {"x": ["A0"]}, "notes": []}
    items({"result": "不通过"}, {}, {"result": "服务端负责", "note": "服务端管"}, {"result": "待确认"})
    problems, notes = r.gate(root)
    said = "\n".join(problems)
    for one in ("没同步到 _test", "没提交", "本地 _test", "A0", "不通过：A0", "未验：A1"):
        assert one in said
    assert notes == ["HT 验收没验到：A2", "HT 验收待确认：A3"]


def test_failed_check_blocks(work, monkeypatch):
    def broken(*a):
        raise r.ux.UxError("网络不通")
    monkeypatch.setattr(r.ux_sync, "check", broken)
    assert "网络不通" in r.gate(work[0])[0][0]
