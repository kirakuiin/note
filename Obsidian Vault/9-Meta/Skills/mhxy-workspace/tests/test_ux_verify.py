"""ux_verify：三步结果的汇总；以及样式比对里拼窗口、规则、整体偏移这几处。"""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import pytest
import ux_prefab as p
import ux_split as ux
import ux_style as s
import ux_verify as v
from test_ux_split import LINK, node, project  # noqa: F401
from test_ux_style import box, color, control, picture, setup, words  # noqa: F401


def test_summary_separates_known_gaps():
    checked = {"problems": [], "files": 2, "notes": []}
    shot = {"errors": [], "missing": ["a.tcp", "b.tcp"], "waiting": False}
    styled = {"open": 0, "report": "r", "warnings": []}
    report = v.summary(checked, {"shots": {"Shop": shot}}, styled, {"a.tcp": "等美术"})
    assert report["problems"] == ["Shop 缺图：b.tcp"] and report["known"] == {"a.tcp": "等美术"} and not report["ok"]
    assert v.summary(checked, {"shots": {"Shop": {**shot, "missing": ["a.tcp"]}}}, styled, {"a.tcp": "等美术"})["ok"]
    assert not v.summary(checked, {"error": "没开", "shots": {}}, styled, {})["ok"]
    assert "3 条" in v.summary(checked, {"shots": {}}, {**styled, "open": 3}, {})["problems"][0]


def test_crowded_text():
    def label(name, x, y, text, **extra):
        return control("RichLabel", name, x, y, 80, 16, Text=text, Font="华康圆体16", **extra)

    def look(*children):
        return p.crowded(control("Dialog", "Main", 0, 0, 200, 100, children=list(children)))
    assert look(label("A", 10, 10, "气血"), label("B", 10, 40, "魔法")) == []
    assert "压在一起" in look(label("A", 10, 10, "气血"), label("B", 14, 12, "魔法"))[0]
    assert look(label("A", 10, 10, "气血"), label("B", 14, 12, "魔法", Hided=1)) == []
    assert look(label("A", 10, 10, "气血"), label("B", 11, 11, "气血")) == []  # 描边
    assert look(label("A", 10, 10, "气血"), label("B", 50, 10, "魔法")) == []  # 控件相交但字没碰到
    assert "超出窗口" in look(label("A", 190, 10, "气血"))[0]


def test_rules_apply_by_condition_and_report_unused():
    found = [{"id": "S1", "kind": "资源不同", "name": "Component 12", "draft": "", "actual": "", "where": "A"},
             {"id": "S2", "kind": "资源不同", "name": "红按钮", "draft": "", "actual": "", "where": "B"}]
    rules = [{"name": "Component", "result": "不是问题", "note": "代码填"}, {"prefab": "别的", "result": "不是问题", "note": "无"}]
    decisions, unused = s.settled_by_rules({"rules": rules, "decisions": {}}, [{"prefab": "Shop", "found": found}])
    assert list(decisions) == ["S1"] and len(unused) == 1 and "别的" in unused[0]
    with pytest.raises(ux.UxError):
        s.settled_by_rules({"rules": [{"result": "不是问题", "note": "没写条件"}]}, [])
    with pytest.raises(ux.UxError):  # 空条件会盖住所有差异
        s.settled_by_rules({"rules": [{"prefab": "Shop", "name": "", "result": "不是问题", "note": "空条件"}]}, [])


def test_scaled_button_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(p, "picture", lambda *a: (51, 51, 0, 0))
    main = control("Panel", "Main", 0, 0, 99, 99, children=[control("Button", "Close", 0, 0, 51, 51, Filename="a.tcp", LocalScale=[0.7, 0.7])])
    assert "缩放" in p.misfits(main, "HT", tmp_path, tmp_path, {})[0][0]


def test_window_frame_including_close_button_is_shifted():
    window = box(node("FRAME", "弹窗"), 0, 0, 312, 212)
    texts = [{"kind": "text", "text": t, "rect": (20, 30 + 30 * i, 30, 14), "names": []} for i, t in enumerate(["气血", "魔法", "攻击", "防御"])]
    controls = [{"path": t["text"], "type": "RichLabel", "hidden": False, "labels": [(t["text"], None)], "images": [], "pitches": [],
                 "rect": (20, t["rect"][1] - 12, 30, 14)} for t in texts]
    moved, draft = s.settle(window, texts, controls, (312, 200))
    assert draft[0]["rect"][1] == 18 and moved["absoluteBoundingBox"]["height"] == 200
    same, untouched = s.settle(window, texts[:3], controls[:3], (312, 200))  # 证据不够不动
    assert untouched[0]["rect"][1] == 30 and same is window


def test_missing_progress_picture_is_collected():
    bar = control("Progress", "Exp", 0, 0, 9, 9, FrontImg="a\\bar.tcp")
    main = control("Panel", "Main", 0, 0, 9, 9, children=[bar, control("Image", "Bg", 0, 0, 9, 9, Filename="b.tcp")])
    assert list(v.ux_preview.images(main)) == ["a/bar.tcp", "b.tcp"]


def test_layout_name_and_hide_show(setup, tmp_path, capsys):  # noqa: F811
    controls, pairs, decisions, run, folder, window = setup
    ui = tmp_path / "2026shop.nxgui"
    ui.mkdir()

    def write(name, *children, **extra):
        main = control("Panel", "Main", 0, 0, 300, 200, children=list(children))
        (ui / f"2026shop_{name}_UI.mhprefab").write_text(json.dumps({"mhxy_data": {"MainMap": main}}, ensure_ascii=False), encoding="utf-8")
    write("Dialog_Shop", controls["button"], controls["list"])
    write("Panel_Info", {**controls["note"], "Y": 10}, {**controls["level"], "Y": 10})
    run()
    capsys.readouterr()
    layout = {"商店": {"ui": "Dialog_Shop", "mount": [{"ui": "Panel_Info", "x": 0, "y": 10}]}}
    (folder / "组合-PC.json").write_text(json.dumps(layout, ensure_ascii=False), encoding="utf-8")
    (folder / "样式-PC.json").write_text(json.dumps({"dir": str(ui), "pairs": [{"board": pairs[0]["board"], "ui": "商店"}]}, ensure_ascii=False), encoding="utf-8")
    values = {n: c.cell_contents for n, c in zip(run.__code__.co_freevars, run.__closure__)}
    assert s.main(["--root", str(values["root"]), "--global-config", str(values["config"]), "--link", LINK]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["prefabs"]["商店"]["matched"] == result["prefabs"]["商店"]["items"]


def test_lists_every_page_never_compared(tmp_path):
    def write(name, *children):
        main = control("Panel", "Main", 0, 0, 9, 9, children=list(children))
        (tmp_path / f"2026shop_{name}_UI.mhprefab").write_text(json.dumps({"objects": [], "mhxy_data": {"MainMap": main}}), encoding="utf-8")
    tab = [control("Panel", n, 0, 0, 90, 90, children=[], Hided=h) for n, h in (("One", 0), ("Two", 1))]
    write("Dialog_A", *tab, control("Panel", "Row", 0, 95, 50, 20, children=[], Status3={"base": {}, "Done": {}}))
    write("Panel_B")
    write("Panel_C")
    layout = {"组合": {"ui": "Dialog_A", "mount": [{"ui": "Panel_B"}]}}

    def look(looked=None, data=True, **pair):
        done = [{"pair": {"board": "1", "ui": "组合", **pair}, "board": "商店-主界面", "data": data, "shown": ""}]
        return v.coverage(tmp_path, {"looked": looked or {}}, layout, done)
    assert look() == (["Dialog_A@palTwo", "Dialog_A#PanelRow", "Panel_C"], [])
    assert look(status=["Done"])[0] == ["Dialog_A@palTwo", "Panel_C"]
    assert look(data=False)[0][0] == "组合·主界面"
    assert look({"Panel_C": "稿子没画", "Dialog_A#PanelRow": "看过", "旧界面": "看过"}) == (["Dialog_A@palTwo"], ["旧界面"])
    with pytest.raises(ux.UxError):
        look({"Panel_C": " "})


def test_missing_highlight_is_reported():
    def look(value):
        labels = [s.label({"Type": "RichLabel", "Text": value})]
        item = {"kind": "text", "text": "先点金柳露", "rect": (0, 0, 80, 16), "colors": ["#FFFFFF", "#50F810"], "size": 16, "names": []}
        shown = {"path": "Desc", "type": "RichLabel", "hidden": False, "labels": labels, "images": [], "files": [], "pitches": [], "font": None, "rect": (0, 0, 80, 16)}
        return [f["kind"] for f in s.differences("Tips", {"Width": 80, "Height": 16}, [item], [shown])[0]]
    assert look("先点金柳露") == ["文字颜色不同"]
    assert look("先点#c50F810金柳露#n") == []


def test_first_run_drafts_pairs_and_never_passes(setup, tmp_path, monkeypatch, capsys):  # noqa: F811
    controls, pairs, _, run, folder, _ = setup
    ui = tmp_path / "2026shop.nxgui"
    ui.mkdir()

    def write(name, *children):
        main = control("Panel", "Main", 0, 0, 300, 200, children=list(children))
        (ui / f"2026shop_{name}_UI.mhprefab").write_text(json.dumps({"objects": [], "mhxy_data": {"MainMap": main}}, ensure_ascii=False), encoding="utf-8")
    write("Dialog_Shop", controls["button"], controls["list"], {**controls["note"], "Text": "说明文字"}, {**controls["level"], "Text": "174级"})
    write("Panel_Other", control("RichLabel", "A", 0, 0, 60, 14, Text="毫不相干"))
    run()
    (folder / "样式-PC.json").unlink()
    values = {n: c.cell_contents for n, c in zip(run.__code__.co_freevars, run.__closure__)}
    monkeypatch.setattr(p, "check", lambda *a, **k: {"problems": [], "files": 2, "notes": []})
    monkeypatch.setattr(v.ux_preview, "shots", lambda *a, **k: {"shots": {}})
    args = ["--root", str(values["root"]), "--global-config", str(values["config"]), "--link", LINK, "--page", "PC"]

    def go(*more):
        capsys.readouterr()
        v.main([*args, *more])
        return json.loads(capsys.readouterr().out)
    assert "九宫表" in go("--dir", str(ui))["error"]  # 项目不完整时不出一堆误报
    assert not (folder / "样式-PC.json").exists()
    monkeypatch.setattr(p, "grids", lambda *a: {"a": [1, 1, 1, 1]})
    first = go("--dir", str(ui))
    assert first["drafted"] == {"pairs": [f"Dialog_Shop → {pairs[0]['board']}"], "missing": ["Panel_Other"]}
    assert not first["ok"] and "初稿" in first["problems"][0]
    again = go()  # 没人核对过，重跑也不算通过
    assert again["drafted"] == first["drafted"] and not again["ok"]
    source = folder / "样式-PC.json"
    config = json.loads(source.read_text(encoding="utf-8"))
    del config["drafted"]
    source.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
    done = go()
    assert "drafted" not in done and not any("初稿" in t for t in done["problems"])
    source.unlink()
    assert "--dir" in go()["error"]


def test_unfinished_checks_are_problems():
    checked = {"problems": [], "files": 1, "notes": []}
    styled = {"open": 0, "report": "r", "warnings": [], "waiting": ["Shop 标题：等策划"], "unsure": "稿子原图没取全（HTTP 401）"}
    got = v.summary(checked, {"shots": {}}, styled, {})
    assert not got["ok"] and "待确认" in got["problems"][0] and "只比了名字" in got["problems"][1]
    got = v.summary(checked, {"shots": {}}, {**styled, "waiting": []}, {"稿子原图": "没有权限"})
    assert got["ok"] and got["known"] == {"稿子原图": "没有权限"}


def test_mobile_page_must_say_which_code_to_check(tmp_path):
    assert v.code_check({}, tmp_path, "PC") == ([], {}, [])
    for code in ({}, {"files": ["a.py"]}):  # 缺 pc 也说清楚，不抛 KeyError
        assert "code" in v.code_check({"code": code}, tmp_path, "HT")[0][0]
    assert "没有界面代码" in v.code_check({"code": {"skip": "没有界面代码"}}, tmp_path, "HT")[2][0]


def test_rule_without_control_does_not_apply():
    found = [{"id": f"S{i}", "kind": "位置或尺寸不同", "name": f"图{i}", "draft": "", "actual": "", "where": "A"} for i in range(7)]
    rule = {"prefab": "Shop", "kind": "位置", "result": "不是问题", "note": "x"}
    decisions, told = s.settled_by_rules({"rules": [rule]}, [{"prefab": "Shop", "found": found}])
    assert decisions == {} and "太宽" in told[0] and "7 处" in told[0]
    decisions, told = s.settled_by_rules({"rules": [{**rule, "name": "图"}]}, [{"prefab": "Shop", "found": found}])
    assert len(decisions) == 7 and "7 处、1 个界面" in told[0]


def test_wide_rule_is_told_with_the_open_differences():
    styled = {"open": 7, "report": "r", "warnings": [f"{s.WIDE}，没有生效：X", "别的"]}
    result = v.summary({"problems": [], "files": 1, "notes": []}, {}, styled, {})
    assert len(result["problems"]) == 1 and "7 条" in result["problems"][0] and s.WIDE in result["problems"][0] and result["notes"] == ["别的"]
