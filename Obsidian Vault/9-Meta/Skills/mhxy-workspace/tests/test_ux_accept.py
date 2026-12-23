"""ux_accept：用虚构稿子测条目核对、预期锁定、导图和生成；不访问网络。"""
import io
import json
import os
from pathlib import Path
import sys
from urllib.error import HTTPError

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ux_accept as a
from test_ux_split import LINK, comp, document, heading, node, project, text  # noqa: F401


def png(width=400, height=200):
    image = pytest.importorskip("PIL.Image")
    out = io.BytesIO()
    image.new("RGB", (width, height), "white").save(out, "PNG")
    return out.getvalue()


@pytest.fixture
def draft(project):  # noqa: F811
    """已拆好的稿子：一个画板、两条说明、一段较长的界面文字。"""
    root, config = project
    board = comp(heading("商店", "新增", "自由设计"), text("购买", 52, y=50), text("点击后弹确认", y=60), text("买完关闭", y=70),
                 node("INSTANCE", "DesignInstance", text("是否购买这件商品", 20), text("确定", 20)))
    board["absoluteBoundingBox"].update(width=2000, height=1000)
    cache = config.parent / "figma-cache" / "KEY1"
    cache.mkdir(parents=True)
    (cache / "file.json").write_text(json.dumps({**document(PC=[board]), "lastModified": "2020-01-01T00:00:00Z"}), encoding="utf-8")
    folder = root / a.workspace.DIRECTORY / "figma" / "KEY1"
    folder.mkdir(parents=True)

    def item(number, quote, **extra):
        return {"id": f"A{number:02d}", "board": board["id"], "title": f"第{number}条", "sections": ["主图", "购买"], "pre": "无",
                "steps": ["点击"], "expect": ["弹出确认"], "quote": quote, "how": "程序", **extra}
    doc = {"questions": {"Q1": "关闭哪个？"}, "items": [
        item(1, ["点击后弹确认", "是否购买这件商品"]), item(2, ["买完关闭"], ask=["Q1"], server=True)]}

    def run(action, *more):
        (folder / "验收-PC.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        return a.main([action, "--root", str(root), "--global-config", str(config), "--link", LINK, *more])
    return doc, run, cache, folder, board


def output(capsys):
    return json.loads(capsys.readouterr().out)


def test_check_finds_gaps(draft, capsys):
    doc, run, *_ = draft
    first, second = doc["items"]
    first["quote"] = ["点击后弹出确认"]  # 改过字的原文
    second.update(sections=["没有的小节"], ask=[], result="不通过")
    assert run("build") == 1
    problems = "\n".join(output(capsys)["problems"])
    for expected in ("不是稿子原文", "说明没有对应条目：点击后弹确认", "界面文字没有对应条目：是否购买这件商品",
                     "没有这个小节", "问题 Q1 没有条目引用", "要在 note 写原因"):
        assert expected in problems
    assert "确定" not in problems  # 短的界面文字不强制


def test_skip_and_inferred(draft):
    doc, _, _, _, board = draft
    boards = {board["id"]: a.ux.parse_board(board, node("FRAME", "文档布局"), [])}
    doc["items"][1].update(quote=[], ask=["Q1"])
    assert len(a.check(doc, boards)) == 2  # 没依据、说明没条目
    doc["items"][1]["inferred"] = True
    doc["skip"] = {"买完关闭": "占位"}
    assert a.check(doc, boards) == []
    doc["items"][1]["id"] = "A01"
    assert any("重复" in e for e in a.check(doc, boards))


def test_images_requests_once_and_again_after_refresh(draft, monkeypatch, capsys):
    _, run, cache, _, board = draft
    calls = []

    def fake(request, timeout):
        calls.append(request)
        if "api.figma.com" in request.full_url:
            return io.BytesIO(json.dumps({"images": {board["id"]: "https://img.test/a.png"}}).encode())
        assert not request.unredirected_hdrs  # token 不发给图片服务器
        return io.BytesIO(b"image")
    monkeypatch.setattr(a, "urlopen", fake)
    assert run("images") == 0 and output(capsys)["requested_figma"] and len(calls) == 2
    assert run("images") == 0 and not output(capsys)["requested_figma"] and len(calls) == 2
    os.utime(a.picture_path(cache, board["id"]), (1, 1))  # 稿子比图新：重新导出
    assert run("build") == 1 and "images" in output(capsys)["error"]
    assert run("images") == 0 and len(calls) == 4


def test_images_failure_hides_token(draft, monkeypatch, capsys):
    _, run, *_ = draft

    def fake(request, timeout):
        raise HTTPError(request.full_url, 429, "secret-token", {}, None)
    monkeypatch.setattr(a, "urlopen", fake)
    assert run("images") == 1
    out = capsys.readouterr().out
    assert "429" in out and "secret-token" not in out


def test_build_lock_and_summary(draft, capsys):
    doc, run, cache, folder, board = draft
    a.picture_path(cache, board["id"]).write_bytes(png())
    doc["items"][0]["result"] = "通过"
    assert run("build") == 1 and "--lock" in output(capsys)["error"]  # 没锁定不能先有结论
    del doc["items"][0]["result"]
    assert run("build", "--lock") == 0 and output(capsys)["locked"]
    text_ = (folder / "验收-PC.md").read_text(encoding="utf-8")
    assert "## 验收结果" not in text_ and "可能涉及服务端，Q1" in text_
    for name in {p.split(")")[0] for p in text_.split("](")[1:] if p.startswith("图-PC/")}:
        assert (folder / name).is_file()

    doc["items"][0].update(result="已修复", note="改了 a.py", bind="btn_buy")
    doc["items"][1].update(result="待确认", note="见 Q1")
    assert run("build") == 0
    text_ = (folder / "验收-PC.md").read_text(encoding="utf-8")
    assert "已修复 1，待确认 1，共 2 条" in text_ and "### 需要你决定" in text_ and "btn_buy" in text_

    doc["items"][0]["expect"] = ["什么都行"]
    capsys.readouterr()
    assert run("build") == 1 and "A01" in output(capsys)["error"]
    doc["items"].pop(0)
    doc["skip"] = {"点击后弹确认": "x", "是否购买这件商品": "x"}
    assert run("build") == 1 and "A01" in output(capsys)["error"]  # 删条目也算改预期


def test_build_without_pillow(draft, monkeypatch, capsys):
    _, run, cache, folder, board = draft
    a.picture_path(cache, board["id"]).write_bytes(b"raw")
    monkeypatch.setitem(sys.modules, "PIL", None)
    assert run("build") == 0 and output(capsys)["items"] == 2
    assert (folder / "图-PC" / "01.png").read_bytes() == b"raw"
