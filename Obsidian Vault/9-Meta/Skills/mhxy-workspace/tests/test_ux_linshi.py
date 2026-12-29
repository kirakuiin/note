import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import testreport  # noqa: E402
import ux_linshi as l  # noqa: E402
import ux_prefab as p  # noqa: E402
import ux_sync  # noqa: E402

OLD, NEW = "linshi/a/plate.tcp", "common/plate.tcp"


def write(path, name, state=None):
    """一个窗口里放一张图；两层数据都写，编辑器层带 wzife/。"""
    data = {"objects": [
        {"parent": 0, "__type": "Actor", "type_name": "XWidget", "fuid": 1, "name": "Main", "component_list": [], "child_list": [2]},
        {"parent": 1, "__type": "Actor", "type_name": "XActor", "fuid": 2, "name": "Plate", "component_list": [3], "child_list": []},
        {"parent": 2, "type_name": "MVImage", "fuid": 3, "GridLocal": 1, "Filename": f"wzife/{name}",
         "GridOffset": {"left": 6, "top": 6, "right": 6, "bottom": 6}}],
        "mhxy_data": {"Name": path.name, "ResourceMode": "PC", "MainMap": {"Name": "Main", "Type": "Dialog", "Width": 300, "Height": 200, "ObjList": ["ImagePlate"], "ImagePlateMap": {
            "Name": "Plate", "Type": "Image", "Width": 90, "Height": 40, "Flag": 0, "GridLocal": 1, "Filename": name, "GridInfo": [6, 6, 6, 6, 0]}}}}
    if state:
        data["mhxy_data"]["States"] = [{"Filename": state}]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(json.dumps(data, ensure_ascii=False, indent=2).encode())
    return path


@pytest.fixture
def work(tmp_path):
    root = tmp_path / "game/mhimage"
    (root / ".mhxy-workspace").mkdir(parents=True)
    write(tmp_path / "1x.nxgui/1x_Dialog_A_UI.mhprefab", OLD)
    return root, tmp_path / "1x.nxgui"


def note(root, **kinds):
    (root / ".mhxy-workspace" / p.LINSHI).write_text(json.dumps(kinds), encoding="utf-8")


def test_linshi_in_any_folder_level_but_not_in_names():
    assert p.is_linshi("linshi/a.tcp") and p.is_linshi("wzife/x/linshi/a.tcp") and p.is_linshi("x\\Linshi\\a.tcp")
    assert not p.is_linshi("x/linshi.tcp") and not p.is_linshi("linshi2/a.tcp")


def test_lists_controls_and_state_pictures(work):
    write(work[1] / "1x_Dialog_B_UI.mhprefab", NEW, state="x/linshi/s.tcp")
    assert l.usages(work[1]) == {OLD: {"1x_Dialog_A_UI.mhprefab": ["Plate"]}, "x/linshi/s.tcp": {"1x_Dialog_B_UI.mhprefab": ["States"]}}


def test_check_and_commit_only_remind(work, monkeypatch):
    root, folder = work
    checked = p.check(folder)
    assert not any(OLD in t for t in checked["problems"]) and any(OLD in t for t in checked["notes"])
    monkeypatch.setattr(ux_sync, "on_server", lambda *_: {})
    monkeypatch.setattr(ux_sync, "changes", lambda _: ({}, []))
    monkeypatch.setattr(ux_sync.ux_editor, "call", lambda *a, **k: "[]")
    result = ux_sync.prepare(folder, "https://h/_test", "me", "a", False, root)
    assert result["ok"] and any(OLD in t for t in result["notes"])
    note(root, keep={"wzife/" + OLD: "界面负责人确认"})
    assert not any(OLD in t for t in ux_sync.prepare(folder, "https://h/_test", "me", "a", False, root)["notes"])


def test_test_request_blocks_temporary_ones_and_old_copies(work):
    root, folder = work
    assert l.gate(root)[1] and not l.gate(root)[0]  # 没登记工程只提示
    figma = root / ".mhxy-workspace/figma/k"
    figma.mkdir(parents=True)
    (figma / "样式-PC.json").write_text(json.dumps({"dir": str(folder)}), encoding="utf-8")
    assert len(l.gate(root)[0]) == 1
    assert testreport.linshi_gate(root, [])[0]
    write(folder / "1x_Dialog_A_UI.mhprefab", NEW)
    write(root.parent / "_test/ui/1x_Dialog_A_UI.mhprefab", OLD)
    assert l.gate(root)[0][0].startswith("_test")  # 工程换了但还没同步
    note(root, keep={OLD: "界面负责人确认"})
    assert not l.gate(root)[0]


def test_nine_slice_finds_plate_of_another_size():
    image = pytest.importorskip("PIL.Image")
    small = image.new("RGBA", (40, 40), (200, 150, 100, 255))
    small.paste((20, 20, 20, 255), (0, 0, 40, 5))
    big = image.new("RGBA", (90, 70), (200, 150, 100, 255))
    big.paste((20, 20, 20, 255), (0, 0, 90, 5))
    assert l.same_picture(l.compare([big], [small], (6, 6, 6, 6)))
    assert l.compare([big], [small], None) is None  # 没九宫不会拉伸
    assert l.compare([big], [small], (6, 6, 0, 0)) is None  # 只有左右能拉，高度不同也不行
    assert l.compare([big, big], [small], (6, 6, 6, 6)) is None  # 少一帧
    marked = big.copy()
    marked.paste((255, 0, 0, 255), (40, 30, 52, 42))  # 平均色差很小，但有一块明显不同
    assert not l.same_picture(l.compare([marked], [small], (6, 6, 6, 6)))


def test_replace_changes_both_layers_and_grid(work, monkeypatch):
    root, folder = work
    path = folder / "1x_Dialog_A_UI.mhprefab"
    before = path.read_bytes()
    monkeypatch.setattr(p, "grids", lambda *_: {"common/plate": [12, 13, 14, 15]})
    monkeypatch.setattr(p, "picture", lambda name, *_: (40, 40, 0, 0) if name == NEW else None)
    monkeypatch.setattr(l.ux_editor, "save", lambda files: [f.write_bytes(b) for f, b in files.items()] and [])
    assert l.replace(folder, root, {OLD: NEW}, False)["changed"] == {path.name: 2} and path.read_bytes() == before
    l.replace(folder, root, {OLD: NEW}, True)
    data = json.loads(path.read_text(encoding="utf-8"))
    image, control = data["objects"][2], data["mhxy_data"]["MainMap"]["ImagePlateMap"]
    assert image["Filename"] == f"wzife/{NEW}" and image["GridOffset"] == {"left": 12, "right": 13, "top": 14, "bottom": 15}
    assert control["Filename"] == NEW and control["GridLocal"] == 0 and "GridInfo" not in control
    assert image["Flag"] == control["Flag"] == 1  # 图 40×40、控件 90×40：只拉宽
    assert not l.usages(folder)
    with pytest.raises(l.ux.UxError):  # 已经换完，没有可换的
        l.replace(folder, root, {OLD: NEW}, False)


def test_replace_refuses_missing_or_temporary_target(work, monkeypatch):
    root, folder = work
    monkeypatch.setattr(p, "picture", lambda *_: None)
    for target in ("linshi/b.tcp", "nowhere/b.tcp"):
        with pytest.raises(l.ux.UxError):
            l.replace(folder, root, {OLD: target}, False)


def test_other_end_controls_are_found_by_name(work):
    assert l.used_pictures(work[1]) == {"1x_Dialog_A_UI.mhprefab": {"Plate": OLD}}


def test_picture_cut_with_background_ignores_corners():
    image = pytest.importorskip("PIL.Image")
    formal = image.new("RGBA", (40, 20), (90, 90, 120, 255))
    for x, y in ((0, 0), (39, 0), (0, 19), (39, 19)):
        formal.putpixel((x, y), (0, 0, 0, 0))
    cut = image.new("RGBA", (40, 20), (176, 184, 208, 255))
    cut.alpha_composite(formal)
    assert l.gap(cut, formal) == (0, 0)
    clear = image.new("RGBA", (40, 20), (0, 0, 0, 0))
    assert l.gap(image.new("RGBA", (40, 20), (176, 184, 208, 255)), clear)[0] > l.CLOSE  # 透明图不能当成一样


def test_suggests_control_size_when_picture_cannot_stretch():
    image = pytest.importorskip("PIL.Image")
    bar, formal = image.new("RGBA", (60, 14), (150, 250, 140, 255)), image.new("RGBA", (26, 12), (150, 250, 140, 255))
    assert l.resized([bar], [formal], (1, 1, 0, 0)) == [60, 12]
    assert l.resized([bar], [image.new("RGBA", (26, 12), (30, 30, 30, 255))], (1, 1, 0, 0)) is None
    assert l.resized([bar], [image.new("RGBA", (26, 30), (150, 250, 140, 255))], (1, 1, 0, 0)) is None


def test_left_over_files_block_testing_until_deleted(work):
    root, folder = work
    write(folder / "1x_Dialog_A_UI.mhprefab", NEW)
    for one in ("_test_pc/wzife/linshi/a/plate.tcp", "png2tcp/wzife/linshi/a/plate.png", "_test_pc/wzife/a/linshi.tcp"):
        (folder / one).parent.mkdir(parents=True, exist_ok=True)
        (folder / one).write_bytes(b"x")
    assert l.leftovers(folder) == ["_test_pc/wzife/linshi/a/plate.tcp"]  # png2tcp 只在本机
    assert "1 个临时图文件" in l.gate(root, [folder])[0][0]
    note(root, keep={OLD: "小王"})
    assert l.gate(root, [folder])[0] == []


def test_check_finds_zero_size_controls_that_code_measures(work):
    root, folder = work
    file = write(folder / "1x_Dialog_A_UI.mhprefab", NEW)
    code = root / "westworld/ui_msg/a_msg.py"
    code.parent.mkdir(parents=True)
    code.write_text('UiFileName = "1x_Dialog_A_UI.mhprefab"\nw, h = self.imgPlate.get_size()\n', encoding="utf-8")

    def problems(**values):
        data = json.loads(file.read_text(encoding="utf-8"))
        data["mhxy_data"]["MainMap"]["ImagePlateMap"].update(values)
        file.write_text(json.dumps(data), encoding="utf-8")
        return [t for t in p.check(folder, root=root)["problems"] if "要取它的大小" in t]
    assert not problems()
    assert len(problems(Width=0, Height=0)) == 1
    assert not problems(AnchorMin=[0.0, 0.0], AnchorMax=[1.0, 1.0])  # 随父节点铺满


def test_lone_grid_left_from_old_picture():
    def look(grid, **values):
        one = {"GridLocal": 1, "Flag": 3, "Filename": "wzife/common/plate.tcp", "GridOffset": dict(zip(("left", "right", "top", "bottom"), grid)), **values}
        return [len(x) for x in p.lone_grids([("/ImagePlate", {}, [one], {})], {"common/plate": [5, 6, 7, 8]})]
    assert look((0, 0, 0, 0)) == [1, 0]
    assert look((1, 1, 1, 1)) == [0, 1]
    assert look((5, 6, 7, 8)) == look((0, 0, 0, 0), GridLocal=0) == look((0, 0, 0, 0), Flag=0) == [0, 0]


def test_refill_only_touches_cleared_editor_grids(work, monkeypatch):
    root, folder = work
    file = write(folder / "1x_Dialog_A_UI.mhprefab", NEW)
    monkeypatch.setattr(p, "grids", lambda *a: {"common/plate": [5, 6, 7, 8]})
    monkeypatch.setattr("ux_editor.save", lambda files: [f.write_bytes(d) for f, d in files.items()] and [])

    def put(**values):
        data = json.loads(file.read_text(encoding="utf-8"))
        data["objects"][2].update(values)
        file.write_bytes(json.dumps(data, ensure_ascii=False, indent=2).encode())
        return data
    zero = dict.fromkeys(("left", "top", "right", "bottom"), 0)
    for values in ({"GridLocal": 0, "Flag": 0, "GridOffset": zero}, {"GridLocal": 1, "Flag": 3}, {"GridLocal": 0, "Flag": 3, "GridOffset": {**zero, "top": 2}}):
        put(**values)
        assert p.refill(folder, root, apply=True)["count"] == 0
    before = put(GridOffset=zero)
    assert p.refill(folder, root)["count"] == 1 and json.loads(file.read_text(encoding="utf-8")) == before  # 只预览
    p.refill(folder, root, apply=True)
    before["objects"][2]["GridOffset"] = {"left": 5, "top": 7, "right": 6, "bottom": 8}
    assert json.loads(file.read_text(encoding="utf-8")) == before


def test_add_puts_pictures_in_linshi(work, monkeypatch):
    image = pytest.importorskip("PIL.Image")
    root, folder = work
    small, big = root.parent / "icon.png", root.parent / "page.png"
    image.new("RGBA", (30, 30), (1, 2, 3, 255)).save(small)
    image.new("RGBA", (400, 300), (1, 2, 3, 255)).save(big)
    monkeypatch.setattr(l, "CONVERTER", small)
    monkeypatch.setattr(l.subprocess, "run", lambda command, **_: Path(command[3]).write_bytes(b"TP"))
    result = l.add(folder, "pet_train", [small, big])
    assert result["added"] == {"icon.png": "linshi/pet_train/icon.tcp", "page.png": "linshi/pet_train/page.tcp"}
    assert (folder / "_test_pc/wzife/linshi/pet_train/icon.tcp").is_file()
    assert len(result["notes"]) == 1 and "page.png" in result["notes"][0]  # 大图提醒先用通用底板拼
    monkeypatch.setattr(l.subprocess, "run", lambda *_, **__: None)
    with pytest.raises(l.ux.UxError):  # 没转出来不能拿旧的充数
        l.add(folder, "pet_train", [small])
    for name, files in (("宠物", [small]), ("../x", [small]), ("a", [root / "none.png"])):
        with pytest.raises(l.ux.UxError):
            l.add(folder, name, files)


def test_suggests_same_use_when_looks_differ():
    image = pytest.importorskip("PIL.Image")

    def solid(size, color):
        return image.new("RGBA", size, (*color, 255))
    line = {"x/线.tcp": ([solid((180, 1), (0, 0, 0))], (70, 60, 0, 0)), "x/竖线.tcp": ([solid((1, 180), (9, 9, 9))], (0, 0, 70, 60)),
            "x/底.tcp": ([solid((40, 40), (9, 9, 9))], (5, 5, 5, 5))}
    assert l.by_use([solid((204, 2), (200, 200, 220))], line) == ["x/线.tcp"]
    tabs = {"x/近.tcp": ([solid((22, 45), (150, 30, 40))] * 5, (0, 0, 5, 6)), "x/远.tcp": ([solid((22, 45), (0, 200, 0))] * 5, (0, 0, 5, 6)),
            "x/少帧.tcp": ([solid((23, 49), (130, 10, 50))], None)}
    assert l.by_use([solid((23, 49), (130, 10, 50))] * 5, tabs) == ["x/近.tcp", "x/远.tcp"]
    assert l.by_use([solid((60, 60), (1, 1, 1))], tabs) == []  # 单帧普通图不猜


def test_splits_big_picture_into_plates():
    image = pytest.importorskip("PIL.Image")

    def plate(size, color):
        result = image.new("RGBA", size, (20, 20, 20, 255))
        result.paste((*color, 255), (2, 2, size[0] - 2, size[1] - 2))
        return result
    big = image.new("RGBA", (300, 200), (0, 0, 0, 0))
    big.paste(plate((120, 200), (180, 180, 220)), (0, 0))
    big.paste(plate((160, 90), (90, 90, 140)), (140, 0))
    drawn = plate((160, 90), (180, 180, 220))
    drawn.paste((255, 0, 0, 255), (40, 30, 120, 60))  # 底板中间画着别的东西
    big.paste(drawn, (140, 110))
    plates = {"浅": (plate((30, 30), (180, 180, 220)), (5, 5, 5, 5)), "深": (plate((30, 30), (90, 90, 140)), (5, 5, 5, 5))}
    assert l.parts(big, plates) == [
        {"box": [0, 0, 120, 200], "same": ["浅"], "plate": []},
        {"box": [140, 0, 160, 90], "same": ["深"], "plate": []},
        {"box": [140, 110, 160, 90], "same": [], "plate": ["浅"]}]
