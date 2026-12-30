#!/usr/bin/env python3
"""从用户登录过的浏览器里取 Figma 稿子：图层、画板图、原图，不用令牌，也不占接口额度。

用时启动一个独立配置目录的 Chrome（窗口在屏幕外）和 figma-cdp-bridge，取完都关掉，不碰日常浏览器。
首次使用或登录过期时运行 `python ux_figma.py login --link <稿子链接>`，在弹出的窗口里登录，登录后自动关闭。
只连接正常启动的可见浏览器，不用无窗口模式，也不改浏览器标识。
退出码：0 成功；1 失败。
"""
import argparse
import base64
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

sys.dont_write_bytecode = True

CHROME_PORT, BRIDGE_PORT = 9333, 9334
CHROME, BRIDGE = f"http://127.0.0.1:{CHROME_PORT}", f"http://127.0.0.1:{BRIDGE_PORT}"
BATCH = 20  # 原图每批张数
NOWHERE = "999999999:999999999"  # 找不存在的节点会让桥把全部页面加载进来，没加载的页取不到图层和原图


class FigmaError(Exception):
    """可直接显示的错误。"""


def browser_path():
    for name in ("Google/Chrome/Application/chrome.exe", "Microsoft/Edge/Application/msedge.exe"):
        for base in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            path = Path(os.environ.get(base) or "/nowhere") / name
            if path.is_file():
                return path
    raise FigmaError("没找到 Chrome 或 Edge")


def get(url, timeout=3):
    try:
        with urlopen(url, timeout=timeout) as response:
            return json.loads(response.read())
    except (URLError, OSError, ValueError):
        return None


def wait(check, seconds, message, step=0.5):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if value := check():
            return value
        time.sleep(step)
    raise FigmaError(message)


def images(node):
    """图层里用到的原图编号。"""
    found = {p["imageRef"] for p in [*(node.get("fills") or []), *(node.get("strokes") or [])] if p.get("imageRef")}
    return found.union(*(images(c) for c in node.get("children") or []))


def owner(port):
    """占着本机端口的进程编号；查不到返回空。"""
    try:
        listing = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, timeout=20).stdout.decode("ascii", "replace")
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return next((line.split()[-1] for line in listing.splitlines() if f"127.0.0.1:{port} " in line and "LISTENING" in line), "")


def busy(working):
    pid = owner(CHROME_PORT)
    how = f"taskkill /PID {pid}" if pid else "在任务管理器里关"
    if working:
        return f"另一个取稿一直没结束，稍后再试；确认没有在取稿时关掉它的浏览器：{how}"
    return f"上次取稿的浏览器没关掉，占着端口 {CHROME_PORT}；确认没有在取稿后关掉再试：{how}"


class Figma:
    """with Figma(文件 key, ~/.mhxy-workspace) as figma: figma.fills([...])"""

    def __init__(self, key, home, show=False):
        self.key, self.home, self.show, self.browser, self.bridge = key, Path(home), show, None, None

    def __enter__(self):
        exe = self.home / "bin" / "figma-cdp-bridge.exe"
        if not exe.is_file():
            raise FigmaError(f"没有取稿程序 {exe}：用 figma-cdp-bridge 源码 cargo build --release 后放到这里")
        free = lambda: not get(f"{CHROME}/json/version", 1)  # noqa: E731
        if not free():
            working = get(f"{BRIDGE}/status", 1)  # 取稿程序还在，是真有别的取稿；不在就只是浏览器没关掉
            wait(free, 300 if working else 15, busy(working), 2)
        # 后几个开关让窗口被挡住时照常加载，否则取图会一直等
        args = [f"--remote-debugging-port={CHROME_PORT}", "--remote-debugging-address=127.0.0.1",
                f"--user-data-dir={self.home / 'figma-chrome'}", "--no-first-run", "--no-default-browser-check",
                "--disable-extensions", "--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding",
                "--disable-background-timer-throttling", "--disable-features=CalculateNativeWinOcclusion",
                "--window-size=1100,800", "--window-position=" + ("80,60" if self.show else "-32000,-32000")]
        quiet = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
        try:
            self.browser = subprocess.Popen([str(browser_path()), *args, f"https://www.figma.com/design/{self.key}/"], **quiet)
            wait(lambda: get(f"{CHROME}/json/version"), 40, "浏览器没有启动")
            with open(exe.with_suffix(".log"), "wb") as log:  # 只留最近一次，取稿出错时看
                self.bridge = subprocess.Popen([str(exe), "serve", "--port", str(BRIDGE_PORT), "--browser-endpoint", CHROME, "--max-tabs", "1"],
                                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), stdin=subprocess.DEVNULL, stdout=log, stderr=log)
            wait(lambda: get(f"{BRIDGE}/status"), 30, "取稿程序没有启动")
            wait(self.signed_in, 600 if self.show else 20, "没有登录 Figma：运行 ux_figma.py login --link <稿子链接>", 2)
            wait(self.opened, 60, "稿子没有打开：确认登录的账号能看这份稿子", 1)
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *_):
        """只关自己启动的两个进程；浏览器先正常关闭，免得丢登录状态。"""
        if self.bridge:
            self.bridge.terminate()
        if self.browser and self.browser.poll() is None:
            subprocess.run(["taskkill", "/PID", str(self.browser.pid)], capture_output=True)
            try:
                self.browser.wait(15)
            except subprocess.TimeoutExpired:
                self.browser.kill()

    def signed_in(self):
        return ((get(f"{BRIDGE}/status", 10) or {}).get("cookie_status") or {}).get("has_credentials")

    def opened(self):
        paths = [urlparse(t.get("url", "")).path for t in get(f"{CHROME}/json/list") or [] if t.get("type") == "page"]
        return any(p.startswith(("/design/", "/file/")) and self.key in p for p in paths)

    def post(self, path, body, timeout=300):
        request = Request(BRIDGE + path, json.dumps({"file_key": self.key, **body}).encode(), {"Content-Type": "application/json"})
        try:
            with urlopen(request, timeout=timeout) as response:
                return json.loads(response.read())
        except HTTPError as error:
            raise FigmaError(f"取稿失败：HTTP {error.code} {error.read()[:200].decode('utf-8', 'replace')}") from None
        except (URLError, OSError, ValueError) as error:
            raise FigmaError(f"取稿失败：{type(error).__name__}") from None

    def load_pages(self):
        try:
            self.post("/nodes", {"node_id": NOWHERE, "depth": 0})
        except FigmaError as error:
            if "not found" not in str(error).lower():  # 找不到是预期的，只为加载页面；别的错要报
                raise

    def document(self):
        """整份稿子，结构同官方接口的 file.json。没有修改时间，用取稿时间代替。"""
        self.load_pages()
        data = self.post("/nodes", {"node_id": "0:0", "depth": -1})
        return {"document": data["document"], "components": data.get("components") or {}, "componentSets": data.get("component_sets") or {},
                "name": data.get("file_name"), "version": data.get("node_digest"),
                "lastModified": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}

    def boards(self, ids, scale):
        """逐个给出 (画板编号, PNG)；画板很大，一张一张导。先读一遍图层和原图：界面引用的组件没加载就导会缺一块，也不报错。"""
        self.load_pages()
        for board in ids:
            layers = self.post("/nodes", {"node_id": board, "depth": -1}).get("document") or {}
            self.fills(sorted(images(layers)))
            data = self.post("/export", {"node_ids": [board], "scale": scale})
            if board not in (data.get("images") or {}):
                raise FigmaError(f"没有导出画板 {board}")
            yield board, base64.b64decode(data["images"][board])

    def fills(self, refs):
        """{图片编号: 原图}；稿子里已经没有的图不在结果里。"""
        found, left = {}, list(refs)
        for again in (False, True):
            if again and left:
                self.load_pages()
            for i in range(0, len(left), BATCH):
                images = self.post("/fills", {"image_refs": left[i:i + BATCH]}, 120).get("images") or {}
                found.update((ref, base64.b64decode(data)) for ref, data in images.items())
            left = [ref for ref in left if ref not in found]
        return found


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="登录取稿用的浏览器")
    parser.add_argument("action", choices=["login"])
    parser.add_argument("--link", required=True, help="任意一份有权限的稿子链接")
    parser.add_argument("--home", default=str(Path.home() / ".mhxy-workspace"))
    args = parser.parse_args(argv)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import ux_split
    try:
        key, _ = ux_split.parse_link(args.link)
        with Figma(key, args.home, show=True):
            pass
    except (FigmaError, ux_split.UxError, OSError) as error:
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False))
        return 1
    print(json.dumps({"ok": True, "login": "已登录，窗口已关闭"}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
