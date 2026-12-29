"""ux_need、ux_prefab：用虚构稿子和 prefab 测需求核对、拷贝、检查和生成初版；不访问网络，不调用找资源的工具。"""
import json
from pathlib import Path
import struct
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ux_need as n
import ux_prefab as p
import ux_style
from test_ux_split import LINK, comp, document, heading, node, project, text  # noqa: F401
from test_ux_style import box, color, picture, words

PC_DOC = "# 商店\n\n| 编号 | 内容 | 说明 |\n| --- | --- | --- |\n| A1 | 确认 | 「点击后弹确认」 |\n| A2 | 关闭 | 「买完关闭」 |\n"
HT_DOC = "# HT\n\n| 编号 | PC 条目 | HT |\n| --- | --- | --- |\n| HA1 | A1 确认 | 改：「长按弹确认」 |\n"


def board(title, *notes):
    result = comp(heading(title, "新增", "自由设计"), text("购买", 52, y=50), *(text(t, y=60 + 10 * i) for i, t in enumerate(notes)))
    result["absoluteBoundingBox"].update(width=2000, height=1000)
    return result


@pytest.fixture
def work(project):  # noqa: F811
    """拆好的 PC、HT 两页稿子和写好的需求文档。"""
    root, config = project
    boards = {"PC": board("商店", "点击后弹确认", "买完关闭"), "HT": board("商店", "长按弹确认", "买完关闭")}
    cache = config.parent / "figma-cache" / "KEY1"
    cache.mkdir(parents=True)
    (cache / "file.json").write_text(json.dumps({**document(PC=[boards["PC"]], HT=[boards["HT"]]), "lastModified": "2020-01-01T00:00:00Z"}), encoding="utf-8")
    folder, docs = root / n.workspace.DIRECTORY / "figma" / "KEY1", root / "spec"
    folder.mkdir(parents=True)
    docs.mkdir()
    (docs / "A_商店.md").write_text(PC_DOC, encoding="utf-8")
    (docs / "HT_差异.md").write_text(HT_DOC, encoding="utf-8")
    return root, config, folder, docs, boards


def output(capsys):
    return json.loads(capsys.readouterr().out)


# ---------- 需求核对 ----------

def test_need_reports_gaps(work, capsys):
    root, config, _, docs, _ = work

    def run(page):
        code = n.main(["--root", str(root), "--global-config", str(config), "--link", LINK, "--docs", str(docs), "--page", page])
        return code, "\n".join(output(capsys)["problems"])
    assert run("PC") == (0, "") and run("HT") == (0, "")  # “买完关闭”和 PC 一字不差，HT 不用再写
    (docs / "A_商店.md").write_text(PC_DOC.replace("「买完关闭」", "「买完就关掉」").replace("| A2 |", "| A1 |"), encoding="utf-8")
    (docs / "HT_差异.md").write_text(HT_DOC.replace("A1 确认", "A9 确认"), encoding="utf-8")
    code, problems = run("PC")
    assert code == 1
    for expected in ("没写进文档：商店：买完关闭", "不是稿子原文：A_商店.md:6 买完就关掉", "编号重复：A1"):
        assert expected in problems
    assert "HA1 引用的 PC 条目 A9 不存在" in run("HT")[1]


def test_need_ignores_typography_and_other_sources():
    assert n.squeeze("点击**【确认】**，关闭<br>") == n.squeeze("点击[确认], 关闭")
    boards = {"1": {"screens": [], "sections": [{"title": "", "lines": ["规则："]}], "ui_texts": []}}
    assert not n.coverage(boards, [], ())


def test_need_lists_ht_items_to_review_after_pc_changes(work, capsys):
    root, config, folder, docs, _ = work
    args = ["--root", str(root), "--global-config", str(config), "--link", LINK, "--docs", str(docs), "--page", "HT"]
    (folder / "需求-HT.json").write_text(json.dumps({"skip": {"原文": "原因"}}), encoding="utf-8")
    assert n.main([*args, "--confirm"]) == 0 and "pc_changed" not in output(capsys)
    assert n.main(args) == 0 and "pc_changed" not in output(capsys)
    (docs / "A_商店.md").write_text(PC_DOC.replace("| 确认 |", "| 二次确认 |").replace("| 关闭 |", "| 关窗 |"), encoding="utf-8")
    assert n.main(args) == 0
    assert output(capsys)["pc_changed"] == {"review": {"HA1": ["A1"]}, "follow": ["A2"]}
    assert json.loads((folder / "需求-HT.json").read_text(encoding="utf-8"))["skip"] == {"原文": "原因"}


# ---------- prefab ----------

def prefab(path, mode="PC", ref=None):
    """编辑器格式的最小 prefab：窗口里一个文字，可选引用一个子面板。"""
    builder = object.__new__(p.Builder)
    place = {"position": {"x": 0.0, "y": 0.0, "z": 0.0}, "size": {"x": 1.0, "y": 1.0}, **p.CORNER}
    root = {"parent": 0, "__type": "Actor", "type_name": "XWidget", "fuid": 1, "component_list": [2, 3], "child_list": []}
    main = {"Name": "", "X": 0, "Y": 0, "Width": 300, "Height": 200, "Filename": "blue", "Title": "旧标题", "ObjList": [], "Type": "Dialog"}
    builder.data = {"objects": [root, {"parent": 1, "type_name": "UITransform", "fuid": 2, **place},
                                {"parent": 1, "type_name": "MVDialog", "fuid": 3, "Filename": "blue", "Title": "旧标题"}],
                    "mhxy_data": {"Name": path.name, "ResourceMode": mode, "MainMap": main}}
    builder.next, value = 4, {"Text": "旧文字", "Font": "华康圆体14", "Color": 0}
    builder.add((root, main), "RichLabel", "Old", (10, 50, 40, 14), value, value)
    if ref:
        node_, control = builder.add((root, main), "Panel", "Child", (0, 0, 10, 10), {"UIName": ref}, {"UIName": ref})
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(json.dumps(builder.data, ensure_ascii=True, indent="\t", separators=(",", ":")).replace("\n", "\r\n").encode())
    return path


def test_copy_renames_nested_panels(tmp_path, capsys):
    old = tmp_path / "2025old.nxgui"
    main = prefab(old / "2025old_Dialog_Shop_UI.mhprefab", ref="2025old.nxgui/2025old_Panel_Item_UI.mhprefab")
    prefab(old / "2025old_Panel_Item_UI.mhprefab")
    before, mine = main.read_bytes(), tmp_path / "2026new.nxgui"
    mine.mkdir()
    args = ["copy", "--page", "PC", "--dir", str(mine), "--source", str(main)]
    assert p.main(args) == 0 and not output(capsys)["warnings"]
    assert {x.name for x in mine.iterdir()} == {"2026new_Dialog_Shop_UI.mhprefab", "2026new_Panel_Item_UI.mhprefab"}
    copied = (mine / "2026new_Dialog_Shop_UI.mhprefab").read_bytes()
    assert main.read_bytes() == before and copied == before.replace(b"2025old", b"2026new")  # 只有名字和引用变
    assert p.main(["check", "--dir", str(mine)]) == 0
    capsys.readouterr()
    assert p.main(args) == 1 and "不覆盖" in output(capsys)["error"]
    assert p.main([*args[:2], "HT", *args[3:]]) == 1 and "M 开头" in output(capsys)["error"]


def test_check_finds_broken_structure(tmp_path, capsys):
    pc, ht = tmp_path / "x.nxgui", tmp_path / "Mx.nxgui"
    prefab(pc / "x_UI.mhprefab", ref="other.nxgui/y.mhprefab")
    path = prefab(ht / "Mx_UI.mhprefab", "HT")
    data = json.loads(path.read_bytes())
    data["objects"][-3]["name"] = "Renamed"
    data["objects"][-1]["fuid"] = data["objects"][-2]["fuid"]
    path.write_text(json.dumps(data), encoding="utf-8")
    assert p.main(["check", "--dir", str(pc)]) == 1
    assert "other.nxgui/y.mhprefab 不存在" in "\n".join(output(capsys)["problems"])
    assert p.main(["check", "--dir", str(ht), "--pc", str(pc)]) == 1
    problems = "\n".join(output(capsys)["problems"])
    for expected in ("Renamed 只在编辑器数据里有", "RichLabelOld 只在运行时数据里有", "编号重复"):
        assert expected in problems


def test_rolling_text_must_be_one_line(tmp_path):
    path = prefab(tmp_path / "x.nxgui" / "x_UI.mhprefab")
    data = json.loads(path.read_bytes())
    label = data["mhxy_data"]["MainMap"]["RichLabelOldMap"]
    for text, expected in (("点击#r交换", True), ("玩家姓名", False)):
        label.update(RollEnable=True, Text=text)
        path.write_text(json.dumps(data), encoding="utf-8")
        assert any("滚动" in x for x in p.check(path.parent)["problems"]) is expected


def test_draft_converts_text_and_known_pictures(work, monkeypatch, capsys):
    root, config, _, _, boards = work
    group = box(node("FRAME", "列表", words("剩余\n3 个", "#112233", 130, 300, 60, 30, size=16)), 120, 290, 100, 60)
    window = box(node("FRAME", "弹窗", words("新标题", "#FFFFFF", 200, 205, 60, 14), picture("blue_btn_按钮 1", 150, 260, 80, 23),
                      picture("奇怪的图 1", 150, 330, 50, 50), group), 100, 200, 300, 200)
    boards["PC"]["children"].append(node("INSTANCE", "DesignInstance", window))
    (config.parent / "figma-cache/KEY1/file.json").write_text(json.dumps(document(PC=[boards["PC"]])), encoding="utf-8")
    monkeypatch.setattr(ux_style.Pictures, "suggest", lambda self, names: "common/blue_btn_按钮.tcp" if "blue_btn_按钮 1" in names else "")
    template, mine = prefab(root / "t.nxgui" / "t_UI.mhprefab"), root / "new.nxgui"
    mine.mkdir()
    args = ["draft", "--root", str(root), "--global-config", str(config), "--link", LINK, "--page", "PC", "--frame", window["id"],
            "--template", str(template), "--dir", str(mine), "--name", "new_UI", "--panel", f"{group['id']}=List"]
    assert p.main(args) == 0
    result = output(capsys)
    assert (result["texts"], result["images"], list(result["images_not_made"])) == (1, 1, ["奇怪的图"])
    main = json.loads((mine / "new_UI.mhprefab").read_bytes())["mhxy_data"]["MainMap"]
    label = main["PanelListMap"]["RichLabelLabel1Map"]
    assert main["Title"] == "新标题" and main["ImageImage1Map"]["Filename"] == "common/blue_btn_按钮.tcp"
    assert (label["Text"], label["Font"], label["Color"], label["X"], label["Y"]) == ("剩余#r3 个", "华康圆体16", 0x112233, 10, 10)
    assert p.main(["check", "--dir", str(mine)]) == 0
    capsys.readouterr()
    assert p.main(args) == 1 and "不覆盖" in output(capsys)["error"]


def test_find_keeps_results_and_choose_prefers_sure_ones(tmp_path, monkeypatch):
    calls = []

    class Process:
        returncode = 0

        def __init__(self, command, **_):
            calls.append(command)
            rows = [[command[-1], [["R:\\x\\wzife_ht\\a\\图.tcp", False, None]]]]
            self.stdout = [json.dumps(r) for r in rows]

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    class Picture:
        def save(self, path):
            Path(path).write_bytes(b"x")
    (tmp_path / "runtime").mkdir()
    (tmp_path / "runtime" / "python.exe").write_bytes(b"")
    monkeypatch.setattr(p, "FINDER", tmp_path)
    monkeypatch.setattr(p.subprocess, "Popen", Process)
    for _ in range(2):
        assert p.find({"h1": Picture()}, "HT", tmp_path, []) == {"h1": [["a/图.tcp", False, None]]}
    assert len(calls) == 1  # 第二次用记录，不再查
    pictures = type("P", (), {"tcp": lambda self, name: [] if "没有" in name else [1]})()
    found = [["linshi/a.tcp", True, None], ["没有.tcp", True, None], ["x/a.tcp", False, None], ["x/b.tcp", True, None], ["newuniversal2020/c.tcp", True, None]]
    assert p.choose(found, pictures)[0] == "newuniversal2020/c.tcp" and p.choose(found[:3], pictures)[0] == "x/a.tcp"
    assert p.choose(found[:2], pictures) is None


def test_slices_of_one_picture_are_merged():
    def item(x, y, w, h, look="a"):
        return {"rect": (x, y, w, h), "look": look}
    nine = [item(x, y, w, h) for y, h in ((0, 5), (5, 50), (55, 5)) for x, w in ((0, 5), (5, 90), (95, 5))]
    icons = [item(x, 80, 20, 20) for x in (0, 30, 60)]  # 分开摆的同一张图不合并
    three = [item(x, 120, w, 10, "b") for x, w in ((0, 5), (5, 90), (95, 5))]
    merged = p.merge_slices([*nine, {"rect": (0, 0, 1, 1)}, *icons, *three])
    assert [m["rect"] for m in merged] == [(0, 0, 100, 60), (0, 0, 1, 1), *(i["rect"] for i in icons), (0, 120, 100, 10)]


def test_nine_grid_from_project_table(tmp_path):
    folder = tmp_path / "share" / "ui_data"
    folder.mkdir(parents=True)
    (folder / "infovstylegrid_share.py").write_text(
        'GridTableDic = {\n"normal": {\n"a/底": (1,2,3,4,0),\n#"a/旧": (9,9,9,9,0),\n"a/B": ( 5, 6, 0, 0, 1 ),\n}}\nHTGridTableDic = {"normal": {\n"a/底": (7,8,9,10,0),\n}}',
        encoding="utf-8")
    assert p.grids(tmp_path, "PC") == {"a/底": [1, 2, 3, 4], "a/b": [5, 6, 0, 0]}
    assert p.grids(tmp_path, "HT")["a/底"] == [7, 8, 9, 10] and p.grids(tmp_path / "x", "PC") == {}
    assert p.stretch((10, 10), (50, 10), [1, 2, 3, 4]) == (1, {"left": 1, "right": 2, "top": 3, "bottom": 4})
    assert p.stretch((10, 10), (10, 10), [1, 2, 3, 4]) == (0, None) and p.stretch((10, 10), (50, 50), None) == (3, None)


def test_check_accepts_mobile_scroll_panel(tmp_path, capsys):
    def scroll(path, kind):
        text = path.read_text(encoding="utf-8").replace("RichLabelOld", kind + "Old")
        data = json.loads(text)
        data["mhxy_data"]["MainMap"][kind + "OldMap"]["Type"] = kind
        for item in data["objects"]:
            if item.get("type_name") == "MVRichLabel":
                item["type_name"] = "M" + kind
        path.write_text(json.dumps(data), encoding="utf-8")
    pc, ht = tmp_path / "x.nxgui", tmp_path / "Mx.nxgui"
    scroll(prefab(pc / "x_UI.mhprefab"), "ScrollPanel")
    scroll(prefab(ht / "Mx_UI.mhprefab", "HT"), "ScrollPanelMobile")
    p.main(["check", "--dir", str(ht), "--pc", str(pc)])
    assert not [x for x in output(capsys)["problems"] if "缺少 PC 有的控件" in x]


def test_pictures_updates_only_the_given_folder(tmp_path, monkeypatch, capsys):
    (tmp_path / "ht").mkdir()
    calls = []

    def run(command, **_):
        calls.append(command)
        if command[1] == "update":
            (tmp_path / "ht" / "图").mkdir()
            (tmp_path / "ht" / "图" / "a.png").write_bytes(b"x")
        return type("R", (), {"returncode": 0, "stdout": b"https://svn.example/pencil_res/ht\n", "stderr": b""})()
    monkeypatch.setattr(p.subprocess, "run", run)
    folder, _ = p.art("https://svn.example/pencil_res/ht/%E5%9B%BE/", tmp_path)
    assert calls[-1][-1] == str(folder) == str(tmp_path / "ht" / "图")
    for wrong in ("https://other.example/pencil_res/ht/图", "https://svn.example/pencil_res/../x", "https://svn.example/x"):
        count = sum(c[1] == "update" for c in calls)
        with pytest.raises(p.ux.UxError):
            p.art(wrong, tmp_path)
        assert sum(c[1] == "update" for c in calls) == count


def test_pictures_exports_what_the_project_lacks(work, monkeypatch, capsys):
    image = pytest.importorskip("PIL.Image")
    root, config, _, _, boards = work
    window = box(node("FRAME", "弹窗", picture("blue_btn_按钮 1", 150, 260, 80, 23), picture("奇怪的图 1", 150, 330, 50, 50)), 100, 200, 300, 200)
    boards["PC"]["children"].append(node("INSTANCE", "DesignInstance", window))
    (config.parent / "figma-cache/KEY1/file.json").write_text(json.dumps(document(PC=[boards["PC"]])), encoding="utf-8")
    monkeypatch.setattr(ux_style.Pictures, "suggest", lambda self, names: "common/blue_btn_按钮.tcp" if "blue_btn_按钮 1" in names else "")
    monkeypatch.setattr(ux_style.Pictures, "download", lambda self, items: setattr(self, "core", type("C", (), {"close": lambda s: None})()))
    monkeypatch.setattr(ux_style.Pictures, "original", lambda self, item: image.new("RGBA", (50, 50), "red" if "奇怪" in item["name"] else "blue"))
    monkeypatch.setattr(p, "find", lambda *_: {})
    args = ["pictures", "--root", str(root), "--global-config", str(config), "--link", LINK, "--page", "PC", "--frame", window["id"]]
    assert p.main(args) == 0
    known, odd = output(capsys)["pictures"]
    assert known["resource"] == "common/blue_btn_按钮.tcp" and "file" not in known
    assert not odd["resource"] and image.open(odd["file"]).size == (50, 50)


def test_check_finds_text_that_shows_wrong_in_game(tmp_path, capsys):
    """编辑器截图看不出、游戏里才露出来的：没填文字的按钮、临时文本、互通端用宋体。"""
    path = prefab(tmp_path / "Mx.nxgui" / "Mx_UI.mhprefab", "HT")
    data = json.loads(path.read_bytes())
    label = data["mhxy_data"]["MainMap"]["RichLabelOldMap"]
    label.update(TextStyle=0, Font="宋体20")
    path.write_text(json.dumps(data), encoding="utf-8")
    assert p.main(["check", "--dir", str(path.parent)]) == 1
    problems = "\n".join(output(capsys)["problems"])
    assert "是临时文本" in problems and "宋体20" in problems and "新按钮" not in problems
    label.update(TextStyle=2, Font="华康圆体20", Type="Button")
    del label["Text"]
    path.write_text(json.dumps(data), encoding="utf-8")
    p.main(["check", "--dir", str(path.parent)])
    assert "新按钮" in "\n".join(output(capsys)["problems"])


def test_check_finds_pictures_that_do_not_follow_the_box(tmp_path, monkeypatch, capsys):
    root, folder = tmp_path / "mhimage", tmp_path / "Mx.nxgui"
    path = prefab(folder / "Mx_UI.mhprefab", "HT")
    pictures = folder / "_test_ht" / "wzife_ht"
    pictures.mkdir(parents=True)
    monkeypatch.setattr(ux_style, "RESOURCE_ROOT", str(tmp_path / "none"))
    for name, size in {"icon": (44, 46, 0, 0), "wide": (85, 37, 0, 0), "glow": (79, 40, 39, 31)}.items():
        (pictures / f"{name}.tcp").write_bytes(struct.pack("<2s7h", b"SP", 12, 1, 1, *size))
    (root / "share" / "ui_data").mkdir(parents=True)
    (root / "share" / "ui_data" / "infovstylegrid_share.py").write_text('x = {\n"wide": (23,25,0,0,0),\n}', encoding="utf-8")

    def problems(icon=(44, 46), scale=(2.23, 1.565), at=(74, 147)):
        data = json.loads(path.read_bytes())
        main = data["mhxy_data"]["MainMap"]
        main.update(ObjList=["ButtonIcon", "ButtonWide", "ButtonLost", "PanelGlow"],
                    ButtonIconMap={"Type": "Button", "Name": "Icon", "Text": "", "Filename": "icon.tcp", "X": 300, "Y": 0, "Width": icon[0], "Height": icon[1]},
                    ButtonWideMap={"Type": "Button", "Name": "Wide", "Text": "", "Filename": "wide.tcp", "X": 92, "Y": 160, "Width": 140, "Height": 37},
                    ButtonLostMap={"Type": "Button", "Name": "Lost", "Text": "", "Filename": "lost.tcp", "X": 0, "Y": 0, "Width": 9, "Height": 9},
                    PanelGlowMap={"Type": "ShadowPanel", "Name": "Glow", "X": at[0], "Y": at[1], "LocalScale": [*scale], "ObjList": ["AnimateRun"],
                                  "AnimateRunMap": {"Type": "Animate", "Name": "Run", "Filename": "glow.tcp", "X": 39, "Y": 31}})
        path.write_text(json.dumps(data), encoding="utf-8")
        p.main(["check", "--root", str(root), "--dir", str(folder)])
        result = output(capsys)
        assert result["notes"] == ["找不到图，没查尺寸：lost.tcp"]
        return [x for x in result["problems"] if "的框是" in x or "只盖住按钮" in x]

    assert problems() == []  # 有九宫的可以拉宽；光效放大后盖满
    assert "Icon 的框是 52×46，图是 44×46" in problems(icon=(52, 46))[0]
    assert "Glow/Run 只盖住按钮 Wide" in problems(scale=(1.4, 1), at=(80, 148))[0]
    p.main(["check", "--dir", str(folder)])
    assert "没查图片尺寸" in output(capsys)["notes"][0]


def drawn(path, width, height, kx=0, ky=0):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"SP" + struct.pack("<3h4h", 12, 1, 1, width, height, kx, ky))


def pictures(*controls):
    return {"ObjList": [c["Name"] for c in controls], **{c["Name"] + "Map": {"Type": "Image", "X": 0, "Y": 0, "Flag": 0, **c} for c in controls}}


def test_misdrawn_reports_seams_and_shifted_icons(tmp_path):
    folder, root = tmp_path / "M2026a.nxgui", tmp_path / "mhimage"
    base = folder / "_test_ht/wzife_ht/a"
    drawn(base / "bar.tcp", 94, 23)
    drawn(base / "slot.tcp", 56, 56)
    drawn(base / "icon.tcp", 33, 33, -11, -10)
    table = {"a/bar": [23, 27, 0, 0]}

    def run(*controls):
        return p.misdrawn(pictures(*controls), "HT", folder, root, table)
    bar = {"Name": "Bar", "Filename": "a/bar.tcp", "Width": 140, "Flag": 3}
    assert "图只有 23" in run({**bar, "Height": 28})[0]
    assert run({**bar, "Height": 24}) == [] and run({**bar, "Height": 28, "GridInfo": [5, 5, 5, 5, 0]}) == []
    table.clear()  # 表里没登记的有默认拉伸
    assert run({**bar, "Height": 28}) == []
    slot = {"Name": "Slot", "Filename": "a/slot.tcp", "X": 243, "Y": 34, "Width": 56, "Height": 56}
    icon = {"Name": "Icon", "Filename": "a/icon.tcp", "Width": 33, "Height": 33}
    assert "位置改成 244, 36" in run(slot, {**icon, "X": 254, "Y": 45})[0]
    assert run(slot, {**icon, "X": 246, "Y": 36}) == []
    drawn(base / "small.tcp", 33, 33, -4, -2)
    assert run(slot, {**icon, "Filename": "a/small.tcp", "X": 252, "Y": 44}) == []  # 框和偏移抵消了，画出来是居中的


def test_ready_made_points_at_existing_picture(tmp_path, monkeypatch):
    drawn(tmp_path / "_test_ht/wzife_ht/new/done.tcp", 81, 36)
    nodes = [("/A", None, [], {"Filename": "new/done.tcp"}), ("/B", None, [], {"Filename": "old/done.tcp"}), ("/C", None, [], {"Filename": "old/other.tcp"})]
    monkeypatch.setattr(p, "load", lambda path: ({}, ""))
    monkeypatch.setattr(p, "tree", lambda data: (nodes, []))
    note, = p.ready_made(tmp_path, [tmp_path / "x.mhprefab"])
    assert "/A" in note and "old/done.tcp" in note
