"""ux_report：打分、改动、错开、和效果图对位置、报告；ux_find：搜老界面。"""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from PIL import Image, ImageDraw
import ux_find as f
import ux_report as r
from test_ux_split import LINK, project  # noqa: F401
from test_ux_style import control, result, setup  # noqa: F401

CONTROLS = [{"path": "[1]Shop/A", "type": "Button", "rect": [20, 20, 80, 30]}, {"path": "[1]Shop/B", "type": "Image", "rect": [20, 120, 60, 60]},
            {"path": "[1]Shop", "type": "Panel", "rect": [0, 0, 200, 200]}]


def scene(shift=0, tint=(200, 40, 40), size=(200, 200), at=(0, 0)):
    image = Image.new("RGB", size, (240, 220, 180))
    draw = ImageDraw.Draw(image)
    x, y = at
    draw.rectangle((x + 30 + shift, y + 28, x + 80 + shift, y + 42), fill=tint)
    draw.ellipse((x + 28, y + 128, x + 70, y + 170), fill=(30, 90, 160))
    return image


def by_path(rows):
    return {row["path"]: row for row in rows}


def test_rate_finds_only_what_changed():
    same = by_path(r.rate(scene(), scene(), CONTROLS))
    assert set(same) == {"[1]Shop/A", "[1]Shop/B"} and all(row["score"] == 100 and row["moved"] is None for row in same.values())
    moved = by_path(r.rate(scene(), scene(5), CONTROLS))
    assert moved["[1]Shop/A"]["moved"] == (5, 0) and moved["[1]Shop/A"]["score"] < 90 and moved["[1]Shop/B"]["score"] == 100
    assert by_path(r.rate(scene(), scene(2), CONTROLS))["[1]Shop/A"]["moved"] is None  # 两三个像素是正常误差
    assert by_path(r.rate(scene(), scene(tint=(40, 200, 40)), CONTROLS))["[1]Shop/A"]["score"] < 90
    assert r.brief("[1]Shop/A") == "[1]A"


def test_touched_blames_the_smallest_control():
    frame = [*CONTROLS, {"path": "[1]Shop/Frame", "type": "Image", "rect": [0, 0, 200, 200]}]
    assert r.touched(scene(), scene(), frame) == []
    rows = r.touched(scene(), scene(2), frame)  # 只挪两个像素、内容和稿子像不像都要发现，不连带底框
    assert [row["path"] for row in rows] == ["[1]Shop/A"] and rows[0]["moved"] == (2, 0)
    stray = scene()
    ImageDraw.Draw(stray).rectangle((150, 60, 160, 70), fill=(0, 0, 0))
    assert [row["path"] for row in r.touched(scene(), stray, CONTROLS[:2])] == ["窗口里没有控件的地方"]
    animated = [{**CONTROLS[0], "type": "Animate"}, *CONTROLS[1:]]
    assert r.touched(scene(), scene(2), animated) == []


def test_window_frame_off_by_a_few_pixels_is_aligned_first():
    board = scene(size=(400, 400), at=(100, 100))

    def crop(off):
        return lambda dx, dy, more: board.crop((100 + dx, 100 + off + dy, 300 + dx + more, 300 + off + dy + more))
    assert all(row["score"] == 100 for off in (0, 6) for row in r.rate(r.settle(crop(off), scene()), scene(), CONTROLS))


def test_locate_window_in_screenshot():
    place, sure = r.locate(scene(size=(500, 400), at=(130, 90)), scene())
    assert place == (130, 90) and sure > 0.9
    assert r.locate(scene(), scene(size=(500, 400)))[1] == 0


def test_report_from_style_check(setup, capsys, monkeypatch, project):  # noqa: F811
    _, pairs, _, run, folder, _ = setup
    config = project[1]
    run()
    assert result(capsys)["ok"]
    source = folder / "图-PC" / "对照.json"
    one = json.loads(source.read_text(encoding="utf-8"))[0]
    assert one["place"][2:] == [300, 200] and {c["type"] for c in one["controls"]} >= {"Button", "RichLabel"}
    draft = Path(one["draft"])
    draft.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (int(one["board_width"]), 1000), (240, 220, 180)).save(draft)
    shot = folder / one["shot"]
    shot.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (1024, 768), (240, 220, 180)).save(shot)
    done = r.run(folder, "PC", uncompared=["Tips"])
    page = Path(done["report"]).read_text(encoding="utf-8")
    assert done["compared"] == 1 and done["changed"] == [] and "__DATA__" not in page and '"uncompared": ["Tips"]' in page and "http" not in page
    changed = Image.new("RGB", (1024, 768), (240, 220, 180))
    ImageDraw.Draw(changed).rectangle((40, 40, 340, 240), fill=(0, 0, 0))
    changed.save(shot)
    assert r.run(folder, "PC")["changed"] and r.run(folder, "PC")["changed"]  # 确认之前一直列着
    arguments = ["--root", str(project[0]), "--global-config", str(config), "--link", LINK, "--accept"]
    assert r.main(arguments) == 0 and result(capsys)["changed"] == [] and r.run(folder, "PC")["changed"] == []
    pairs.append({"board": pairs[0]["board"], "prefab": "Other_UI"})
    (folder / "样式-PC.json").write_text(json.dumps({"pairs": pairs}), encoding="utf-8")
    assert "Other" in r.run(folder, "PC")["not_compared"][0]  # 没对上的也要写出来
    source.unlink()
    assert r.main(arguments) == 1 and "ux_verify" in result(capsys)["error"]


def test_find_reads_both_spellings(tmp_path, monkeypatch):
    def put(project, name, escaped, *children):
        (tmp_path / project).mkdir(exist_ok=True)
        (tmp_path / project / f"{name}.mhprefab").write_text(json.dumps({"mhxy_data": {"MainMap": control("Panel", "Main", 0, 0, 9, 9, children=list(children))}}, ensure_ascii=escaped), encoding="utf-8")
    button = control("Button", "Get", 0, 0, 80, 23, Text="领取奖励", Filename="a/红按钮.tcp")
    put("2027new.nxgui", "Shop", True, button)
    put("M202605old.nxgui", "Bag", False, button, control("Image", "Bg", 0, 0, 9, 9, Filename="a/红按钮.tcp"))
    put("2019old.nxgui", "Old", False, button)
    put("2027demo.nxgui", "Demo", False, button)
    for tool in (f.shutil.which("rg"), None):
        monkeypatch.setattr(f.shutil, "which", lambda name, tool=tool: tool)
        found = f.search({"text": "领取"}, since=2026, base=tmp_path)["found"]
        assert [Path(x["file"]).stem for x in found] == ["Shop", "Bag"] and found[0]["control"] == "Main/Get" and found[0]["set"]["Text"] == "领取奖励"
        assert [x["type"] for x in f.search({"image": "红按钮", "type": "Image"}, "HT", 2026, base=tmp_path)["found"]] == ["Image"]
        assert not f.search({"text": "没有这句"}, since=2026, base=tmp_path)["ok"]
