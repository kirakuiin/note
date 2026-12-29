"""ux_split：用虚构稿子测拆分、对照和取稿；不访问网络。"""
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ux_split as u
import workspace

LINK = "https://www.figma.com/design/KEY1/demo?node-id=2-1"
ids = iter(range(100, 100000))


def node(kind, name, *children, x=0, y=0, **extra):
    return {"id": f"9:{next(ids)}", "type": kind, "name": name, "children": list(children),
            "absoluteBoundingBox": {"x": x, "y": y, "width": 10, "height": 10}, **extra}


def text(value, size=28, x=1200, y=100, **extra):
    return node("TEXT", value, x=x, y=y, characters=value, style={"fontSize": size}, **extra)


def tag(kind, value, y=0):
    return node("INSTANCE", f"{kind}标注", y=y,
                componentProperties={"Property 1": {"type": "VARIANT", "value": kind + value}})


def heading(title, eng, vis, y=0):
    return node("FRAME", "row", text(title, 52, x=10, y=y), tag("工程", eng, y), tag("视觉", vis, y))


def comp(*children, **extra):
    return node("FRAME", "Comp_1", *children, **extra)


def document(**pages):
    return {"name": "演示稿", "version": "1", "document": {"children": [
        node("CANVAS", name, node("FRAME", "初稿", text("初稿文字")), node("FRAME", "文档布局", *boards))
        for name, boards in pages.items()]}}


def test_board_reads_tags_sections_and_drops_gui():
    board = comp(
        heading("商店", "复用", "复用拼接"),
        text("购买", 52, y=50), text("1", 32, y=50), text("复用现有背包界面", y=60), text("点击后弹确认", y=70),
        text("隐藏的旧规则", y=80, visible=False),
        node("FRAME", "块", node("INSTANCE", "职能分类", text("GUI")), text("请出图标")),
        node("FRAME", "块", node("INSTANCE", "职能分类", text("音效")), text("配个音效", y=90)),
        text("@VX 做动效"),
        node("INSTANCE", "DesignInstance", text("示意按钮", 30)))
    pages, warnings = u.parse_file(document(PC=[board]))
    got = pages["PC"][0]
    assert got["screens"] == [{"title": "商店", "engineering": "复用", "visual": "复用拼接"}]
    assert got["sections"] == [{"title": "购买", "lines": ["复用现有背包界面", "点击后弹确认", "配个音效"]}]
    assert got["skipped"] == ["请出图标", "@VX 做动效"]
    assert "示意按钮" in got["ui_texts"] and "隐藏的旧规则" not in json.dumps(got, ensure_ascii=False)
    assert len(warnings) == 1 and "音效" in warnings[0]


def test_board_with_two_screens_and_orphan_tags():
    orphan = node("FRAME", "row", tag("工程", "新增", 900), tag("视觉", "自由设计", 900))
    pages, warnings = u.parse_file(document(PC=[comp(
        heading("甲-一", "新增", "自由设计"), heading("甲-二", "复用", "复用拼接", 500), orphan)]))
    assert [s["title"] for s in pages["PC"][0]["screens"]] == ["甲-一", "甲-二"]
    assert len(warnings) == 1 and "没有界面标题" in warnings[0]


def test_pictures_in_notes_are_listed():
    def picture(size):
        shape = node("RECTANGLE", "image", fills=[{"type": "IMAGE"}])
        shape["absoluteBoundingBox"].update(width=size, height=size)
        return shape
    table = picture(300)
    pages, _ = u.parse_file(document(PC=[comp(
        heading("商店", "新增", "自由设计"), table, picture(20), node("INSTANCE", "DesignInstance", picture(300)))]))
    assert pages["PC"][0]["pictures"] == [table["id"]]


def test_unrecognized_content_is_reported():
    pages, warnings = u.parse_file(document(PC=[comp(text("只有说明")), node("FRAME", "别的画板")]))
    assert pages["PC"][0]["screens"][0]["title"] == "Comp_1"
    assert any("没有认出" in w for w in warnings) and any("别的画板" in w for w in warnings)
    with pytest.raises(u.UxError, match="没按交互文档模板"):
        u.parse_file(document(PC=[]))


def test_compare_pairs_and_classifies():
    def board(title, *rows):
        return u.parse_file(document(P=[comp(heading(title, "新增", "自由设计"),
                                             *(text(r, y=100 + i) for i, r in enumerate(rows)))]))[0]["P"][0]
    pc = [board("宠物-洗练", "别的规则"), board("宠物", "点击关闭。", "打开时沿右侧弹出气泡指引", "右键点击道具"), board("只在电脑", "x")]
    ht = [board("宠物-资质", "点击关闭", "打开时沿左侧弹出气泡指引", "新增加号入口", "其余与pc部分保持一致"), board("宠物-洗练", "别的规则"),
          board("ZZZ", "全新")]
    diff, only_pc = u.compare(pc, ht)
    first = diff[0]
    assert first["pc"] == "宠物" and not first["title_guess"] and first["same"] == 1
    assert first["changed"] == [{"pc": "打开时沿右侧弹出气泡指引", "ht": "打开时沿左侧弹出气泡指引"}]
    assert first["added"] == ["新增加号入口"] and first["inherited"] == ["右键点击道具"]
    assert diff[1]["pc"] == "宠物-洗练" and diff[2]["pc"] is None and only_pc == ["只在电脑"]


def test_parse_link():
    assert u.parse_link(LINK) == ("KEY1", "2:1")
    assert u.parse_link("https://www.figma.com/design/KEY1/branch/BR2/demo") == ("BR2", None)
    for bad in ("https://figma.com.evil.test/design/KEY1/x", "https://www.figma.com/board/KEY1/x", "随便"):
        with pytest.raises(u.UxError):
            u.parse_link(bad)


@pytest.fixture
def project(tmp_path, monkeypatch):
    root, home = tmp_path / "项目", tmp_path / "home"
    root.mkdir()
    home.mkdir()
    monkeypatch.setattr(workspace, "require_initialized", lambda root: None)
    monkeypatch.setattr(workspace, "load_config", lambda *a: {})
    return root, home / "config.json"


def fake_figma(monkeypatch, document):
    calls = []

    class Figma:
        def __init__(self, key, home):
            calls.append((key, home))

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def document(self):
            return document()
    monkeypatch.setattr(u.ux_figma, "Figma", Figma)
    return calls


def test_run_requests_once_then_uses_cache(project, monkeypatch, capsys):
    root, config = project
    board = comp(heading("商店", "复用", "复用拼接"), text("点击|购买"))
    calls = fake_figma(monkeypatch, lambda: document(PC=[board], HT=[board]))
    args = ["--root", str(root), "--global-config", str(config), "--link", LINK]
    assert u.main(args) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["requested_figma"] and first["boards"] == {"PC": 1, "HT": 1}
    assert first["label_only"] == ["PC：商店", "HT：商店"] and first["start"] == {"PC：商店": "自己拼", "HT：商店": "自己拼"}
    report = Path(first["report"]).read_text(encoding="utf-8")
    assert "标签写了复用，说明没写" in report and "点击\\|购买" in report and "初稿文字" not in report
    assert u.main(args) == 0 and not json.loads(capsys.readouterr().out)["requested_figma"]
    assert calls == [("KEY1", config.parent)]
    assert u.main(args + ["--refresh"]) == 0 and len(calls) == 2


def test_failed_refresh_keeps_cache(project, monkeypatch, capsys):
    root, config = project
    cached = config.parent / "figma-cache" / "KEY1" / "file.json"
    cached.parent.mkdir(parents=True)
    cached.write_text("{}", encoding="utf-8")

    def broken():
        raise u.ux_figma.FigmaError("没有登录 Figma")
    fake_figma(monkeypatch, broken)
    assert u.main(["--root", str(root), "--global-config", str(config), "--link", LINK, "--refresh"]) == 1
    assert "没有登录" in capsys.readouterr().out and cached.read_text(encoding="utf-8") == "{}"


@pytest.mark.parametrize("label", ["复用", "新增"])
@pytest.mark.parametrize("words, expected", [
    (["复用现有背包界面，标题改为【商店】"], u.COPY),
    (["根据现有背包界面微调，隐藏部分控件"], u.ADAPT),
    (["对比现有商店差异如下："], u.ADAPT),
    (["右键放入材料（复用现有流程）"], u.BUILD),
    (["不复用背包界面，参考它的界面布局"], u.ADAPT),
    (["交互与PC保持一致"], u.SAME),
    (["点击后弹确认"], u.BUILD)])
def test_start_follows_the_description_not_the_labels(label, words, expected):
    board = {"screens": [{"title": "商店", "engineering": label, "visual": "复用拼接"}], "sections": [{"title": "", "lines": words}]}
    assert u.start(board) == expected
