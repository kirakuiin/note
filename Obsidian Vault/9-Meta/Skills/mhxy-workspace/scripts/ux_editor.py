#!/usr/bin/env python3
"""通过界面编辑器做转换和截图，过程中的提示弹窗自动应答。要先打开编辑器；流程见 references/ux-prefab.md。

  convert  旧格式（.json、.py）转 prefab，或把 PC 的 prefab 转成互通端初版；不覆盖已有文件，来源不动。
  shot     截图存成 PNG，看完切回原来打开的文件。
  call     调用编辑器的任一工具，参数是 JSON；打开、设工作文档、保存都用它：直接调 MCP 弹了窗没人关，编辑器的服务会断。
  save()   给别的脚本用：改工程里的 prefab 一律用它写。直接写的话，文件在编辑器里开着就会弹「被外部更改」并卡住编辑器。

过程中的弹窗全部自动关掉：提示直接确认，有选择的按 answer() 选不覆盖、不删除、不同步的那个，内容和选择都记在 popups。
实在关不掉的才列在 blocked。退出码：0 成功；1 失败、有文件没转成，或有弹窗关不掉。
"""
import argparse
import ast
import base64
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time
import urllib.error
import urllib.request

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ux_prefab as prefab  # noqa: E402
import ux_split as ux  # noqa: E402

URL = os.environ.get("NEOX_EDITOR_URL", "http://127.0.0.1:9427/mcp")

# 在编辑器进程里运行；TASK 由外面填。弹窗会开自己的事件循环，只有 QTimer 还能跑，所以应答放在定时器里。
INSIDE = r'''# -*- coding: utf-8 -*-
import asyncio, json, os, sys, time, traceback
TASK = json.loads(%r)
STATE = {"popups": [], "blocked": None, "results": {}, "done": False}

def write():
    temporary = TASK["state"] + ".tmp"
    for _ in range(20):  # 外面正在读时替换会失败，等一下再试；任务已撤掉就不写了
        try:
            with open(temporary, "w", encoding="utf-8") as f:
                json.dump(STATE, f, ensure_ascii=False)
            os.replace(temporary, TASK["state"])
            return
        except PermissionError:
            time.sleep(0.02)
        except FileNotFoundError:
            return

def answer(labels, text="", unsaved=(), discard=()):
    """选哪个按钮：只有一个就点它；否则按顺序选第一个有的；都没有返回 None，直接关窗口。

    文件被外部更改时重新打开，否则编辑器留着旧内容，之后一保存就把新内容盖掉；里面有没保存的改动才忽略。
    discard 是用户同意放弃改动的文件：问要不要保存时选不保存，其他文件一律取消。
    """
    if len(labels) == 1:
        return 0
    if "被外部更改" in text and not any(name in text for name in unsaved):
        for i, label in enumerate(labels):
            if "重新打开" in label:
                return i
    if "是否保存" in text and any(name in text for name in discard):
        for i, label in enumerate(labels):
            if label.replace("&", "").strip().lower().startswith(("不保存", "放弃", "discard", "don't save", "否", "no")):
                return i
    for wanted in ("不改", "直接保存", "强制保存", "30分钟后", "否", "no", "取消", "cancel", "忽略", "关闭", "知道了"):
        for i, label in enumerate(labels):
            if label.replace("&", "").strip().lower().startswith(wanted):
                return i
    return None

def unsaved():
    try:
        documents = sys.modules["nxconverter.pencil2nxgui.processor"].EditContext.instance().documents
        return [os.path.basename(str(d.document_physical_path)) for d in documents.document_list if d.is_modified()]
    except Exception:  # 查不到就当都没保存，宁可忽略；操作前已经查过没有的才重新打开
        return [] if TASK.get("clean") else [""]

def native():
    """编辑器弹出的系统窗口（选文件之类），Qt 看不到。"""
    import ctypes
    from ctypes import wintypes
    user, found = ctypes.windll.user32, []
    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(window, _):
        pid, name = wintypes.DWORD(), ctypes.create_unicode_buffer(300)
        user.GetWindowThreadProcessId(window, ctypes.byref(pid))
        user.GetClassNameW(window, name, 300)
        if pid.value == os.getpid() and name.value == "#32770" and user.IsWindowVisible(window):
            user.GetWindowTextW(window, name, 300)
            found.append((window, name.value))
        return True
    user.EnumWindows(each, 0)
    return found

def guard():
    import ctypes
    from PyQt5 import QtCore, QtWidgets
    app = QtWidgets.QApplication.instance()
    timer, end, last = QtCore.QTimer(app), time.time() + TASK["seconds"], {"key": None, "count": 0}
    def seen(key, text, choice):
        """同一个弹窗第几次看到；第一次记下来。"""
        if last["key"] != key:
            last.update(key=key, count=0)
            STATE["popups"].append({"text": text, "choice": choice})
            write()
        last["count"] += 1
        blocked = text if last["count"] > 20 else None
        if blocked != STATE["blocked"]:
            STATE["blocked"] = blocked
            write()
        return last["count"]
    def tick():
        if not os.path.exists(TASK["state"]) or time.time() > end:  # 任务撤掉就停，不影响用户自己的窗口
            timer.stop()
            timer.deleteLater()
            return
        box, windows = app.activeModalWidget(), native()
        if windows:
            window, title = windows[0]
            if seen(window, title, "关闭窗口") == 1:
                ctypes.windll.user32.PostMessageW(window, 0x10, 0, 0)
        elif box is not None:
            text = " ".join(t for t in [box.windowTitle()] + [w.text() for w in box.findChildren(QtWidgets.QLabel) if w.isVisible()]
                            + [w.toPlainText() for w in box.findChildren(QtWidgets.QTextEdit) if w.isVisible()] if t)
            buttons = [b for b in box.findChildren(QtWidgets.QPushButton) if b.isVisible() and b.isEnabled() and b.text().strip()]
            index = answer([b.text() for b in buttons], text, [n for n in unsaved() if n not in TASK.get("discard", ())], TASK.get("discard", ()))
            count = seen((id(box), text), text, "关闭窗口［%%s］" %% "、".join(b.text() for b in buttons) if index is None else buttons[index].text())
            # 点击放到下一轮执行：按钮可能再弹一个窗口，不能把定时器自己占住
            if index is not None and count == 1:
                QtCore.QTimer.singleShot(0, buttons[index].click)
            elif count in (1, 6):
                QtCore.QTimer.singleShot(0, getattr(box, "reject", box.close))
        elif last["key"] is not None:
            last["key"] = None
            if STATE["blocked"]:
                STATE["blocked"] = None
                write()
    timer.timeout.connect(tick)
    timer.start(150)

async def convert(job):
    if job["kind"] == "close":
        documents = sys.modules["nxconverter.pencil2nxgui.processor"].EditContext.instance().documents
        for document in list(documents.document_list):
            if str(document.document_physical_path).replace("\\", "/").lower() == job["target"].lower() and not document.is_modified():
                documents.close_scene(document)
        return ""
    pencil = sys.modules["nxgui_editor.mhui.mh_prefab_pencil_convert"]
    if job["kind"] == "pc":
        platform = sys.modules["nxgui_editor.mhui.mh_platform_convert"]
        documents = platform.EditContext.instance().documents
        document = documents.open_document(job["source"])
        if document is None:
            raise RuntimeError("编辑器打不开来源")
        try:
            documents.set_current_scene(document)
            folder, name = os.path.split(job["target"])
            document.document_path = document.document_physical_path = folder + "/" + name[1:]  # 转换器自己会加 M
            settings = platform.MHPlatformConvertSettings()
            converter = type(getattr(platform, "__mh_platform_convertors")[settings.platform_convert_type])()
            await converter.process_src_document(settings, document)
            document.save()
        finally:
            documents.close_scene(document)
        return ""
    class Log(object):
        def output(self, *a, **k):
            pass
    if job["kind"] == "json":
        data = await pencil.PencilMHPrefabConverter(Log()).get_mhjson_data(job["source"])
    else:
        with open(job["source"], encoding="utf-8") as f:
            data = json.load(f)
    data["platform"] = job["page"]
    from nxconverter.pencil2nxgui.processor import EditContext, PencilFileProcessor
    processor = PencilFileProcessor(Log(), job["target"], job["target"])
    message, documents = "", EditContext.instance().documents
    try:
        await processor.process(data)
    except Exception as error:
        # 内容转完后才报的提示（如编辑器自带模板重名），会让编辑器跳过保存；文档建出来了就照样保存，提示带回去
        message = str(error).strip()
        if type(error).__name__ != "PencilConvertException" or processor.document is None:
            if processor.document is not None:
                documents.close_scene(processor.document)
            raise
    processor.document.force_saveas = False
    processor.document.save()
    documents.close_scene(processor.document)
    return message

async def run():
    for job in TASK["jobs"]:
        try:
            STATE["results"][job["target"]] = {"message": await convert(job)}
        except BaseException:
            STATE["results"][job["target"]] = {"error": traceback.format_exc()[-1500:]}
        write()
    STATE["done"] = True
    write()

def test():
    write()
    guard()
    if TASK["jobs"]:
        asyncio.ensure_future(run())
'''


def running():
    """编辑器的窗口还在不在：弹窗卡久了它的 MCP 服务会断，窗口却还开着。"""
    import ctypes
    from ctypes import wintypes
    user, found = ctypes.windll.user32, []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(window, _):
        title = ctypes.create_unicode_buffer(500)
        user.GetWindowTextW(window, title, 500)
        if user.IsWindowVisible(window) and "NeoX Game Editor" in title.value:
            found.append(title.value)
        return True
    user.EnumWindows(each, 0)
    return bool(found)


def call(tool, timeout=60, **arguments):
    """调用编辑器的工具，返回文字结果；工具报错时抛出。"""
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}).encode()
    request = urllib.request.Request(URL, body, {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            text = response.read().decode("utf-8")
    except TimeoutError:
        raise ux.UxError(f"编辑器 {timeout} 秒没有返回：{tool}") from None
    except (urllib.error.URLError, ConnectionError) as error:
        if running():
            raise ux.UxError("编辑器开着，但它的 MCP 服务断了：请用户存好改动，关掉重开编辑器") from None
        raise ux.UxError(f"连不上界面编辑器（{URL}），先打开编辑器：{error}") from None
    reply = json.loads(text[text.index("data:") + 5:] if text.lstrip().startswith("event:") else text)
    if "error" in reply:
        raise ux.UxError(f"{tool}：{reply['error'].get('message')}")
    content = "\n".join(c.get("text", "") for c in reply["result"]["content"])
    if reply["result"].get("isError"):
        raise ux.UxError(f"{tool}：{content}")
    return content


class Session:
    """一次操作：在编辑器里装上弹窗应答，结束时撤掉并删掉留下的脚本。"""

    def __init__(self, jobs=(), seconds=120, discard=(), clean=False):
        """clean：已经查过，要动的文件在编辑器里都没有没保存的改动。"""
        self.discard, self.clean = list(discard), clean
        self.folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.state, self.jobs, self.seconds, self.copied = Path(self.folder.name) / "state.json", list(jobs), seconds, None

    def __enter__(self):
        script = Path(self.folder.name) / "ux_editor_task.py"
        task = {"state": self.state.as_posix(), "jobs": self.jobs, "seconds": self.seconds + 30, "discard": self.discard, "clean": self.clean}
        script.write_text(INSIDE % json.dumps(task), encoding="utf-8")
        try:
            result = json.loads(call("test.run_py", path=script.as_posix()))
            self.copied = result.get("copied_file")
            if not result.get("success"):
                raise ux.UxError(f"编辑器里的脚本没跑起来：{(result.get('traceback') or '')[-800:]}")
        except BaseException:
            self.__exit__()
            raise
        return self

    def read(self):
        for _ in range(20):
            try:
                return json.loads(self.state.read_text(encoding="utf-8"))
            except PermissionError:  # 编辑器正在写
                time.sleep(0.02)
        raise ux.UxError("读不到编辑器的进度")

    def wait(self):
        """等转换结束；有弹窗关不掉超过 5 秒就不再等。"""
        end, stuck = time.time() + self.seconds, None
        while time.time() < end:
            state = self.read()
            if state["done"]:
                break
            stuck = (stuck or time.time()) if state["blocked"] else None
            if stuck and time.time() - stuck > 5:
                break
            time.sleep(0.3)
        return self.read()

    def __exit__(self, *_):
        for _ in range(20):  # 删掉进度文件，编辑器里的应答就停
            try:
                self.state.unlink(missing_ok=True)
                break
            except PermissionError:
                time.sleep(0.02)
        if self.copied and Path(self.copied).name.startswith("ux_editor_task_"):
            Path(self.copied).unlink(missing_ok=True)
        self.folder.cleanup()


def documents():
    """编辑器里开着的文件；编辑器没开返回 None，开着却连不上时抛出。"""
    try:
        return json.loads(call("document.list"))
    except ux.UxError as error:
        if "连不上" not in str(error):
            raise
        return None


def in_folder(listed, folder):
    """开着的文件里属于这个工程目录的。"""
    return [d for d in listed or () if Path(str(d.get("path")).replace("\\", "/")).parent.name.lower() == Path(folder).name.lower()]


def reloaded(session, seconds):
    """文件在外面改过之后，等编辑器的弹窗都应答完，返回处理掉的弹窗。"""
    end, state = time.time() + 5, {}
    while time.time() < end:  # 设成自动载入的文件不弹窗
        state = session.read()
        if state["popups"] and not state["blocked"]:
            break
        time.sleep(0.2)
    call("document.list", timeout=seconds)  # 能返回说明弹窗都关了
    return session.read()


def untouched(files):
    """写之前确认磁盘上还是读进来时的样子，中间被别人改过（拉取、另一个会话）就不写。"""
    def text(path):
        try:
            return path.read_bytes().decode("utf-8-sig")
        except (OSError, ValueError):
            return None
    if wrong := [p.name for p in files if p.resolve() in ux.READ and text(p) != ux.READ[p.resolve()]]:
        raise ux.UxError(f"读进来以后被别人改过，没有写，重新读取再改：{'、'.join(wrong)}")


def save(files, seconds=15, discard=()):
    """把 {路径: 字节} 写进工程，编辑器里开着的跟着重新载入，返回处理掉的弹窗。

    弹窗出来后编辑器就不响应调用了，所以应答要在写之前装好。编辑器里有没保存改动的文件不写；
    用户同意放弃的，把文件名写进 discard，只对这几个生效。编辑器开着却连不上时也不写：查不到它开着哪些文件。
    用 ux_prefab.load 读过的，磁盘上的内容和读的时候不同也不写。
    """
    files = {Path(p): data for p, data in files.items()}

    def write():
        untouched(files)
        for path, data in files.items():
            path.write_bytes(data)
            if path.resolve() in ux.READ:
                ux.READ[path.resolve()] = data.decode("utf-8-sig")
    listed = documents()
    if listed is None:  # 编辑器没开
        write()
        return []
    opened = [d for d in listed if any(str(d.get("path")).replace("\\", "/").lower().endswith(f"{p.parent.name}/{p.name}".lower()) for p in files)]
    if busy := [Path(d["path"]).name for d in opened if d.get("is_modified") and Path(d["path"]).name not in discard]:
        raise ux.UxError(f"编辑器里有没保存的改动，先保存或放弃：{'、'.join(busy)}")
    if not opened:
        write()
        return []
    before = current()
    with Session(seconds=seconds, discard=discard, clean=True) as session:
        write()
        reloaded(session, seconds)
        if before and current() != before:  # 重新打开会切走用户正在看的文件
            call("document.open_mhprefab", file_path=before)
        state = session.read()
    if state["blocked"]:
        raise ux.UxError(f"文件已写，但编辑器的弹窗关不掉：{state['blocked']}")
    return state["popups"]


# ---------- convert ----------

def full_image(name, styles):
    """旧文件的通用底图、按钮只写名字，编辑器会转成不存在的路径；补成 vstyle 下的完整路径，找不到或不唯一返回 None。"""
    found = {p.parent.name for pattern in (f"*/{name}.png", f"*/{name}0000.png") for p in styles.glob(pattern)}
    return f"vstyle/{found.pop()}/{name}.tcp" if len(found) == 1 else None


def nest(path, page="HT", missing=None):
    """把 .py 格式的界面（每个控件一个顶层变量）按 ObjList 整理成一层套一层，图片补全路径；补不出的记进 missing。"""
    styles = path.resolve().parents[2] / page.lower() / "wzife" / "vstyle"
    maps = {t.id: ast.literal_eval(n.value) for n in ast.parse(path.read_bytes()).body if isinstance(n, ast.Assign)
            for t in n.targets if isinstance(t, ast.Name) and t.id.endswith("Map")}
    if "MainMap" not in maps:
        raise ux.UxError(f"{path.name} 不是界面文件，没有 MainMap")

    def visit(control):
        for name in control.get("ObjList") or []:
            child = control.get(f"{name}Map") or maps.get(f"{name}Map")
            if child is None:
                raise ux.UxError(f"{path.name} 里没有控件 {name}")
            child = dict(child)
            image = child.get("Filename")
            if image and isinstance(image, str) and "/" not in image and not image.endswith(".tcp"):
                child["Filename"] = full_image(image, styles) or image
                if child["Filename"] == image and missing is not None:
                    missing.append(f"{path.stem}/{name}：{image}")
            control[f"{name}Map"] = visit(child)
        return control
    return {"Animation": {}, "AnimationList": [], "MainMap": visit(dict(maps["MainMap"]))}


def prepare(source, target, page, folder, missing=None):
    """认出来源的格式，返回给编辑器的任务；来源一律用副本，不碰原文件。"""
    copy = folder / f"{target.stem}{source.suffix}"
    if source.suffix == ".mhprefab":
        mode = prefab.load(source)[0]["mhxy_data"].get("ResourceMode")
        if page != "HT" or mode == "HT":
            raise ux.UxError(f"{source.name} 是{'互通端' if mode == 'HT' else ' PC '}的 prefab，不用转换，用 ux_prefab.py copy")
        kind = "pc"
        shutil.copyfile(source, copy)
    elif source.suffix == ".py":
        kind, copy = "map", copy.with_suffix(".json")
        copy.write_text(json.dumps(nest(source, page, missing)), encoding="utf-8")
    elif source.suffix == ".json":
        data = json.loads(source.read_text(encoding="utf-8-sig"))
        if isinstance(data, list):  # 最早的格式编辑器不认，游戏实际加载的是同名 .py
            twin = source.parent.parent / "game_py_ui" / f"{source.stem}.py"
            if not twin.is_file():
                raise ux.UxError(f"{source.name} 是最早的 json 格式，编辑器不认；改用同名的 .py")
            return prepare(twin, target, page, folder, missing)
        kind = "map" if "MainMap" in data else "json"
        shutil.copyfile(source, copy)
    else:
        raise ux.UxError(f"不支持 {source.suffix}")
    return {"kind": kind, "source": copy.as_posix(), "target": target.as_posix(), "page": page}


def current():
    try:
        return json.loads(call("document.current")).get("document_path")
    except (ux.UxError, ValueError):
        return None


def convert(sources, folder, page, seconds):
    folder = Path(folder).resolve()
    if not folder.is_dir():
        raise ux.UxError(f"目标工程目录不存在：{folder}；放哪里先问用户")
    pairs = [s.rpartition("=")[::2] for s in sources]
    if not all(a and b for a, b in pairs):
        raise ux.UxError("--source 要写成 来源文件=新文件名")
    if page == "HT" and not all(re.match(r"M\d{4}", b) for _, b in pairs):
        raise ux.UxError("互通端的文件名要以 M 加年份开头")
    targets = [folder / f"{b}.mhprefab" for _, b in pairs]
    if taken := [t.name for t in targets if t.exists()]:
        raise ux.UxError(f"目标已有同名文件，不覆盖：{'、'.join(taken)}")
    before, missing = current(), []
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
        jobs = [prepare(Path(a), t, page, Path(temporary), missing) for (a, _), t in zip(pairs, targets)]
        with Session(jobs, seconds) as session:
            state = session.wait()
    if before and not state["blocked"]:
        call("document.open_mhprefab", file_path=before)
    made = [t for t in targets if t.is_file()]
    result = {"made": [t.name for t in made], "failed": {t.name: state["results"].get(t.as_posix(), {}).get("error", "没有转完") for t in targets if t not in made},
              "messages": sorted({r["message"] for r in state["results"].values() if r.get("message")}), "images_not_found": missing, "popups": state["popups"], "blocked": state["blocked"]}
    checked = prefab.check(folder, [t.name for t in made]) if made else {"problems": []}
    return {"ok": not result["failed"] and not state["blocked"], **result, "check": checked["problems"]}


# ---------- shot、call ----------

def guarded(tool, seconds, **arguments):
    with Session(seconds=seconds) as session:
        try:
            wanted = str(arguments.get("identifier") or "").replace("\\", "/")
            if tool == "document.set_working_document" and wanted:  # 没开着的文件它不会打开，而是弹选文件窗口
                opened = [str(d.get("path")).replace("\\", "/") for d in json.loads(call("document.list", seconds))]
                if not any(wanted.lower().endswith(p.lower()) or p.lower().endswith("/" + wanted.lower()) for p in opened if p):
                    call("document.open_mhprefab", seconds, file_path=wanted)
            text = call(tool, seconds, **arguments)
        except ux.UxError as error:
            state = session.read()
            closed = "、".join(p["text"] for p in state["popups"])
            raise ux.UxError(f"{error}" + (f"；停在弹窗：{state['blocked']}" if state["blocked"] else f"；关掉了弹窗：{closed}" if closed else "")) from None
        return text, session.read()["popups"]


def shot(file, out, seconds):
    before, tabs, target = current(), len(json.loads(call("document.list"))), Path(file).resolve().as_posix()
    _, popups = guarded("document.open_mhprefab", seconds, file_path=target)
    image = json.loads(call("screenshot.document", seconds))
    Path(out).write_bytes(base64.b64decode(image["base64"]))
    if len(json.loads(call("document.list"))) > tabs:  # 原来没开着的，看完关掉
        with Session([{"kind": "close", "target": target}], seconds) as session:
            session.wait()
    if before:
        call("document.open_mhprefab", file_path=before)
    return {"ok": True, "picture": str(Path(out).resolve()), "size": [image["width"], image["height"]], "popups": popups}


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="通过界面编辑器转换和截图")
    parser.add_argument("--seconds", type=int, default=120, help="最多等多久")
    sub = parser.add_subparsers(dest="action", required=True)
    one = sub.add_parser("convert", help="旧格式转 prefab，或 PC 转互通端")
    one.add_argument("--source", nargs="+", required=True, metavar="来源文件=新文件名")
    one.add_argument("--dir", required=True, help="自己的工程目录")
    one.add_argument("--page", choices=("PC", "HT"), required=True)
    two = sub.add_parser("shot", help="截图")
    two.add_argument("--file", required=True)
    two.add_argument("--out", required=True)
    three = sub.add_parser("call", help="调用编辑器工具")
    three.add_argument("tool")
    three.add_argument("arguments", nargs="?", default="{}")
    args = parser.parse_args(argv)
    try:
        if args.action == "convert":
            result = convert(args.source, args.dir, args.page, args.seconds)
        elif args.action == "shot":
            result = shot(args.file, args.out, args.seconds)
        else:
            text, popups = guarded(args.tool, args.seconds, **json.loads(args.arguments))
            result = {"ok": True, "result": text, "popups": popups}
    except (ux.UxError, OSError, ValueError, SyntaxError) as error:
        result = {"ok": False, "error": str(error)}
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
