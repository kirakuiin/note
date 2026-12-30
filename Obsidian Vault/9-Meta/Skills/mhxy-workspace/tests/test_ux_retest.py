"""ux_retest：界面改了功能设置后，对应画板已通过的条目要重验；只挪位置不用。"""
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ux_retest as r  # noqa: E402
from test_ux_sync import ui  # noqa: E402


@pytest.fixture
def work(tmp_path):
    """两个画板各一个界面，商店引用了子面板；代码绑了商店标题。"""
    project, folder, root = tmp_path / "M1x.nxgui", tmp_path / "figma", tmp_path / "code"
    for one in (project, folder, root / "westworld/ui_msg"):
        one.mkdir(parents=True)
    (root / "westworld/ui_msg/shop.py").write_text('UiFileName = "1x_Dialog_Shop_UI.mhprefab"\nBindTips(self.imgTitle)\n', encoding="utf-8")
    items = [{"id": "A1", "board": "1:1", "title": "点标题", "result": "通过"}, {"id": "A2", "board": "1:1", "title": "没过的", "result": "不通过"},
             {"id": "B1", "board": "1:2", "title": "背包", "result": "通过（模拟数据）"}]

    def write(name, *controls):
        (project / f"M1x_{name}_UI.mhprefab").write_text(json.dumps(ui(*controls)), encoding="utf-8")

    def save():
        (folder / "验收-HT.json").write_text(json.dumps({"items": items}), encoding="utf-8")
    save()
    (folder / "样式-HT.json").write_text(json.dumps({"dir": str(project), "pairs": [{"board": "1:1", "ui": "Dialog_Shop"}, {"board": "1:2", "ui": "Dialog_Bag"}]}), encoding="utf-8")
    write("Dialog_Shop", ("Image", "Title", {"Msg": 1}))
    write("Dialog_Bag", ("Image", "Title", {"Msg": 1}))
    return write, items, save, lambda **more: r.check(folder, "HT", root, **more)


def test_lists_only_items_of_changed_ui_until_done(work):
    write, _, _, check = work
    assert check(save=False)["first"]
    first = check()  # 只查不记，这次仍是第一次
    assert first["first"] and not check()["first"] and not first["retest"] and "第一次记录" in first["notes"][0]
    write("Dialog_Shop", ("Image", "Title", {"Msg": 1, "X": 50}))
    assert not check()["retest"]  # 只挪位置
    write("Dialog_Shop", ("Image", "Title", {}))
    for _ in range(2):  # 没重验之前一直提醒
        got = check()
        assert got["retest"] == {"A1": "点标题"} and "imgTitle 的点击" in next(iter(got["why"]))
    assert "A1" in r.told(got)[0]
    assert not check(done=["A1"])["retest"] and not check()["retest"]
    write("Dialog_Shop", ("Image", "Title", {"Msg": 1}))
    assert check()["retest"]  # 重验以后又改，还要再验


def test_unused_control_is_only_noted(work):
    write, _, _, check = work
    check()
    write("Dialog_Bag", ("Image", "Title", {}))
    got = check()
    assert not got["retest"] and "没要求重验" in got["notes"][0]


def test_failed_item_is_recorded_again_after_it_passes(work):
    write, items, save, check = work
    check()
    write("Dialog_Shop", ("Image", "Title", {}))
    items[0]["result"] = "不通过"
    save()
    assert not check()["retest"]
    items[0]["result"] = "已修复"
    save()
    assert not check()["retest"]
    with pytest.raises(r.ux.UxError, match="已通过"):
        check(done=["A2"])


def test_baseline_from_revision(work, monkeypatch):
    write, _, _, check = work
    write("Dialog_Shop", ("Image", "Title", {}))
    old = {"Dialog_Shop": r.snapshot(ui(("Image", "Title", {"Msg": 1}))), "Dialog_Bag": r.snapshot(ui(("Image", "Title", {"Msg": 1})))}
    monkeypatch.setattr(r, "at_revision", lambda *a: old)
    assert list(check(since=7)["retest"]) == ["A1"] and list(check()["retest"]) == ["A1"]


def test_board_covers_mounted_and_referenced_panels():
    got = r.related([{"board": "1:1", "ui": "弹窗"}, {"board": "1:2", "prefab": "1x_Panel_A_UI.mhprefab"}],
                    {"弹窗": {"ui": "Dialog_Pop", "mount": [{"ui": "Panel_A"}]}}, {"Panel_A": ["Panel_B"], "Panel_B": ["Panel_A"]})
    assert got == {"1:1": {"Dialog_Pop", "Panel_A", "Panel_B"}, "1:2": {"Panel_A", "Panel_B"}}


def test_snapshot_survives_json():
    data = ui(("Panel", "A", {}, ("Button", "Go", {"Hided": 1})), base={"Image|X": {"Hided": 1}})
    kept = json.loads(json.dumps(r.snapshot(data)))
    assert r.restore(kept) == r.ux_sync.working(data)


def test_ui_registered_after_passing_is_tracked(work, tmp_path):
    write, _, _, check = work
    check()
    write("Panel_Tip", ("Image", "Icon", {"Msg": 1}))
    (tmp_path / "code/gameplay/tips").mkdir(parents=True)  # 不在 ui_msg 里的代码也要认
    (tmp_path / "code/gameplay/tips/tip.py").write_text('F = "1x_Panel_Tip_UI.mhprefab"\nself.imgIcon\n', encoding="utf-8")
    style = tmp_path / "figma/样式-HT.json"
    config = json.loads(style.read_text(encoding="utf-8"))
    config["pairs"].append({"board": "1:1", "ui": "Panel_Tip"})
    style.write_text(json.dumps(config), encoding="utf-8")
    assert any("以后才登记" in n for n in check()["notes"]) and not any("以后才登记" in n for n in check()["notes"])
    write("Panel_Tip", ("Image", "Icon", {}))
    assert check()["retest"] == {"A1": "点标题"}


def test_child_panel_uses_code_of_its_parent():
    parent, child = ui(("Panel", "Slot", {"UIName": "ui_ht/M1x_Panel_Child_UI.mhprefab"})), ui(("Image", "A", {}))
    names = ("M1x_Dialog_Shop_UI.mhprefab", "M1x_Panel_Child_UI.mhprefab", "M1x_Panel_Hung_UI.mhprefab")
    datas = dict(zip(names, (parent, child, child)))
    codes = r.ux_prefab.users(datas, {"1x_Dialog_Shop_UI.mhprefab": ["code"]})
    assert codes == {names[0]: ["code"], names[1]: ["code"], names[2]: []}
    assert r.ux_prefab.users(datas, {names[0]: ["code"]}, [(names[0], names[2])])[names[2]] == ["code"]


def test_loaders_rereads_only_changed_files(tmp_path, monkeypatch):
    p, code = r.ux_prefab, tmp_path / "westworld/a/shop.py"
    code.parent.mkdir(parents=True)
    (tmp_path / p.workspace.DIRECTORY).mkdir()
    code.write_text("x = '1x_A.mhprefab'", encoding="utf-8")
    (code.parent / "big.py").write_text("pass", encoding="utf-8")
    assert p.loaders(tmp_path, ["M1x_A.mhprefab"]) == {"1x_A.mhprefab": ["x = '1x_A.mhprefab'"]}
    read, real = [], Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda self: read.append(self.name) or real(self))
    assert p.loaders(tmp_path, ["1x_B.mhprefab"]) == {} and read == []
    code.write_text("x = '1x_B.mhprefab'  # 改了", encoding="utf-8")
    assert list(p.loaders(tmp_path, ["1x_B.mhprefab"])) == ["1x_B.mhprefab"] and read == ["shop.py"]
    code.unlink()
    assert p.loaders(tmp_path, ["1x_B.mhprefab"]) == {}
