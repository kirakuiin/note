"""ux_accept：用虚构稿子测条目核对、预期锁定、导图和生成；不访问网络。"""
import io
import json
import os
from pathlib import Path
import sys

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
        item(1, ["点击后弹确认", "是否购买这件商品"]), item(2, ["买完关闭"], ask=["Q1"], server=True, phases=list(a.PHASES))]}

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

    class Figma:
        def __init__(self, key, home):
            assert home == cache.parent.parent

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def boards(self, ids, scale):
            calls.append(ids)
            return [(i, b"image") for i in ids]
    monkeypatch.setattr(a.ux_figma, "Figma", Figma)
    assert run("images") == 0 and output(capsys)["requested_figma"] and calls == [[board["id"]]]
    assert run("images") == 0 and not output(capsys)["requested_figma"] and len(calls) == 1
    os.utime(a.picture_path(cache, board["id"]), (1, 1))
    assert run("images") == 0 and not output(capsys)["requested_figma"] and len(calls) == 1  # 内容没变，稿子重新取过也不重导
    path = cache / "file.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["document"]["children"][0]["children"][1]["children"][0]["name"] += "改"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert run("build") == 1 and "images" in output(capsys)["error"]
    assert run("images") == 0 and len(calls) == 2


def test_digest_ignores_where_the_board_sits():
    def data(y, width=5):
        inner = {"id": "2", "absoluteBoundingBox": {"x": 1, "y": y + 3.001, "width": width, "height": 1}, "absoluteRenderBounds": None}
        board = {"id": "1", "absoluteBoundingBox": {"x": 0, "y": y, "width": 9, "height": 9}, "children": [inner]}
        return {"document": {"children": [{"children": [{"children": [board]}]}]}}
    assert a.digest(data(0), "1") == a.digest(data(700.5), "1") != a.digest(data(0, 6), "1")
    assert a.digest(data(0), "没有") is None


def test_images_failure_is_reported(draft, monkeypatch, capsys):
    _, run, *_ = draft

    def broken(key, home):
        raise a.ux_figma.FigmaError("没有登录 Figma")
    monkeypatch.setattr(a.ux_figma, "Figma", broken)
    assert run("images") == 1 and "没有登录" in capsys.readouterr().out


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
    capsys.readouterr()
    assert run("build") == 0
    text_ = (folder / "验收-PC.md").read_text(encoding="utf-8")
    assert "已修复 1，待确认 1，共 2 条" in text_ and "### 需要你决定" in text_
    assert "### A02" in text_ and "### A01" not in text_ and "btn_buy" not in text_  # 有结论的不再全文展开

    doc["items"][0]["expect"] = ["什么都行"]
    capsys.readouterr()
    assert run("build") == 1 and "A01" in output(capsys)["error"]
    doc["items"].pop(0)
    doc["skip"] = {"点击后弹确认": "x", "是否购买这件商品": "x"}
    assert run("build") == 1 and "A01" in output(capsys)["error"]  # 删条目也算改预期


def test_finished_document_is_short(draft, capsys):
    """全部有结论后只剩结果、已定的结论和每条一行；原因相同的合并。"""
    doc, run, cache, folder, board = draft
    a.picture_path(cache, board["id"]).write_bytes(png())
    assert run("build", "--lock") == 0
    first, second = doc["items"]
    first.update(result="通过", note="用例甲")
    second["result"] = "通过"
    capsys.readouterr()
    assert run("build") == 1 and "Q1 还没写结论" in "".join(output(capsys)["problems"])
    doc["questions"]["Q1"] = {"q": "关闭哪个？", "answer": "关闭弹窗"}
    assert run("build") == 1 and "date" in "".join(output(capsys)["problems"])
    doc["questions"]["Q1"].update(by="用户", date="2026-01-02")
    doc["adjustments"] = [{"text": "按钮改成蓝色"}]
    assert run("build") == 1 and "adjustments" in "".join(output(capsys)["problems"])
    doc["adjustments"][0].update(by="用户", date="2026-01-03")
    assert run("build") == 0
    text_ = (folder / "验收-PC.md").read_text(encoding="utf-8")
    assert "- Q1 关闭弹窗（用户，2026-01-02）" in text_ and "- 按钮改成蓝色（用户，2026-01-03）" in text_
    assert "- A01 第1条：用例甲" in text_ and "验收规则" not in text_ and "稿子没说清的" not in text_ and "图-PC" not in text_
    first.update(result="服务端负责", note="都由服务端决定")
    second.update(result="服务端负责", note="都由服务端决定")
    assert run("build") == 0
    text_ = (folder / "验收-PC.md").read_text(encoding="utf-8")
    assert "没验到 2" in text_ and "没写协议或代码位置：都由服务端决定" in text_ and "### A01" in text_  # 没依据的不算有结论
    for item in (first, second):
        item["note"] = "都由服务端决定，见 shop_pto.buy"
    assert run("build") == 0
    assert "- **A01 第1条、A02 第2条**：都由服务端决定" in (folder / "验收-PC.md").read_text(encoding="utf-8")


def test_lock_covers_new_items_and_how(draft, capsys):
    doc, run, cache, folder, board = draft
    a.picture_path(cache, board["id"]).write_bytes(png())
    lock = folder / "验收-PC.lock.json"
    assert run("build", "--lock") == 0
    first = doc["items"][0]
    first["how"] = "截图"
    capsys.readouterr()
    assert run("build") == 1 and "A01" in output(capsys)["error"]
    first["how"] = "程序"
    doc["items"].append({**first, "id": "A09"})
    assert run("build") == 1 and "A09" in output(capsys)["error"]
    first.update(expect=["改了"], result="通过")
    doc["items"].pop()
    assert run("build", "--lock") == 1 and "未验" in output(capsys)["error"]  # 预期改了，旧结论不能留
    first["result"] = "未验"
    assert run("build", "--lock") == 0
    first["result"] = "通过"
    assert run("build") == 0 and run("build", "--lock") == 0
    lock.write_text(json.dumps(a.fingerprints(doc["items"], a.BEFORE)), encoding="utf-8")  # 早先的锁照样认，并补全
    assert run("build") == 0 and "fields" in json.loads(lock.read_text(encoding="utf-8"))


def test_server_boards_need_phases(draft, capsys):
    doc, run, *_, board = draft
    doc["items"][1]["phases"] = ["数据未到", "别的"]
    assert run("build") == 1
    problems = "".join(output(capsys)["problems"])
    assert "重复刷新、切走再切回" in problems and "phases 只能是" in problems
    doc["items"][1]["phases"] = []
    doc["skip_phases"] = {board["id"]: {p: "数据随打开请求一起到" for p in a.PHASES}}
    assert run("build") == 1 and "images" in output(capsys)["error"]  # 核对已通过，只差画板图


def test_build_without_pillow(draft, monkeypatch, capsys):
    _, run, cache, folder, board = draft
    a.picture_path(cache, board["id"]).write_bytes(b"raw")
    monkeypatch.setitem(sys.modules, "PIL", None)
    assert run("build") == 0 and output(capsys)["items"] == 2
    assert (folder / "图-PC" / "01.png").read_bytes() == b"raw"
