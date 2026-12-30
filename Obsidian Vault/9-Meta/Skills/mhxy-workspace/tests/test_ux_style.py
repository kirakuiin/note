"""ux_style：用虚构稿子和 prefab 测样式比对；不访问网络，不改 prefab。"""
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ux_style as s
from test_ux_split import LINK, comp, document, heading, node, project, text  # noqa: F401

IMAGE = [{"type": "IMAGE"}]


def color(value):
    return [{"type": "SOLID", "color": {c: int(value[1 + 2 * i:3 + 2 * i], 16) / 255 for i, c in enumerate("rgb")}}]


def box(item, x, y, width, height):
    item["absoluteBoundingBox"] = {"x": x, "y": y, "width": width, "height": height}
    return item


def picture(name, *place):
    """带九宫格切片的组件，和稿子里一样。"""
    return box(node("INSTANCE", name, *(box(node("RECTANGLE", "Rectangle_slice", fills=IMAGE), place[0], place[1], 2, 2) for _ in range(3))), *place)


def words(value, tint, *place, size=14):
    return box(text(value, size, fills=color(tint)), *place)


def control(kind, name, x, y, width, height, **extra):
    children = extra.pop("children", [])
    return {"Name": name, "Type": kind, "X": x, "Y": y, "Width": width, "Height": height, "ObjList": [c["Type"] + c["Name"] for c in children],
            **{c["Type"] + c["Name"] + "Map": c for c in children}, **extra}


@pytest.fixture
def setup(project, monkeypatch):  # noqa: F811
    root, config = project
    window = box(node("FRAME", "弹窗",
                      picture("yellow_btn_红按钮 1", 130, 250, 80, 23), words("领取", "#FFFFFF", 130, 254, 80, 14),
                      picture("blue_frame_物品框 1", 150, 300, 50, 50), picture("blue_frame_物品框 1", 210, 300, 50, 50),
                      words("说明文字", "#732900", 130, 220, 60, 14), words("174级", "#732900", 230, 220, 40, 14)), 100, 200, 300, 200)
    board = comp(heading("商店", "新增", "自由设计"), node("INSTANCE", "DesignInstance", window))
    board["absoluteBoundingBox"].update(width=2000, height=1000)
    cache = config.parent / "figma-cache" / "KEY1"
    cache.mkdir(parents=True)
    (cache / "file.json").write_text(json.dumps(document(PC=[board])), encoding="utf-8")
    folder, prefabs = root / s.workspace.DIRECTORY / "figma" / "KEY1", root.parent / "_test" / "ui"
    folder.mkdir(parents=True)
    prefabs.mkdir(parents=True)
    red = control("Button", "Get", 30, 50, 80, 23, Filename="a/yellow_btn_红按钮.tcp", Text="领取", Color=0xFFFFFF, Font="华康圆体14")
    cell = control("Panel", "ITEM", 0, 0, 50, 50, children=[control("Image", "Bg", 0, 0, 50, 50, Filename="b/blue_frame_物品框.tcp")])
    controls = {"button": red, "list": control("ScrollPanel", "List", 50, 100, 120, 60, ItemWidth=50, ItemHeight=50, Gap=10, children=[cell]),
                "note": control("RichLabel", "Note", 30, 20, 60, 14, Text="#c732900说明文字#l", Font="华康圆体14"),
                "level": control("RichLabel", "Level", 130, 20, 40, 14, Text="#c732900175级", Font="华康圆体14")}
    pairs, decisions = [{"board": board["id"], "prefab": "Shop_UI"}], {}

    def run(name="Shop_UI", width=300, height=200, x=0, y=0):
        items = [{**c, "X": c["X"] + x, "Y": c["Y"] + y} for c in controls.values()]
        main = control("Panel", "Main", 7, 9, width, height, children=items)
        (prefabs / f"{name}.mhprefab").write_text(json.dumps({"mhxy_data": {"MainMap": main}}, ensure_ascii=False), encoding="utf-8")
        (folder / "样式-PC.json").write_text(json.dumps({"pairs": pairs, "decisions": decisions}), encoding="utf-8")
        return s.main(["--root", str(root), "--global-config", str(config), "--link", LINK])
    return controls, pairs, decisions, run, folder, window


def result(capsys):
    return json.loads(capsys.readouterr().out)


def test_identical_window_has_no_differences(setup, capsys):
    """整窗坐标偏移、列表模板平移、示意数值都不算差异。"""
    *_, run, folder, window = setup
    assert run() == 0
    got = result(capsys)
    assert got["open"] == 0 and got["prefabs"]["Shop_UI.mhprefab"]["frame"] == window["id"]
    assert got["prefabs"]["Shop_UI.mhprefab"]["matched"] == 6


def test_reports_each_kind_and_keeps_ids(setup, capsys):
    controls, _, decisions, run, folder, _ = setup
    controls["button"].update(Filename="linshi/blue_btn_红小按钮.tcp", Color=0)
    controls["note"].update(Text="#c202336说明文字", Font="华康圆体12", Y=40)
    controls["list"]["PanelITEMMap"]["ImageBgMap"]["Width"] = 60
    assert run() == 0
    kinds = result(capsys)["prefabs"]["Shop_UI.mhprefab"]["differences"]
    assert kinds == {"资源不同": 1, "文字颜色不同": 2, "字号不同": 1, "位置或尺寸不同": 2, "临时资源": 1}  # 两个格子合并成一条
    report = (folder / "样式-PC.md").read_text(encoding="utf-8")
    assert "| 编号 |" in report and "yellow_btn_红按钮" in report and "#732900" in report and "（2 处）" in report

    ident = next(line for line in report.splitlines() if "yellow_btn_红按钮" in line).split("|")[1].strip()
    decisions[ident] = {"result": "待确认"}
    assert run() == 1 and "note" in result(capsys)["error"]
    decisions[ident]["note"] = "蓝色皮肤没有这张"
    controls["button"]["Font"] = "华康圆体14"
    decisions["S000000"] = {"result": "不是问题", "note": "已经改掉的旧差异"}
    assert run() == 0
    got = result(capsys)
    assert got["open"] == 6 and got["stale_decisions"] == ["S000000"]
    assert "## 需要你决定" in (folder / "样式-PC.md").read_text(encoding="utf-8")


def test_state_overrides_count_as_valid(setup, capsys):
    """默认状态是别的图，但某个状态用了稿子的图和文字，不算差异。"""
    controls, *_, run, _, _ = setup
    button = controls["button"]
    wanted = {k: button[k] for k in ("Filename", "Text", "Color")}
    button.update(Filename="a/yellow_btn_黄按钮.tcp", Text="开始", Color=0x732900)
    inner = control("Panel", "Box", 0, 0, 120, 100, children=[button], Status3={"Done": {"Button|Get": wanted}})
    controls["button"] = inner
    assert run() == 0 and result(capsys)["open"] == 0


def test_named_status_replaces_position(setup, capsys):
    """代码打开时切到某个状态：配了 status 就按那个状态的位置比，状态名写错要提示。"""
    controls, pairs, _, run, _, _ = setup
    button = controls["button"]
    right = {"X": button["X"], "Width": button["Width"]}
    button.update(X=200, Width=60)
    controls["button"] = control("Panel", "Box", 0, 0, 120, 100, children=[button], Status3={"look": {"Button|Get": right}})
    assert run() == 0 and result(capsys)["open"] > 0
    pairs[0]["status"] = ["look"]
    assert run() == 0 and result(capsys)["open"] == 0
    pairs[0]["status"] = ["lok"]
    assert run() == 0 and any("lok" in w for w in result(capsys)["warnings"])


def test_embedded_panel_is_located_by_content(setup, capsys):
    """面板比稿子窗口小很多，按内容定位；对不上的明确报出来，不硬配。"""
    controls, pairs, _, run, _, _ = setup
    assert run(width=200, height=170, x=-20, y=-10) == 0
    got = result(capsys)
    assert got["open"] == 0 and got["prefabs"]["Shop_UI.mhprefab"]["matched"] == 6
    controls.clear()
    controls["x"] = control("Image", "X", 0, 0, 9, 9, Filename="a/other_图.tcp")
    assert run(width=50, height=50) == 0
    got = result(capsys)
    assert not got["prefabs"] and "候选" in got["warnings"][0] and "弹窗" in got["warnings"][0]


def test_reports_controls_missing_from_draft(setup, capsys):
    """稿子没有的按钮要报；判为不是问题后报告里只计数。隐藏的和叠在同一位置的不报。"""
    controls, _, decisions, run, folder, _ = setup
    controls["more"] = control("Button", "More", 220, 150, 60, 23, Filename="a/yellow_btn_黄按钮.tcp", Text="经脉")
    controls["hide"] = control("Button", "Hide", 220, 180, 60, 15, Filename="a/yellow_btn_黄按钮.tcp", Text="隐藏", Hided=1)
    controls["icon"] = control("Image", "Icon", 31, 51, 78, 21, Filename="a/光效.tcp")
    assert run() == 0
    got = result(capsys)
    assert got["prefabs"]["Shop_UI.mhprefab"]["differences"] == {"稿子没有、界面多出来": 1}
    report = (folder / "样式-PC.md").read_text(encoding="utf-8")
    ident = next(line for line in report.splitlines() if "经脉" in line).split("|")[1].strip()
    decisions[ident] = {"result": "不是问题", "note": "已定保留"}
    assert run() == 0 and result(capsys)["open"] == 0
    report = (folder / "样式-PC.md").read_text(encoding="utf-8")
    assert "经脉" not in report and "| 1 |" in report


def test_icon_groups_compared_across_prefabs():
    def group(name, *files):
        return [{"type": "Image", "hidden": False, "path": f"{name}/Icon{k}", "files": [f"n/blue_img_{'底图' * (name == 'D')}{f}.tcp"]} for k, f in enumerate(files)]
    same = {"A": group("A", "护腕", "项链", "衣物"), "B": group("B", "衣物", "护腕", "项链"), "C": group("C", "剑", "刀", "枪")}
    assert s.inconsistent(same) == []
    found = s.inconsistent({**same, "D": group("D", "护腕", "鞋子", "衣物")})
    assert len(found) == 2 and all("鞋子" in f["draft"] + f["actual"] for f in found)


def test_group_button_split_and_resource_names():
    tabs = s.tabs({"Text": "甲;乙", "Width": 210, "Height": 20, "Inter": 10, "Num": 2})
    assert tabs == [("甲", (0, 0, 100, 20)), ("乙", (110, 0, 100, 20))]
    assert s.same_resource(["btn_yellow_btn_红按钮 1"], ["yellow_btn_红按钮.tcp"])
    assert s.same_resource(["blue_btn_小按钮0003"], ["blue_btn_小按钮.tcp"])
    assert s.same_resource(["yellow_btn_红按钮"], ["blue_btn_红按钮.tcp"]) is False
    assert s.same_resource(["内底板", "image 12"], ["blue_bg_底板.tcp"]) is None


def test_pictures_compare_pixels(tmp_path, monkeypatch):
    """像素说了算：名字不同但同一张图算一致，九宫格切片先拼回去，解不出来返回 None。"""
    Image = pytest.importorskip("PIL.Image")
    fills = tmp_path / "fills"
    fills.mkdir()
    red, blue = (200, 0, 0, 255), (0, 0, 200, 255)
    Image.new("RGBA", (20, 10), red).save(fills / "whole.png")
    parts = []
    for y in range(2):
        for x in range(2):
            Image.new("RGBA", (10, 5), red if x == 0 else blue).save(fills / f"p{x}{y}.png")
            parts.append(box(node("RECTANGLE", "Rectangle", fills=[{"type": "IMAGE", "imageRef": f"p{x}{y}"}]), x * 40, y * 40, 40, 40))
    half = Image.new("RGBA", (20, 10), red)
    half.paste(Image.new("RGBA", (10, 10), blue), (10, 0))
    frames = {"red.tcp": [Image.new("RGBA", (20, 10), red)], "half.tcp": [half], "big.tcp": [Image.new("RGBA", (90, 90), red)], "none.tcp": []}
    monkeypatch.setattr(s.tcp_view, "find_dll", lambda: (_ for _ in ()).throw(s.tcp_view.TcpViewError("没有")))
    warnings = []
    pictures = s.Pictures("KEY1", tmp_path, "PC", tmp_path / "项目", {}, warnings)
    whole = {"node": box(node("RECTANGLE", "x", fills=[{"type": "IMAGE", "imageRef": "whole"}]), 0, 0, 60, 30)}
    sliced = {"node": box(node("INSTANCE", "x", *parts), 0, 0, 80, 80)}
    board = box(node("FRAME", "Comp_1"), 0, 0, 100, 100)
    assert pictures.same(board, whole, ["red.tcp"]) is None and "只比名字" in warnings[0]
    pictures.core = object()
    pictures.tcp = frames.get
    assert pictures.same(board, whole, ["half.tcp", "red.tcp"]) is True
    assert pictures.same(board, whole, ["half.tcp"]) is False and pictures.same(board, whole, ["big.tcp"]) is False
    assert pictures.same(board, sliced, ["half.tcp"]) is True
    assert pictures.same(board, whole, ["none.tcp"]) is None


def test_download_takes_only_missing(tmp_path, monkeypatch):
    calls, broken = [], []

    class Figma:
        def __init__(self, key, home):
            if broken:
                raise s.ux_figma.FigmaError("没有登录 Figma")

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def fills(self, refs):
            calls.append(refs)
            return {ref: b"png" for ref in refs if ref != "gone"}
    monkeypatch.setattr(s.ux_figma, "Figma", Figma)
    warnings = []
    pictures = s.Pictures("KEY1", tmp_path, "PC", tmp_path / "项目", {}, warnings)
    pictures.close()
    pictures.core, pictures.unsure, before = object(), "", len(warnings)

    def items(*refs):
        return [{"kind": "image", "node": node("RECTANGLE", "x", fills=[{"type": "IMAGE", "imageRef": ref}])} for ref in refs]
    pictures.download(items("r1"))
    pictures.download(items("r1", "r2"))
    assert calls == [["r1"], ["r2"]] and not pictures.unsure and (tmp_path / "fills" / "r2.png").read_bytes() == b"png"
    pictures.download(items("gone"))
    pictures.download(items("gone"))  # 稿子里没有的不反复开浏览器
    assert len(calls) == 3 and "1 张" in pictures.unsure
    again = s.Pictures("KEY1", tmp_path, "PC", tmp_path / "项目", {}, [])
    again.close()
    again.core, again.unsure = object(), ""
    again.download(items("gone"))  # 下次运行也记得，但照样提示
    assert len(calls) == 3 and "1 张" in again.unsure
    (tmp_path / "file.json").write_text("{}", encoding="utf-8")  # 稿子重新取过：再找一遍
    again.download(items("gone"))
    assert len(calls) == 4
    broken.append(True)
    pictures.download(items("r3"))
    assert len(warnings) == before + 2 and "没有登录" in warnings[-1] and pictures.failed


def test_missing_prefab_is_an_error(setup, capsys):
    _, pairs, _, run, _, _ = setup
    pairs[0]["prefab"] = "Nope_UI"
    assert run() == 1 and "Nope_UI" in result(capsys)["error"]
