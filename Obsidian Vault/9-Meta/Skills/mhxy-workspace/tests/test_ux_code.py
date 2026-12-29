"""ux_code：界面代码用到的控件互通端有没有；ux_testfiles：真机测试文件的拷入和清理。"""
import json
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import pytest
import ux_code as c
import ux_split as ux
import ux_testfiles as t
import ux_verify as v


def ctl(kind, name, *children, **extra):
    data = {"Type": kind, "Name": name, "ObjList": [], **extra}
    for child in children:
        key = child["Type"] + child["Name"]
        data["ObjList"].append(key)
        data[key + "Map"] = child
    return data


def save(folder, name, *children):
    folder.mkdir(exist_ok=True)
    data = {"objects": [], "mhxy_data": {"MainMap": ctl("Dialog", "Main", *children)}}
    (folder / f"{name}.mhprefab").write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture
def look(tmp_path):
    pc, ht = tmp_path / "x.nxgui", tmp_path / "Mx.nxgui"
    page = ctl("Panel", "Page", ctl("Image", "Slot0"), ctl("Image", "Slot1"))
    save(pc, "x_Shop_UI", ctl("Image", "Back"), ctl("ScrollPanel", "List", ctl("Panel", "ITEM", ctl("Image", "Mark"))),
         ctl("RichLabel", "Title0"), ctl("RichLabel", "Title1"), page)
    save(ht, "Mx_Shop_UI", ctl("ScrollPanelMobile", "List", ctl("Panel", "ITEM")), ctl("Image", "Title0"), ctl("Image", "Title1"),
         ctl("Panel", "Page"), ctl("Image", "Slot0"), ctl("Image", "Slot1"))
    save(ht, "Mx_Only_UI", ctl("Progress", "Exp"))

    def run(body, head="class Shop:\n\tUiFileName = 'x_Shop_UI.mhprefab'\n"):
        code = tmp_path / "shop.py"
        code.write_text("import utils\nMOBILE = utils.is_mobile_platform()\n" + head + "".join(f"\t{line}\n" for line in body.split("\n")), encoding="utf-8")
        return c.check(pc, ht, [code])["problems"]
    return run


def test_reports_missing_renamed_and_moved(look):
    found = look("def init(self):\n\tself.imgBack.hide(1)\n\tself.srlpalList.x = 1\n\tpage = self.palPage\n\tpage.imgSlot0.hide(1)\n"
                 "\tfor i in range(2):\n\t\tgetattr(self.ctrl, 'rblTitle%d' % i).hide(1)")
    assert len(found) == 3
    assert "imgBack，互通端没有（第 6 行）" in found[0]
    assert "palPage.imgSlot0，互通端在 最外层" in found[1]
    assert "rblTitle*，互通端叫 imgTitle0、imgTitle1" in found[2]


def test_decorator_and_nested_item(look):
    assert "imgBack" in look("@uisln.on('imgBack')\ndef click(self, *args):\n\tpass")[0]
    assert "ITEM 用到 imgMark" in look("class ITEM:\n\tdef reset(self):\n\t\tself.imgMark.hide(0)")[0]


@pytest.mark.parametrize("body", [
    "if not MOBILE:\n\t\tself.imgBack.hide(1)",
    "if MOBILE:\n\t\treturn\n\tself.imgBack.hide(1)",
    "x = 1 if utils.is_mobile_platform() else self.imgBack",
    "if not MOBILE and self.imgBack.get_hide():\n\t\tpass",
    "if hasattr(self, 'imgBack'):\n\t\tself.imgBack.hide(1)",
    "getattr(self, 'imgBack', None)",
    "getattr(self, ('imgTitle%d' if MOBILE else 'rblTitle%d') % 1)",
])
def test_pc_only_and_guarded_use_is_fine(look, body):
    assert look(f"def init(self):\n\t{body}") == []


def test_mobile_branch_is_checked(look):
    assert "imgBack" in look("def init(self):\n\tif MOBILE:\n\t\tself.imgBack.hide(1)")[0]
    assert "imgNope，互通端界面没有" in look("def init(self):\n\tif MOBILE:\n\t\tself.imgNope.hide(1)")[0]
    assert look("def init(self):\n\tif MOBILE:\n\t\tself.imgNope = make()\n\t\tself.imgNope.hide(1)") == []


def test_mobile_only_class_and_explicit_file(look):
    only = "class Only:\n\tUiFileName = 'Mx_Only_UI.mhprefab'\n"
    assert look("def init(self):\n\tself.progExp.imgBck.hide(1)", only) == []
    assert "imgGone" in look("def init(self):\n\tself.imgGone.hide(1)", only)[0]
    shop = "class Shop:\n\tUiFileName = 'x_Shop_UI.mhprefab'\n"
    assert "加载成 PC" in look("def make(self):\n\treturn Shop(Shop.UiFileName, self)", shop)[0]
    assert look("def make(self):\n\treturn Only(Only.UiFileName, self)", only) == []


@pytest.mark.parametrize("body", [
    "self.imgTitle0.msg_mouse_buttonup += self.click",
    "tips.BindTips(self.imgTitle0, 'x')",
    "page = self.ctrl\n\tpage.imgTitle0.msg_mouse_enter += self.click",
])
def test_image_without_message_id(look, tmp_path, body):
    code = f"def init(self):\n\tif not MOBILE:\n\t\treturn\n\t{body}"
    assert "Msg 是 0" in look(code)[0]
    save(tmp_path / "Mx.nxgui", "Mx_Shop_UI", ctl("Image", "Title0", Msg=1))
    assert look(code) == []


def test_wrong_code_file_is_an_error(look):
    with pytest.raises(ux.UxError):
        look("def init(self):\n\tpass", "class Other:\n")


def test_verify_known_controls(tmp_path, monkeypatch):
    monkeypatch.setattr(c, "check", lambda *a: {"problems": ["a.py Shop 用到 imgBack，互通端没有", "a.py Shop 用到 imgBack2，互通端没有"]})
    config = {"dir": "d", "code": {"pc": "p", "files": ["a.py"], "known": {"Shop imgBack": "只有 PC 走到"}}}
    problems, known, _ = v.code_check(config, tmp_path, "HT")
    assert problems == ["a.py Shop 用到 imgBack2，互通端没有"] and list(known.values()) == ["只有 PC 走到"]
    assert v.code_check({}, tmp_path, "HT")[0] and v.code_check({}, tmp_path, "PC") == ([], {}, [])


# ---------- ux_testfiles ----------

@pytest.fixture
def files(tmp_path, monkeypatch):
    root, project = tmp_path / "code", tmp_path / "Mx.nxgui"
    (tmp_path / "_test" / "ui_ht").mkdir(parents=True)
    root.mkdir()
    save(project, "Mx_Shop_UI", ctl("Panel", "Sub", UIName="Mx.nxgui/Mx_Sub_UI.mhprefab"))
    save(project, "Mx_Sub_UI")
    save(project, "Mx_Other_UI")
    art = project / "_test_ht" / "wzife_ht" / "new"
    art.mkdir(parents=True)
    (art / "a.tcp").write_bytes(b"a")
    monkeypatch.setattr(t.workspace, "paths", lambda *a: (root, root / "personal", None))
    monkeypatch.setattr(t.workspace, "require_initialized", lambda *a: None)
    monkeypatch.setattr(t, "versioned", lambda *a: set())
    (root / "personal").mkdir()

    def run(action, owner="A", *only):
        return t.run(t.argparse.Namespace(action=action, root=root, global_config="", owner=owner, dir=str(project), only=list(only)))
    return run, tmp_path / "_test", project


def left(test):
    return sorted(p.relative_to(test).as_posix() for p in test.rglob("*") if p.is_file())


def test_put_and_clean_leave_nothing(files):
    run, test, _ = files
    assert run("put", "A", "Shop")["ok"]
    assert left(test) == ["ui_ht/Mx_Shop_UI.mhprefab", "ui_ht/Mx_Sub_UI.mhprefab", "wzife_ht/new/a.tcp"]
    assert run("clean")["ok"] and left(test) == []
    assert (test / "ui_ht").is_dir() and not (test / "wzife_ht").exists()  # 原来就有的目录留着


def test_shared_files_go_with_the_last_owner(files):
    run, test, _ = files
    run("put", "A", "Shop")
    assert "wzife_ht/new/a.tcp" in run("put", "B", "Other")["shared"]
    assert run("clean", "A")["still_used"] == 1
    assert left(test) == ["ui_ht/Mx_Other_UI.mhprefab", "wzife_ht/new/a.tcp"]
    run("clean", "B")
    assert left(test) == []


def test_never_touches_what_others_put_or_changed(files):
    run, test, project = files
    (test / "ui_ht" / "Mx_Sub_UI.mhprefab").write_bytes(b"theirs")
    result = run("put", "A", "Shop")
    assert not result["ok"] and "没覆盖" in result["kept"][0]
    save(project, "Mx_Shop_UI", ctl("Image", "New"))
    assert run("put", "A", "Shop")["copied"] == ["ui_ht/Mx_Shop_UI.mhprefab"]  # 工程改了，再拷一次就更新
    (test / "ui_ht" / "Mx_Shop_UI.mhprefab").write_bytes(b"edited")
    assert "被改过" in run("clean")["kept"][0]
    assert left(test) == ["ui_ht/Mx_Shop_UI.mhprefab", "ui_ht/Mx_Sub_UI.mhprefab"]


def test_same_file_already_there_is_not_ours(files):
    run, test, project = files
    name = "Mx_Other_UI.mhprefab"
    (test / "ui_ht" / name).write_bytes((project / name).read_bytes())
    run("put", "A", "Other")
    run("clean")
    assert left(test) == [f"ui_ht/{name}"]


def test_versioned_reads_only_known_paths(monkeypatch, tmp_path):
    reply = '<info><entry kind="file" path="ui_ht\\Mx_UI.mhprefab" revision="1"></entry>'.encode()
    monkeypatch.setattr(t.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, reply, b"svn: warning"))
    assert t.versioned(tmp_path, ["ui_ht/Mx_UI.mhprefab", "b"]) == {"ui_ht/Mx_UI.mhprefab"}
