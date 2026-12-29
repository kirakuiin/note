import json
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ux_sync as s  # noqa: E402

URL, LINK = "https://h/x/_test", "svn://h/x/_test"


@pytest.fixture
def folder(tmp_path):
    one = tmp_path / "M1x.nxgui"
    (one / "_test_ht/wzife_ht/a").mkdir(parents=True)
    (one / "autoimage").mkdir()
    (one / "autoimage/t.png").write_bytes(b"x")
    (one / "M1x_Panel_A_UI.mhprefab").write_bytes(b'{"a":\r\n["wzife/a/p.tcp", "a/q.tcp"]}')
    (one / "_test_ht/wzife_ht/a/p.tcp").write_bytes(b"p")
    (one / "_test_ht/wzife_ht/a/q.tcp").write_bytes(b"q")
    (one / "_test_ht/wzife_ht/a/unused.tcp").write_bytes(b"u")
    return one


@pytest.fixture
def fake(monkeypatch):
    """假的服务器：server 是 _test 里的文件，status 是工程的 svn status。"""
    data = {"server": {}, "status": "", "documents": []}

    def svn(*args, **_):
        if args[0] == "cat":
            found = data["server"].get(args[1][len(URL) + 1:-1])
            return subprocess.CompletedProcess(args, found is None, found or b"", b"" if found is not None else data.get("error", b"svn: E200009: x"))
        return subprocess.CompletedProcess(args, 0, f"<status><target>{data['status']}</target></status>".encode(), b"" if data["status"] else b"svn: warning: W155010: x")

    monkeypatch.setattr(s, "svn", svn)
    monkeypatch.setattr(s.ux_editor, "call", lambda *a, **k: json.dumps(data["documents"]))
    return data


def entry(path, item, newer=False):
    return f'<entry path="{path}"><wc-status item="{item}"/>{"<repos-status item=" + chr(34) + "modified" + chr(34) + "/>" if newer else ""}</entry>'


def test_first_commit_lists_files_and_links_branch(folder, fake):
    got = s.prepare(folder, URL, "PC:me", "me@x", False)
    assert got["ok"] and not got["config_written"] and not (folder / s.CONFIG).exists()
    assert len(got["commit"]) == 4 and not any("autoimage" in n for n in got["commit"])
    got = s.prepare(folder, URL, "PC:me", "me@x", True)
    config = json.loads((folder / s.CONFIG).read_text(encoding="utf-8"))
    assert got["config_written"] and s.CONFIG in got["commit"]
    assert config["_test_svn"] == [LINK] and config["active_sync_project"] is True and config["active_sync_user"] == "PC:me"
    assert config["custom_sync_tcps"] == ["_test_ht/wzife_ht/a/p.tcp", "_test_ht/wzife_ht/a/q.tcp"]


def test_only_missing_pictures_are_added(folder, fake):
    fake["server"] = {"wzife_ht/a/p.tcp": b"p"}
    (folder / s.CONFIG).write_text(json.dumps({**s.DEFAULT, "_test_svn": [LINK], "notify_popos": ["a"], "py_svn": ["keep"]}), encoding="utf-8")
    fake["status"] = entry(".", "normal")
    got = s.prepare(folder, URL, "PC:me", None, True)
    assert got["config_changes"] == {"custom_sync_tcps": ["_test_ht/wzife_ht/a/q.tcp"], "active_sync_project": True, "active_sync_user": "PC:me"}
    assert got["commit"] == {s.CONFIG: "修改"}
    assert json.loads((folder / s.CONFIG).read_text(encoding="utf-8"))["py_svn"] == ["keep"]
    fake["server"]["wzife_ht/a/q.tcp"] = b"q"
    assert s.prepare(folder, URL, "PC:me", None, False)["config_changes"] == {}


def test_problems_block_writing(folder, fake):
    fake["status"] = entry(".", "normal") + entry("grid.txt", "none", True)
    fake["documents"] = [{"path": "M1x.nxgui/M1x_Panel_A_UI.mhprefab", "is_modified": True}]
    got = s.prepare(folder, URL, "PC:me", None, True)
    assert not got["ok"] and len(got["problems"]) == 2 and not (folder / s.CONFIG).exists()


def test_check_compares_with_server(folder, fake):
    fake["status"] = entry(".", "normal")
    fake["server"] = {"ui_ht/M1x_Panel_A_UI.mhprefab": b'{"a":\n["wzife/a/p.tcp", "a/q.tcp"]}', "wzife_ht/a/p.tcp": b"old"}
    got = s.check(folder, URL)
    assert got["problems"] == ["wzife_ht/a/p.tcp：和工程里的不一样", "wzife_ht/a/q.tcp：没同步过去"]
    fake["server"].update({"wzife_ht/a/p.tcp": b"p", "wzife_ht/a/q.tcp": b"q"})
    got = s.check(folder, URL)
    assert got["ok"] and "unused.tcp" in got["notes"][0]


def test_network_error_is_not_missing(folder, fake, monkeypatch):
    monkeypatch.setattr(s.time, "sleep", lambda _: None)
    fake["error"] = b"svn: E170013: Unable to connect"
    with pytest.raises(s.ux.UxError):
        s.check(folder, URL)


def ui(*controls, **states):
    """最外层挂几个控件的界面；控件写成 (类型, 名字, 字段, 子控件...)。"""
    def one(kind, name, fields, *children):
        return {"Type": kind, "Name": name, **fields, "ObjList": [c[0] + c[1] for c in children], **{f"{c[0]}{c[1]}Map": one(*c) for c in children}}
    return {"objects": [], "mhxy_data": {"MainMap": {**one("Dialog", "D", {}, *controls), "Status3": states}}}


def test_update_reports_click_moved_to_another_control():
    old = ui(("Panel", "Art", {}, ("Image", "Title", {"Msg": 1}), ("Image", "Icon", {})))
    new = ui(("Panel", "Art", {}, ("Image", "Title", {}), ("Image", "Icon", {"Msg": 1, "X": 9})))
    problems, notes = s.compare(old, new, ["BindTips(self.palArt.imgTitle)"])
    assert problems == ["palArt.imgTitle 的点击（Msg）从 1 变成 0"] and notes == ["palArt.imgIcon 的点击（Msg）从 0 变成 1"]
    assert s.compare(old, old, []) == ([], [])


def test_update_reports_moved_removed_and_states():
    old = ui(("Panel", "A", {}, ("Button", "Go", {}), ("Button", "Old", {})), base={"Image|Done": {"Hided": 0}}, Wait={}, Gone={})
    new = ui(("Panel", "A", {}, ("Button", "New", {})), ("Panel", "B", {}, ("Button", "Go", {"Hided": 1})), base={"Image|Done": {"Hided": 1}}, Wait={})
    problems, _ = s.compare(old, new, ['self.palA.btnGo; self.palA.btnOld; self.status("Wait"); self.status("Gone")'])
    assert problems == ["palA.btnGo 挪到了 palB.btnGo", "palA.btnOld 没了（删除或改名）", "palB.btnGo 的隐藏（Hided）从 0 变成 1",
                        "最外层 的状态 Wait 里，Image|Done 从显示变成隐藏", "最外层 的状态 Gone 没了"]


def test_update_judges_visibility_by_states():
    def one(hided, **states):
        return ui(("Image", "Done", {"Hided": hided}), base={"Image|Done": {"Hided": hided}}, **states)
    old, new = one(0, Wait={"Image|Done": {"Hided": 1}}), one(1, Wait={})
    problems, notes = s.compare(old, new, ['self.imgDone; self.status("Wait")'])
    assert problems == [] and "状态 base" in notes[0]  # 代码会切状态，切完和原来一样
    assert "状态 base" in s.compare(old, new, ["self.imgDone.set_text(1)"])[0][0]  # 代码不切状态，看到的就是默认值


def test_update_stops_when_both_sides_changed(folder, fake, monkeypatch):
    fake["status"] = entry("M1x_Panel_A_UI.mhprefab", "modified", True)
    monkeypatch.setattr(s, "svn_ok", lambda *a, **k: pytest.fail("不该拉取"))
    with pytest.raises(s.ux.UxError, match="本地也改了"):
        s.update(folder, folder)


def test_update_reports_root_and_removed_state_override():
    old, new = ui(("Image", "A", {})), ui(("Image", "A", {}))
    old["mhxy_data"]["MainMap"]["CloseBtn"] = 1
    problems, _ = s.compare(old, new, ["self.imgA"])
    assert len(problems) == 1 and "关闭按钮" in problems[0]  # 最外层没有名字，也要报
    old, new = (ui(("Image", "Done", {"Hided": 1}), Wait=one) for one in ({"Image|Done": {"Hided": 0}}, {}))
    problems, _ = s.compare(old, new, ['self.imgDone; self.status("Wait")'])
    assert len(problems) == 1 and "从显示变成隐藏" in problems[0]  # 状态里不写了，就看控件自己的


def test_pull_checks_unsaved_and_conflicts(folder, fake, monkeypatch):
    said = {"text": b"Updating '.':\r\nU    a.mhprefab\r\nUpdated to revision 2.\r\n"}
    monkeypatch.setattr(s, "svn_ok", lambda *a, **k: said["text"])
    s.pull(folder)
    for line in (b"C    a.mhprefab", b"   C b.mhprefab"):
        said["text"] = line + b"\r\n"
        with pytest.raises(s.ux.UxError, match="冲突.*mhprefab"):
            s.pull(folder)
    fake["documents"] = [{"path": "OtherM1x.nxgui/a.mhprefab", "is_modified": True}, {"path": "M1x.nxgui/M1x_Panel_A_UI.mhprefab", "is_modified": True}]
    monkeypatch.setattr(s, "svn_ok", lambda *a, **k: pytest.fail("不该拉取"))
    with pytest.raises(s.ux.UxError, match="没保存") as error:
        s.pull(folder)
    assert "/a.mhprefab" not in str(error.value)
