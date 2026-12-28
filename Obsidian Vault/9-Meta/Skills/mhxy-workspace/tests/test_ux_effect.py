"""ux_effect：用虚构稿子测效果图登记、对应和数量核对；不访问网络和 SVN。"""
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ux_effect as e
import ux_need
import ux_split as ux
from test_ux_split import LINK, comp, document, heading, project, text  # noqa: F401


def board(title, *lines):
    return {"screens": [{"title": title, "engineering": "复用", "visual": "复用拼接"}], "sections": [{"title": "", "lines": list(lines)}]}


BOARDS = {"1": board("商店-主界面", "点击购买"), "2": board("抽奖", "点击抽奖"), "3": board("背包", "复用现有背包界面")}


def test_new_boards_follow_description_and_ht_looks_at_pc():
    assert e.new_boards(BOARDS) == ["1", "2"]
    ht = {"8": board("商店-主界面", "交互与PC保持一致"), "9": board("背包", "交互与PC保持一致")}
    assert e.new_boards(ht, BOARDS) == ["8"]


def test_pictures_match_by_title_and_gaps_are_reported():
    linked, problems = e.compare(["1商店.png", "背包.png", "怪图.png"], BOARDS, ["1", "2"], {})
    assert linked == {"1商店.png": ["1"], "背包.png": ["3"]}
    assert "新增界面 2 个，效果图 3 张" in problems[0]
    assert [p.split("：")[0] for p in problems[1:]] == ["新增界面没有效果图", "效果图不对应新增界面", "效果图不对应新增界面"]
    settled = {"map": {"怪图.png": "2"}, "extra": {"背包.png": "用户说不用"}}
    assert e.compare(["1商店.png", "背包.png", "怪图.png"], BOARDS, ["1", "2"], settled) == ({"怪图.png": ["2"], "1商店.png": ["1"]}, [])
    assert e.compare(["1商店.png"], BOARDS, ["1", "2"], {"without": {"2": "用户说照稿子"}})[1] == []
    assert any("不见了" in p for p in e.compare([], BOARDS, [], settled)[1])


def test_register_copies_updates_and_requires_reference(project, tmp_path, capsys):  # noqa: F811
    root, config = project
    cache = config.parent / "figma-cache" / "KEY1"
    cache.mkdir(parents=True)
    (cache / "file.json").write_text(json.dumps(document(PC=[comp(heading("商店", "新增", "自由设计"), text("点击购买", y=60))])), encoding="utf-8")
    art = tmp_path / "art"
    (art / "xgt").mkdir(parents=True)
    (art / "icon.png").write_bytes(b"no")
    (art / "xgt/商店.png").write_bytes(b"one")

    def run(*more):
        code = e.main(["--root", str(root), "--global-config", str(config), "--link", LINK, *more])
        return code, json.loads(capsys.readouterr().out)
    assert run()[1]["error"].startswith("还没登记")
    folder = root / e.workspace.DIRECTORY / "figma" / "KEY1"
    assert "还没有" in e.state(folder, "PC")
    code, out = run("--art", str(art))
    assert code == 0 and out["pictures"] == 1 and out["changed"] == ["商店.png"]
    assert list(e.references(folder, "PC").values()) == [["图-PC/效果图/商店.png"]] and e.state(folder, "PC") == ""
    assert run()[1]["changed"] == []  # 路径登记过，不用再写
    (art / "xgt/商店.png").write_bytes(b"two")
    assert run()[1]["changed"] == ["商店.png"]
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "A.md").write_text("美术给了 商店.png，还没贴", encoding="utf-8")
    assert ux_need.without_effect(docs, "PC", folder) == ["需求文档没引用效果图：商店.png"]
    (docs / "A.md").write_text("![图](img/商店.png)", encoding="utf-8")
    assert ux_need.without_effect(docs, "PC", folder) == []
    (art / "xgt/商店.png").unlink()
    assert "没有图" in run()[1]["error"]
