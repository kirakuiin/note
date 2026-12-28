#!/usr/bin/env python3
"""用编辑器自带的预览客户端（游戏自己的界面代码）给一个工程的界面截图，不开编辑器、不保存源文件。流程见 references/ux-prefab.md。

  --dir 工程目录 --out 图片目录 [--only 界面 ...] [--layout 组合.json] [--test _test 目录 ...]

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
LAUNCH = EDITOR / "packages" / "nxgui_editor" / "launch_uipreview.pyc"
PLAYER = EDITOR / "packages" / "nxplayer_win32" / "python.exe"
SETTLE, MOVING, LIMIT, LEFT, TOP = 1.0, 3.0, 12.0, 40, 40  # 至少等几秒、有动画的加载完再等几秒、最多等几秒；界面左上角在图里的位置


# ---------- 预览客户端里运行 ----------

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
            def reset(self, *_):
                pass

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

        def images(data):
            for name in data.get("ObjList") or []:
                child = data[name + "Map"]
                yield from images(child)
                for value in child.values():  # 进度条、道具格、列表的图不在 Filename 里
                    if isinstance(value, str) and value.endswith(".tcp"):
                        yield value.replace("\\", "/")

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
                for piece in pieces:
                    fill(piece.ctrl, job["items"])
                for path in job["hide"]:
                    find(root.ctrl, path).hide(1)
                for path in job["show"]:
                    find(root.ctrl, path).hide(0)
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
        report = shots(args.dir, args.out, jobs, args.test + ([str(PACK)] if PACK.is_dir() else []), args.seconds, outside)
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
