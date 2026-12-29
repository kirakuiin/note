"""程序内容：有代码依据才归类，没依据的照样报；叠在一起的页签分开比。"""
import json
from pathlib import Path
import shutil
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import pytest
import ux_driven as d
import ux_prefab as p
import ux_preview as v
import ux_style as s
from test_ux_split import project  # noqa: F401
from test_ux_style import control, result, setup  # noqa: F401

CODE = '''class Item(uisln.Handle):
	def reset(self, data):
		self.rblName.set_text("#K%s" % data.name)
		self.imgHover.hide(1)

class Base(uisln.Single):
	def fill(self):
		self.rblHint.set_text(self.hint)

class DlgShop(Base):
	UiFileName = "2026shop_Dialog_Shop_UI.mhprefab"

	def refresh(self):
		for i in range(3):
			getattr(self.palPage, "rblVal%d" % i).set_text(str(i))
		self.imgIcon.set_image(self.path)
		self.ctrl.set_title("x")

class DlgOther(uisln.Single):
	UiFileName = "2026shop_Dialog_Other_UI.mhprefab"

	def refresh(self):
		self.rblStatic.set_text("别的界面")
'''


@pytest.fixture
def code(tmp_path):
    if not shutil.which("rg"):
        pytest.skip("没有 rg")
    (tmp_path / "shop_msg.py").write_text(CODE, encoding="utf-8")
    return str(tmp_path)


def test_only_controls_the_code_changes(code):
    def look(path, kind, listed=False, prefab="M2026shop_Dialog_Shop_UI.mhprefab"):
        return d.touched(code, path, kind, prefab, listed)
    assert look("Main/PanelPage/RichLabelVal2", "RichLabel") == {"文字"} == look("Main/RichLabelHint", "RichLabel")  # 成排的、基类里设的
    assert look("Main/ImageIcon", "Image") == {"图片"} and "文字" in look("Main", "Dialog")
    assert look("Main/RichLabelStatic", "RichLabel") == set()  # 另一个界面的同名控件不能当依据
    assert look("Main/RichLabelName", "RichLabel") == set() and look("List/ITEM/RichLabelName", "RichLabel", True) == {"文字", "颜色"}
    assert look("Main→2026shop_Dialog_Other_UI/RichLabelStatic", "RichLabel") == {"文字"}  # 引用的面板查它自己的代码
    assert d.touched(None, "Main/ImageIcon", "Image", "a") == set()


def test_program_needs_evidence(code):
    def one(kind, path, type_, **extra):
        found = {"kind": kind, "name": "", "actual": "", "exact": False, "control": {"path": path, "type": type_, "pitches": []}, **extra}
        return bool(s.program(found, code, "2026shop_Dialog_Shop_UI.mhprefab"))
    assert one("文字不同", "Main/RichLabelHint", "RichLabel", name="说明") and not one("文字不同", "Main/RichLabelStatic", "RichLabel", name="说明")
    assert one("资源不同", "Main/ImageIcon", "Image") and not one("资源不同", "Main/ImageBg", "Image")
    assert not one("文字颜色不同", "Main/RichLabelHint", "RichLabel")  # 代码没带颜色，用的还是 prefab 的颜色
    assert not one("位置或尺寸不同", "Main/RichLabelHint", "RichLabel", exact=True)  # 文字对得上，位置就该一样
    assert not one("稿子没有、界面多出来", "Main/ButtonNew", "Button") and not one("字号不同", "Main/RichLabelHint", "RichLabel")


def tabbed():
    def page(name, text):
        return control("Panel", name, 20, 20, 200, 100, children=[control("RichLabel", f"{name}Title", 10, 10, 80, 16, Text=text, Font="华康圆体16")])
    main = control("Panel", "Main", 0, 0, 300, 200, children=[page("A", "气血"), page("B", "资质")])
    return main


def test_stacked_pages_are_not_crowded(code):
    main = tabbed()
    assert v.stacked(main) == [["palA", "palB"]] and v.stacked(main, hide=["palA"]) == []
    assert p.crowded(main) == []
    texts = control("Panel", "Main", 0, 0, 300, 200, children=[control("RichLabel", n, 10, 10, 80, 16, Text=t, Font="华康圆体16") for n, t in (("X", "气血"), ("Y", "资质"))])
    assert p.crowded(texts) and not p.crowded(texts, lambda name: True) and p.crowded(texts, lambda name: name.endswith("X"))
    hidden = next(k for k in main["ObjList"] if k.endswith("B"))
    main[hidden + "Map"]["Hided"] = 1
    assert v.stacked(main) == []


def test_compares_the_page_the_draft_shows(setup, capsys):  # noqa: F811
    controls, _, _, run, folder, _ = setup
    inner = dict(controls)
    controls.clear()
    controls["a"] = control("Panel", "Other", 0, 0, 300, 200, children=[control("RichLabel", "Wrong", 30, 20, 60, 14, Text="别的页", Font="华康圆体14")])
    controls["b"] = control("Panel", "Right", 0, 0, 300, 200, children=list(inner.values()))
    run()
    report = result(capsys)
    assert report["ok"] and report["open"] == 0 and any("页签" in w and "palOther" in w for w in report["warnings"])
    assert json.loads((folder / "图-PC" / "对照.json").read_text(encoding="utf-8"))[0]["shot"].endswith("@palRight.png")
