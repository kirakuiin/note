#!/usr/bin/env python3
"""用编辑器自带的预览客户端（游戏自己的界面代码）给一个工程的界面截图，不开编辑器、不保存源文件。流程见 references/ux-prefab.md。

  --dir 工程目录 --out 图片目录 [--only 界面 ...] [--layout 组合.json] [--test _test 目录 ...] [--against 改之前的工程目录或 BASE]

--against 改界面前后对比：叠在一起的页签各截一张，改之前的也截一遍，看得出差别的地方框在 <out>/对比/ 里。换图、拆底图后必做，
漏掉的底框只看默认页看不出来。BASE 是 SVN 里没改之前的版本；旧图已经从工程里删掉的，用 --test 指到还有图的目录。

组合.json 写代码才会挂上去的子界面、要切的状态：{"图名": {"ui": "界面", "mount": [{"ui": "子界面", "to": "挂到哪个控件，空是根", "x": 0, "y": 0}],
"hide": ["控件名.子控件名"], "show": [], "items": 2}}，控件名带类型前缀，同代码里的写法。引用控件（RefPanel）里的子界面会自动加载，不用写。
结果 预览.json：每张图的 errors（加载报错、子界面创建失败）、missing（引擎找不到的图片）、waiting（到时间还没加载完）。退出码：0 都正常；1 有问题。
"""
import argparse
import json
import marshal
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import types

EDITOR = Path(os.environ.get("MHXY_NXGUI_EDITOR", r"P:\nxgui_editor"))
CLIENT = Path(os.environ.get("MHXY_PREVIEW_CLIENT", r"P:\mhxy_client"))
PACK = Path(os.environ.get("MHXY_PENCIL_RES", r"P:\pencil_res")) / "ht_wdf"  # 互通端资源包，客户端自己只有 PC 的
SEEN, CELL = 16, 6  # 对比：颜色差到多少算看得出来、隔多少像素以内算同一块
LAUNCH = EDITOR / "packages" / "nxgui_editor" / "launch_uipreview.pyc"
PLAYER = EDITOR / "packages" / "nxplayer_win32" / "python.exe"
SETTLE, MOVING, LIMIT, LEFT, TOP = 1.0, 3.0, 12.0, 40, 40  # 至少等几秒、有动画的加载完再等几秒、最多等几秒；界面左上角在图里的位置


# ---------- 预览客户端里运行 ----------

def images(data):
    for name in data.get("ObjList") or []:
        child = data[name + "Map"]
        yield from images(child)
        for value in child.values():  # 进度条、道具格、列表的图不在 Filename 里
            if isinstance(value, str) and value.endswith(".tcp"):
                yield value.replace("\\", "/")


def inside(task):
    """顶替客户端自带的 screenshot_helper：它拍完一张就停，也不等图片加载。"""
    module, state = types.ModuleType("screenshot_helper"), {"shots": {}, "done": False}

    def write():
        temporary = task["result"] + ".tmp"
        with open(temporary, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False)
        os.replace(temporary, task["result"])

    def start(*_):
        import traceback
        try:
            run()
        except Exception:
            state.update(error=traceback.format_exc()[-1500:], done=True)
            write()

    def run():
        import traceback
        import C_app
        import game
        import log
        import login
        import ui
        import uisln
        import utils
        if task["page"] == "HT":  # 同编辑器：互通端的 wzife 映射到 wzife_ht，九宫也换成互通端的
            import nxgui_mhclient_utils
            nxgui_mhclient_utils.Config().platform = "HT"
            nxgui_mhclient_utils.update_grid("HT")
            nxgui_mhclient_utils.Config().update_pkg_map("HT")
        for folder in reversed(task["tests"]):
            C_app.add_test_path(folder, 0)

        class Item(uisln.Handle):
            def reset(self, index, *_):
                for one in state.get("listed", ()):  # 列表里每一项切成一个状态
                    try:
                        find(self, one["path"]).status(one["names"][index % len(one["names"])])
                    except AttributeError:
                        pass  # 同一个界面里别的列表

        def find(root, path):
            for name in filter(None, path.split(".")):
                root = getattr(root, name)
            return root

        def fill(ctrl, count):
            for name, child in list(vars(ctrl).items()):
                if name.startswith("srlpal") and hasattr(child, "data_provider"):
                    child.data_provider = {"bindclass": Item}
                    child.data_provider = list(range(count))
                elif name.startswith("prog") and hasattr(child, "set_rate"):
                    child.set_rate(500)  # 不设就是空的，看不出填充图对不对
                elif name.startswith("pal"):
                    fill(child, count)

        def solid(ctrl, data):
            """入场动画从透明开始的面板直接显示出来，不然截到的是空白。"""
            for name in data.get("ObjList") or []:
                one = data.get(name + "Map")
                if isinstance(one, dict) and one.get("Type") == "Panel":
                    child = getattr(ctrl, f"pal{one.get('Name')}", None)
                    if child is not None:
                        if one.get("Alpha") == 0:
                            child.set_alpha(255)
                        solid(child, one)

        jobs, keep, original = iter(task["jobs"]), [], log.error

        def following():
            job = next(jobs, None)
            if job is None:
                state["done"] = True
                write()
                return
            shot = state["shots"][job["name"]] = {"errors": [], "missing": [], "waiting": False}
            log.error = lambda *a, **_: shot["errors"].append(" ".join(map(str, a)).split("\nstack_info")[0][:300])
            loaded, begin, last = [], time.time(), [None]
            for old in keep:
                old.hide(1)
            del keep[:]
            panel = ui.CPanel(game.Panel if game.EnterOnce else login.Panel, 0, 0, 0, 0)
            panel.topmost()
            keep.append(panel)
            try:
                root = uisln.Handle(job["file"], panel)
                keep.append(root)
                root.ctrl.set_coord(LEFT, TOP)
                pieces = [root]
                for one in job["mount"]:
                    child = uisln.Handle(one["file"], find(root.ctrl, one["to"]))
                    child.ctrl.set_coord(one["x"], one["y"])
                    pieces.append(child)
                    keep.append(child)
                state["listed"] = job.get("listed", ())
                for piece in pieces:
                    fill(piece.ctrl, job["items"])
                for piece, name in zip(pieces, [job["file"], *(one["file"] for one in job["mount"])]):
                    solid(piece.ctrl, json.loads(C_app.get_wdf("ui", name) or "{}").get("mhxy_data", {}).get("MainMap", {}))
                for path in job["hide"]:
                    find(root.ctrl, path).hide(1)
                for path in job["show"]:
                    find(root.ctrl, path).hide(0)
                for one in job.get("status", ()):
                    (find(root.ctrl, one["path"]) if one["path"] else root).status(one["names"][0])
                root.ctrl.msg_load_done += lambda *_: loaded.append(1)
                root.ctrl.watch_load(True)
            except Exception:
                shot["errors"].append(traceback.format_exc()[-600:])
            for name in job["files"]:
                data = json.loads(C_app.get_wdf("ui", name) or "{}")
                for image in images(data.get("mhxy_data", {}).get("MainMap", {})):
                    if not C_app.is_file_exist_ex(ui.ui_path, image) and image not in shot["missing"]:
                        shot["missing"].append(image)

            def check():
                file = "data/ux_preview_%d.png" % os.getpid()
                full, wait = os.path.join(C_app.get_current_dir(), file), time.time() - begin
                panel.save2(0, 0, 1024, 768, file)

                def compare():
                    try:
                        with open(full, "rb") as f:
                            data = f.read()
                        os.remove(full)
                    except OSError:
                        data = None
                    same = data is not None and data == last[0]
                    last[0] = data or last[0]
                    if (loaded and wait > (SETTLE if same else MOVING)) or wait > LIMIT:
                        # 有动画的界面永远不会两张一样，以引擎的加载完成通知为准
                        shot["waiting"] = not loaded
                        if last[0]:
                            with open(job["png"], "wb") as f:
                                f.write(last[0])
                        log.error = original
                        write()
                        utils.ScheduleOnce(following, 1)
                    else:
                        utils.ScheduleOnce(check, 8)
                utils.ScheduleOnce(compare, 5)
            utils.ScheduleOnce(check, 10)
        following()
    module.set_result_path = module.set_tool_paths = lambda *_: None
    module.start_single_screenshot = start
    return module


def play(task_file):
    task = json.loads(Path(task_file).read_text(encoding="utf-8"))
    sys.modules["screenshot_helper"] = inside(task)
    sys.argv = [str(LAUNCH), task["first"], "--screenshot", task["result"] + ".png", "--result", task["result"] + ".old",
                "--timeout", str(task["seconds"]), "--test-path", task["stage"]]
    exec(marshal.loads(LAUNCH.read_bytes()[16:]), {"__name__": "__main__", "__file__": str(LAUNCH)})


# ---------- 外面 ----------

def plan(folder, layout=None, only=(), tests=()):
    """每张图加载哪个界面、挂哪些子界面。名字可省略工程前缀和 _UI 后缀；工程外的界面写全名，在 --test 目录里找。"""
    files = {f.name: f for f in sorted(Path(folder).glob("*.mhprefab"))}
    outside = {}
    short = {re.sub(r"^M?\d*[^_]*_|_UI\.mhprefab$", "", n): n for n in files}

    def name(text):
        found = short.get(text) or (text if text in files else None)
        for path in [] if found else [Path(t) / ui / f"{text}.mhprefab" for t in tests for ui in ("ui_ht", "ui")]:
            if path.is_file():
                found = path.name
                outside[found] = str(path)
                break
        if not found:
            raise ValueError(f"工程和 --test 目录里都没有界面 {text}")
        return found
    layout, jobs = layout or {}, []
    for title, one in {**{s: {} for s in short}, **layout}.items():
        if only and title not in only:
            continue
        mount = [{"file": name(m["ui"]), "to": m.get("to", ""), "x": m.get("x", 0), "y": m.get("y", 0)} for m in one.get("mount", [])]
        main = name(one.get("ui", title))
        jobs.append({"name": title, "file": main, "files": [main, *(m["file"] for m in mount)], "mount": mount, "hide": one.get("hide", []),
                     "show": one.get("show", []), "items": one.get("items", 2)})
    if missing := set(only) - {j["name"] for j in jobs}:
        raise ValueError(f"没有这些图：{'、'.join(sorted(missing))}")
    return jobs, outside


def pages(main, where=""):
    """位置大小几乎一样、同时只显示一个的面板（页签的内容）：[[控件路径, ...], ...]。"""
    children = [main[n + "Map"] for n in main.get("ObjList") or [] if isinstance(main.get(n + "Map"), dict)]
    panels = [c for c in children if c.get("Type") == "Panel" and min(c.get("Width") or 0, c.get("Height") or 0) >= 60]

    def near(a, b):
        return all(abs((a.get(k) or 0) - (b.get(k) or 0)) <= 4 for k in ("X", "Y", "Width", "Height"))
    groups = []
    for one in panels:
        group = next((g for g in groups if near(g[0], one)), None)
        group.append(one) if group else groups.append([one])
    found = [[f"{where}pal{c['Name']}" for c in g] for g in groups if len(g) > 1]
    for one in panels:
        found += pages(one, f"{where}pal{one['Name']}.")
    return found


def stacked(main, hide=(), show=()):
    """默认会同时显示、叠在一起的页签；组合里已经选好显示哪个的不算。"""
    return [g for g in pages(main) if not {*hide, *show} & set(g) and len(g) - len(closed(main, g)) > 1]


def closed(main, paths):
    """这些控件里默认隐藏的。"""
    def shut(path):
        control = main
        for part in path.split("."):
            control = next(c for c in (control[n + "Map"] for n in control["ObjList"] if isinstance(control.get(n + "Map"), dict)) if part == f"pal{c['Name']}")
            if control.get("Hided"):
                return True
        return False
    return [p for p in paths if shut(p)]


def each_page(folder, jobs, find=pages):
    """有页签的界面，每个页签一张。find 用 stacked 时只拆叠在一起的。"""
    result = []
    for job in jobs:
        data = json.loads((Path(folder) / job["file"]).read_text(encoding="utf-8-sig")) if (Path(folder) / job["file"]).is_file() else {}
        main = data.get("mhxy_data", {}).get("MainMap", {})
        groups = find(main, job["hide"], job["show"]) if find is stacked else find(main)
        if not groups:
            result.append(job)
        for group in groups:
            result += [{**job, "name": f"{job['name']}@{one}", "show": [*job["show"], one], "hide": [*job["hide"], *(o for o in group if o != one)]} for one in group]
    return result


def states(main):
    """代码会切的状态：[{"name": 控件名（根是空）, "path": 代码里的路径, "listed": 在不在列表项里, "names": [状态名]}]；base 是默认样子，不算。"""
    found = []

    def visit(control, name, path, listed):
        if names := [s for s in control.get("Status3") or {} if s != "base"]:
            found.append({"name": name, "path": ".".join(path), "listed": listed, "names": names})
        inside_list = str(control.get("Type", "")).startswith("ScrollPanel")
        for child in control.get("ObjList") or []:
            one = control.get(child + "Map")
            if isinstance(one, dict):  # 列表项自己是新的根
                visit(one, child, [] if inside_list else [*path, f"pal{one.get('Name')}"], listed or inside_list)
    visit(main, "", [], False)
    return found


def each_state(folder, jobs):
    """有状态的界面，每个状态一张；列表项里的状态排在同一张里。"""
    result = []
    for job in jobs:
        path = Path(folder) / job["file"]
        groups = states(json.loads(path.read_text(encoding="utf-8-sig"))["mhxy_data"]["MainMap"]) if path.is_file() else []
        if listed := [g for g in groups if g["listed"]]:
            result.append({**job, "name": f"{job['name']}#列表", "listed": listed, "items": max(len(g["names"]) for g in listed)})
        result += [{**job, "name": f"{job['name']}#{g['name']}={n}", "status": [{"path": g["path"], "names": [n]}]} for g in groups if not g["listed"] for n in g["names"]]
    return result


def sheet(out, jobs):
    """同一个界面的各个状态拼成一张，写上状态名：<out>/状态-<界面>.png。"""
    from PIL import Image, ImageDraw, ImageFont
    groups = {}
    for job in jobs:
        if (Path(out) / f"{job['name']}.png").is_file():
            groups.setdefault(job["name"].split("#")[0], []).append(job["name"])
    try:
        font = ImageFont.truetype("msyh.ttc", 14)
    except OSError:
        font = None
    for name, titles in groups.items():
        images = [Image.open(Path(out) / f"{t}.png").convert("RGB") for t in titles]
        boxes = [b for i in images if (b := i.point(lambda v: 255 if v > 12 else 0).getbbox())]
        width, height = max(b[2] for b in boxes) + 8, max(b[3] for b in boxes) + 8
        across = max(1, min(len(images), 1600 // width))
        whole = Image.new("RGB", (across * width, -(-len(images) // across) * (height + 20)), (40, 40, 40))
        for k, (title, image) in enumerate(zip(titles, images)):
            x, y = k % across * width, k // across * (height + 20)
            whole.paste(image.crop((0, 0, width, height)), (x, y + 20))
            ImageDraw.Draw(whole).text((x + 4, y + 1), title.split("#")[1], fill=(255, 230, 90), font=font)
        whole.save(Path(out) / f"状态-{name}.png")
    return [f"状态-{n}.png" for n in groups]


def before(folder, against, temporary):
    """改之前的工程。BASE：本地改过的界面取 SVN 里的，其余照现在的。"""
    if against != "BASE":
        return Path(against)
    folder = Path(folder).resolve()
    old = Path(temporary) / folder.name
    old.mkdir()
    for path in folder.glob("*.mhprefab"):
        one = subprocess.run(["svn", "cat", "-r", "BASE", f"{path}@"], capture_output=True)
        if one.returncode == 0:  # 没有的是新增的界面
            (old / path.name).write_bytes(one.stdout)
    return old


def regions(old, new):
    """两张图里看得出不同的地方：[(左, 上, 右, 下, 像素数)]，挨着的并成一块，大的在前。"""
    from PIL import ImageChops
    difference = ImageChops.difference(old.convert("RGB"), new.convert("RGB")).split()
    mask = ImageChops.lighter(ImageChops.lighter(*difference[:2]), difference[2]).point(lambda v: 255 if v > SEEN else 0)
    width, _ = mask.size
    cells = {}
    for i, v in enumerate(mask.tobytes()):
        if v:
            y, x = divmod(i, width)
            cells.setdefault((x // CELL, y // CELL), []).append((x, y))
    found = []
    while cells:
        todo, points = [next(iter(cells))], []
        while todo:
            x, y = todo.pop()
            if (x, y) in cells:
                points += cells.pop((x, y))
                todo += [(x + i, y + j) for i in (-1, 0, 1) for j in (-1, 0, 1)]
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        found.append((min(xs), min(ys), max(xs) + 1, max(ys) + 1, len(points)))
    return sorted((f for f in found if f[4] >= 12), key=lambda f: -f[4])


def contrast(old, new, titles, out):
    """改之前（左）和现在（右）拼成一张，差别框出来；位置按界面左上角算。"""
    from PIL import Image, ImageDraw
    out, result = Path(out), {}
    out.mkdir(parents=True, exist_ok=True)
    for title in titles:
        files = [Path(d) / f"{title}.png" for d in (old, new)]
        (out / f"{title}.png").unlink(missing_ok=True)
        if not all(f.is_file() for f in files):
            continue
        a, b = (Image.open(f).convert("RGB") for f in files)
        if not (found := regions(a, b)):
            continue
        sheet = Image.new("RGB", (a.width + b.width, max(a.height, b.height)))
        sheet.paste(a, (0, 0))
        sheet.paste(b, (a.width, 0))
        draw = ImageDraw.Draw(sheet)
        for x, y, right, bottom, _ in found:
            for shift in (0, a.width):
                draw.rectangle((x + shift - 2, y - 2, right + shift + 1, bottom + 1), outline=(255, 0, 0))
        sheet.save(out / f"{title}.png")
        result[title] = [{"at": [x - LEFT, y - TOP, r - x, d - y], "pixels": n} for x, y, r, d, n in found[:12]]
    return result


def shots(folder, out, jobs, tests=(), seconds=300, outside=None):
    folder, out = Path(folder).resolve(), Path(out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    page = "HT" if folder.name.startswith("M") else "PC"
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
        stage = Path(temporary) / ("_test_ht" if page == "HT" else "_test_pc")
        (stage / "ui").mkdir(parents=True)
        for f in [*folder.glob("*.mhprefab"), *map(Path, (outside or {}).values())]:
            shutil.copyfile(f, stage / "ui" / f.name)
        for f in jobs:
            f["png"] = (out / f"{f['name']}.png").as_posix()
            Path(f["png"]).unlink(missing_ok=True)
        own = folder / stage.name
        result, task = Path(temporary) / "result.json", Path(temporary) / "task.json"
        task.write_text(json.dumps({"page": page, "stage": stage.as_posix(), "tests": [Path(t).resolve().as_posix() for t in [own, *tests] if Path(t).is_dir()],
                                    "result": result.as_posix(), "first": (folder / jobs[0]["file"]).as_posix(), "seconds": seconds, "jobs": jobs}), encoding="utf-8")
        with open(Path(temporary) / "log.txt", "wb") as log:
            process = subprocess.Popen([str(PLAYER), str(Path(__file__).resolve()), "--inside", str(task)], cwd=CLIENT, stdout=log, stderr=log)
            end, state = time.time() + seconds, {}
            try:
                while time.time() < end and not state.get("done"):
                    gone = process.poll() is not None
                    try:
                        state = json.loads(result.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        pass
                    if gone:
                        break
                    time.sleep(0.3)
            finally:
                if process.poll() is None:
                    process.kill()  # 只关自己启动的
                process.wait()
        if not state.get("done") or state.get("error"):
            tail = (Path(temporary) / "log.txt").read_bytes()[-1500:].decode("utf-8", "replace")
            state["error"] = state.get("error") or f"预览客户端没有跑完：{tail}"
    result = state.get("shots", {})
    for j in jobs:
        one = result.setdefault(j["name"], {"errors": ["没有截到"], "missing": [], "waiting": True})
        if not Path(j["png"]).is_file() and not one["errors"]:
            one["errors"].append("没有截到")
    bad = [n for n, r in result.items() if r["errors"] or r["missing"] or r["waiting"]]
    report = {"ok": not bad and not state.get("error"), "error": state.get("error"), "problems": bad, "shots": result}
    (out / "预览.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    return report


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="用预览客户端给界面截图")
    parser.add_argument("--dir", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--only", nargs="*", default=[])
    parser.add_argument("--layout")
    parser.add_argument("--test", nargs="*", default=[], help="另外要读的 _test 目录，排在工程自己的后面")
    parser.add_argument("--against", help="改之前的工程目录，或 BASE（SVN 里的版本）：每个页签前后各截一张，标出差别")
    parser.add_argument("--states", action="store_true", help="代码会切的状态各截一张，按界面拼成 状态-<界面>.png")
    parser.add_argument("--seconds", type=int, default=300)
    args = parser.parse_args(argv)
    try:
        for need in (LAUNCH, PLAYER, CLIENT, Path(args.dir)):
            if not need.exists():
                raise ValueError(f"找不到 {need}")
        layout = json.loads(Path(args.layout).read_text(encoding="utf-8")) if args.layout else {}
        jobs, outside = plan(args.dir, layout, args.only, args.test)
        if not jobs:
            raise ValueError("工程里没有界面")
        tests = args.test + ([str(PACK)] if PACK.is_dir() else [])
        if args.states:
            jobs = each_state(args.dir, jobs)
            if not jobs:
                raise ValueError("这些界面没有代码会切的状态")
        if not args.against:
            report = shots(args.dir, args.out, jobs, tests, args.seconds, outside)
            if args.states:
                report["sheets"] = sheet(args.out, jobs)
        else:
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
                old = before(args.dir, args.against, temporary)
                if not old.is_dir():
                    raise ValueError(f"找不到 {old}")
                jobs = each_page(args.dir, jobs)
                past = each_page(old, [j for j in plan(old, layout, (), args.test)[0] if not args.only or j["name"] in args.only])
                own = Path(args.dir) / ("_test_ht" if Path(args.dir).name.startswith("M") else "_test_pc")
                report = shots(args.dir, args.out, jobs, tests, args.seconds, outside)
                earlier = shots(old, Path(args.out) / "改之前", past, [str(own), *tests], args.seconds, outside) if past else {"shots": {}, "error": None}
                titles = [j["name"] for j in jobs]
                report["changed"] = contrast(Path(args.out) / "改之前", args.out, titles, Path(args.out) / "对比")
                report["only_one_side"] = sorted({*titles} ^ {j["name"] for j in past})
                report["before_problems"] = {n: earlier["shots"][n] for n in earlier.get("problems", [])}
                if earlier["error"] or report["before_problems"]:
                    report.update(ok=False, error=report["error"] or earlier["error"])
        report["shots"] = {n: report["shots"][n] for n in report["problems"]}
    except (OSError, ValueError, KeyError) as error:
        report = {"ok": False, "error": str(error)}
    print(json.dumps(report, ensure_ascii=False, indent=1))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    if sys.argv[1:2] == ["--inside"]:
        play(sys.argv[2])
    else:
        sys.exit(main())
