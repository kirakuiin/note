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


def tabbed(tmp_path, name, second=None):
    folder = tmp_path / name / "2030shop.nxgui"
    folder.mkdir(parents=True)
    page = {"Type": "Panel", "X": 10, "Y": 40, "Width": 200, "Height": 100}
    main = {"ObjList": ["PanelA", "PanelB", "PanelTiny"], "PanelAMap": {**page, "Name": "A"}, "PanelBMap": {**page, "Name": "B", **(second or {})},
            "PanelTinyMap": {**page, "Name": "Tiny", "Width": 20}}
    (folder / "2030shop_Dialog_Main_UI.mhprefab").write_text(json.dumps({"mhxy_data": {"MainMap": main}}), encoding="utf-8")
    return folder


def test_each_tab_gets_its_own_picture(tmp_path):
    folder = tabbed(tmp_path, "new")
    jobs = v.each_page(folder, v.plan(folder)[0])
    assert [(j["name"], j["show"], j["hide"]) for j in jobs] == [("Dialog_Main@palA", ["palA"], ["palB"]), ("Dialog_Main@palB", ["palB"], ["palA"])]
    side = tabbed(tmp_path, "side", {"X": 300})  # 并排的面板不是页签
    assert [j["name"] for j in v.each_page(side, v.plan(side)[0])] == ["Dialog_Main"]


def test_contrast_marks_what_disappeared(tmp_path):
    image, draw = pytest.importorskip("PIL.Image"), pytest.importorskip("PIL.ImageDraw")
    for name, boxes in (("old", [(60, 60, 90, 80), (200, 100, 230, 120)]), ("new", [(60, 60, 90, 80)])):
        (tmp_path / name).mkdir()
        one = image.new("RGB", (400, 200), (20, 20, 20))
        for box in boxes:
            draw.Draw(one).rectangle(box, fill=(200, 200, 200))
        one.save(tmp_path / name / "x.png")
        image.new("RGB", (9, 9)).save(tmp_path / name / "same.png")
    found = v.contrast(tmp_path / "old", tmp_path / "new", ["x", "same", "none"], tmp_path / "out")
    assert found == {"x": [{"at": [200 - v.LEFT, 100 - v.TOP, 31, 21], "pixels": 31 * 21}]}
    assert (tmp_path / "out/x.png").is_file() and not (tmp_path / "out/same.png").exists()


def test_each_state_gets_a_picture(tmp_path):
    states = {"base": {}, "Open": {}, "Done": {}}
    row = {"Type": "Panel", "Name": "Row", "Status3": states}
    main = {"Type": "Dialog", "Status3": {"base": {}, "Lose": {}}, "ObjList": ["PanelBox", "ScrollPanelList"],
            "PanelBoxMap": {"Type": "Panel", "Name": "Box", "ObjList": ["PanelRow"], "PanelRowMap": row},
            "ScrollPanelListMap": {"Type": "ScrollPanel", "Name": "List", "ObjList": ["PanelItem"], "PanelItemMap": {**row, "Name": "Item"}}}
    (tmp_path / "a.mhprefab").write_text(json.dumps({"mhxy_data": {"MainMap": main}}), encoding="utf-8")
    jobs = v.each_state(tmp_path, [{"name": "A", "file": "a.mhprefab", "items": 2}, {"name": "B", "file": "none", "items": 2}])
    assert [j["name"] for j in jobs] == ["A#列表", "A#=Lose", "A#PanelRow=Open", "A#PanelRow=Done"]
    assert jobs[0]["listed"][0]["path"] == "" and jobs[0]["items"] == 2
    assert jobs[2]["status"] == [{"path": "palBox.palRow", "names": ["Open"]}]
