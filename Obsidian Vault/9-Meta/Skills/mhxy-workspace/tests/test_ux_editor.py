"""ux_editor：只测不需要编辑器的部分，认来源格式、参数检查、弹窗选哪个按钮。"""
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ux_editor as e
import ux_split as ux

OLD = "MainMap = {'Name': 'Shop', 'ObjList': ['PanelA']}\nPanelAMap = {'Name': 'A', 'ObjList': ['ButtonB']}\nButtonBMap = {'Name': 'B'}\n"


@pytest.fixture(scope="module")
def answer():
    space = {}
    exec(e.INSIDE % json.dumps({"state": "", "jobs": [], "seconds": 1}), space)
    return space["answer"]


@pytest.mark.parametrize("labels, chosen", [
    (["知道了"], 0), (["确定"], 0), (["是", "否"], 1), (["&Yes", "&No"], 1), (["Save", "Discard", "Cancel"], 2),
    (["全改成NImage保存", "不改继续保存"], 1), (["改名并保存", "直接保存", "不再提醒"], 1), (["继续同步", "提交Diff", "取消"], 2),
    (["30分钟后再提示", "删除冗余资源"], 0), (["确定", "取消"], 1), (["删除", "覆盖"], None), ([], None),
])
def test_answer_never_overwrites_or_deletes(answer, labels, chosen):
    assert answer(labels) == chosen


def test_external_change_reopens_unless_unsaved(answer):
    text, labels = "工程文件被改变 梦幻工程文件被外部更改:<br>A.mhprefab", ["重新打开并应用外部更改", "忽略"]
    assert answer(labels, text) == 0
    assert answer(["全部重新打开并应用外部更改", "全部忽略"], text) == 0
    assert answer(labels, text, ["B.mhprefab"]) == 0
    assert answer(labels, text, ["A.mhprefab"]) == 1


def test_discard_only_for_named_files(answer):
    labels, text = ["Save", "Discard", "Cancel"], "文件已修改，是否保存？\nx.nxgui/A.mhprefab"
    assert answer(labels, text) == 2
    assert answer(labels, text, (), ["B.mhprefab"]) == 2
    assert answer(labels, text, (), ["A.mhprefab"]) == 1
    assert answer(["Save", "Cancel"], text, (), ["A.mhprefab"]) == 1  # 没有不保存的选项就取消


def test_save_refuses_unsaved_and_works_without_editor(tmp_path, monkeypatch):
    path = tmp_path / "A.mhprefab"
    path.write_bytes(b"old")
    listed = [{"path": f"{tmp_path.name}/A.mhprefab", "is_modified": True}]
    monkeypatch.setattr(e, "call", lambda *a, **k: json.dumps(listed))
    with pytest.raises(ux.UxError, match="没保存"):
        e.save({path: b"new"})
    assert path.read_bytes() == b"old"
    listed.clear()
    assert e.save({path: b"new"}) == [] and path.read_bytes() == b"new"

    def closed(*a, **k):
        raise ux.UxError("连不上界面编辑器")
    monkeypatch.setattr(e, "call", closed)
    assert e.save({path: b"newer"}) == [] and path.read_bytes() == b"newer"


def test_editor_open_but_service_down_never_writes(tmp_path, monkeypatch):
    def refused(*a, **k):
        raise e.urllib.error.URLError("refused")
    monkeypatch.setattr(e.urllib.request, "urlopen", refused)
    path = tmp_path / "a.mhprefab"
    monkeypatch.setattr(e, "running", lambda: True)
    with pytest.raises(ux.UxError, match="MCP 服务断了"):
        e.save({path: b"1"})
    assert not path.exists()
    monkeypatch.setattr(e, "running", lambda: False)
    assert e.save({path: b"1"}) == [] and path.read_bytes() == b"1"


def test_working_document_is_opened_first(monkeypatch):
    class Quiet:
        def __init__(self, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def read(self): return {"popups": [], "blocked": None}
    used = []

    def call(tool, *a, **k):
        used.append(tool)
        return json.dumps([{"path": "M.nxgui/open.mhprefab"}]) if tool == "document.list" else "{}"
    monkeypatch.setattr(e, "Session", Quiet)
    monkeypatch.setattr(e, "call", call)
    for name, opens in (("P:/x/M.nxgui/open.mhprefab", False), ("open.mhprefab", False), ("P:/x/M.nxgui/reopen.mhprefab", True)):
        used.clear()
        e.guarded("document.set_working_document", 5, identifier=name)
        assert ("document.open_mhprefab" in used) is opens and used[-1] == "document.set_working_document"


def test_old_py_is_nested(tmp_path):
    source = tmp_path / "Shop.py"
    source.write_text(OLD, encoding="utf-8")
    main = e.nest(source)["MainMap"]
    assert main["PanelAMap"]["ButtonBMap"]["Name"] == "B"
    source.write_text("MainMap = {'ObjList': ['PanelA']}\n", encoding="utf-8")
    with pytest.raises(ux.UxError, match="没有控件 PanelA"):
        e.nest(source)


def test_prepare_recognises_formats(tmp_path):
    out, target = tmp_path / "out", tmp_path / "M2026a.nxgui" / "M2026a_Shop_UI.mhprefab"
    for name in ("out", "json", "game_py_ui"):
        (tmp_path / name).mkdir()
    (tmp_path / "game_py_ui" / "Shop.py").write_text(OLD, encoding="utf-8")
    oldest = tmp_path / "json" / "Shop.json"
    oldest.write_text("[]", encoding="utf-8")
    job = e.prepare(oldest, target, "HT", out)
    assert job["kind"] == "map" and "PanelAMap" in json.loads(Path(job["source"]).read_text(encoding="utf-8"))["MainMap"]
    lonely = tmp_path / "json" / "Other.json"
    lonely.write_text("[]", encoding="utf-8")
    with pytest.raises(ux.UxError, match="同名的 .py"):
        e.prepare(lonely, target, "HT", out)
    lonely.write_text('{"Content": {}}', encoding="utf-8")
    assert e.prepare(lonely, target, "HT", out)["kind"] == "json"
    pc = tmp_path / "Shop.mhprefab"
    pc.write_text(json.dumps({"objects": [], "mhxy_data": {"ResourceMode": "PC", "MainMap": {}}}), encoding="utf-8")
    assert e.prepare(pc, target, "HT", out)["kind"] == "pc"
    with pytest.raises(ux.UxError, match="不用转换"):
        e.prepare(pc, target, "PC", out)


def test_convert_checks_before_touching_editor(tmp_path, monkeypatch):
    monkeypatch.setattr(e, "call", lambda *a, **k: pytest.fail("不该连编辑器"))
    with pytest.raises(ux.UxError, match="不存在"):
        e.convert(["a.py=M2026a_UI"], tmp_path / "none", "HT", 1)
    with pytest.raises(ux.UxError, match="来源文件=新文件名"):
        e.convert(["a.py"], tmp_path, "HT", 1)
    with pytest.raises(ux.UxError, match="以 M 加年份"):
        e.convert(["a.py=2026a_UI"], tmp_path, "HT", 1)
    (tmp_path / "M2026a_UI.mhprefab").write_text("", encoding="utf-8")
    with pytest.raises(ux.UxError, match="不覆盖"):
        e.convert(["a.py=M2026a_UI"], tmp_path, "HT", 1)


def test_bare_image_names_get_full_path(tmp_path):
    folder, styles = tmp_path / "ui" / "game_py_ui", tmp_path / "ht" / "wzife" / "vstyle"
    folder.mkdir(parents=True)
    for name in ("image3/底.png", "button/钮0000.png", "a/重.png", "b/重.png"):
        (styles / name).parent.mkdir(parents=True, exist_ok=True)
        (styles / name).write_bytes(b"")
    source, missing = folder / "Shop.py", []
    images = {"A": "底", "B": "钮", "C": "重", "D": "x/y.tcp"}
    source.write_text("MainMap = {'Filename': 'normal_m2', 'ObjList': ['A', 'B', 'C', 'D']}\n" + "".join(f"{k}Map = {{'Filename': '{v}'}}\n" for k, v in images.items()), encoding="utf-8")
    main = e.nest(source, "HT", missing)["MainMap"]
    assert [main[f"{k}Map"]["Filename"] for k in "ABCD"] == ["vstyle/image3/底.tcp", "vstyle/button/钮.tcp", "重", "x/y.tcp"]
    assert main["Filename"] == "normal_m2" and missing == ["Shop/C：重"]


def test_save_stops_when_file_changed_since_read(tmp_path, monkeypatch):
    monkeypatch.setattr(e, "documents", lambda: None)
    path = tmp_path / "A.mhprefab"
    path.write_bytes(json.dumps({"objects": [], "mhxy_data": {"MainMap": {}}}).encode())
    data, text = e.prefab.load(path)
    path.write_bytes(text.encode() + b" ")  # 读完以后别人改了
    with pytest.raises(ux.UxError, match="别人改过"):
        e.save({path: b"mine"})
    assert path.read_bytes().endswith(b" ")
    e.prefab.load(path)
    e.save({path: b"one"})
    e.save({path: b"two"})  # 自己连着写不算
    assert path.read_bytes() == b"two"


def test_unknown_editor_state_reopens_only_when_checked_before():
    def answer_with(**more):
        space = {}
        exec(e.INSIDE % json.dumps({"state": "", "jobs": [], "seconds": 1, **more}), space)
        return space["unsaved"]()  # 测试环境里没有编辑器模块，等于查不到
    assert answer_with() == [""] and answer_with(clean=True) == []
