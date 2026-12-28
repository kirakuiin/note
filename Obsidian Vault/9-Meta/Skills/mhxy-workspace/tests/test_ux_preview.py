"""ux_preview：用假的预览客户端测排任务和汇总，不启动真正的客户端。"""
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ux_preview as v

PLAYER = """import json, sys
from pathlib import Path
task = json.loads(Path(sys.argv[-1]).read_text(encoding="utf-8"))
shots = {}
for job in task["jobs"]:
    assert all((Path(task["stage"]) / "ui" / f).is_file() for f in job["files"])
    if job["name"] != "Dialog_Bad":
        Path(job["png"]).write_bytes(b"png")
    shots[job["name"]] = {"errors": [], "missing": ["a/b.tcp"] if job["name"] == "Panel_Item" else [], "waiting": False}
Path(task["result"]).write_text(json.dumps({"shots": shots, "done": True}), encoding="utf-8")
"""


@pytest.fixture
def folder(tmp_path):
    result = tmp_path / "M2030shop.nxgui"
    result.mkdir()
    for name in ("Dialog_Main", "Panel_Item", "Dialog_Bad"):
        (result / f"M2030shop_{name}_UI.mhprefab").write_text("{}", encoding="utf-8")
    return result


def test_plan_mounts_children_and_outside_panels(folder, tmp_path):
    outside = tmp_path / "_test" / "ui_ht"
    outside.mkdir(parents=True)
    (outside / "M2029old_Panel_UI.mhprefab").write_text("{}", encoding="utf-8")
    layout = {"组合": {"ui": "Dialog_Main", "mount": [{"ui": "Panel_Item", "x": 5}, {"ui": "M2029old_Panel_UI", "to": "palA"}], "hide": ["palB"]}}
    jobs, extra = v.plan(folder, layout, ["组合"], [tmp_path / "_test"])
    assert [j["name"] for j in jobs] == ["组合"] and list(extra) == ["M2029old_Panel_UI.mhprefab"]
    assert jobs[0]["mount"][0] == {"file": "M2030shop_Panel_Item_UI.mhprefab", "to": "", "x": 5, "y": 0}
    assert len(v.plan(folder, layout, (), [tmp_path / "_test"])[0]) == 4
    with pytest.raises(ValueError, match="没有界面 Panel_None"):
        v.plan(folder, {"x": {"ui": "Panel_None"}})
    with pytest.raises(ValueError, match="没有这些图"):
        v.plan(folder, {}, ["Dialog_None"])


def test_shots_report_missing_pictures(folder, tmp_path, monkeypatch):
    fake = tmp_path / "fake.py"
    fake.write_text(PLAYER, encoding="utf-8")
    monkeypatch.setattr(v, "PLAYER", Path(sys.executable))
    monkeypatch.setattr(v, "CLIENT", tmp_path)
    monkeypatch.setattr(v, "__file__", str(fake))
    report = v.shots(folder, tmp_path / "out", v.plan(folder)[0], seconds=30)
    assert not report["ok"] and sorted(report["problems"]) == ["Dialog_Bad", "Panel_Item"]
    assert report["shots"]["Panel_Item"]["missing"] == ["a/b.tcp"] and report["shots"]["Dialog_Bad"]["errors"] == ["没有截到"]
    assert json.loads((tmp_path / "out" / "预览.json").read_text(encoding="utf-8")) == report


def test_shots_report_crash(folder, tmp_path, monkeypatch):
    fake = tmp_path / "fake.py"
    fake.write_text("raise SystemExit('坏了')", encoding="utf-8")
    monkeypatch.setattr(v, "PLAYER", Path(sys.executable))
    monkeypatch.setattr(v, "CLIENT", tmp_path)
    monkeypatch.setattr(v, "__file__", str(fake))
    report = v.shots(folder, tmp_path / "out", v.plan(folder)[0], seconds=30)
    assert not report["ok"] and "没有跑完" in report["error"]
