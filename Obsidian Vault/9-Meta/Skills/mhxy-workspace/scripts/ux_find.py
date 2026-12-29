#!/usr/bin/env python3
"""在已有的界面工程里找现成的搭法：同类控件怎么配、某张图别人怎么用、哪个界面有同样的文字。只读，不用开编辑器。

  python ux_find.py [--type GroupButton] [--image 分割线] [--text 领取奖励] [--name Tab] [--page PC|HT] [--since 2025] [--limit 10]

条件写几个就要同时符合几个；--type 是运行时类型（Button、GroupButton、ScrollPanel、RichLabel、Progress…）。
只搜名字里带年份、不早于 --since（默认去年）的工程，新的在前，每个界面最多列 2 处、每个工程最多 3 处。一般几秒，P 盘没缓存时第一次会慢些。
结果里 file 是界面文件，control 是控件路径；看中的用 ux_prefab.py copy 拷，或照着 set 里的参数配。
退出码：0 找到；1 没找到或没跑成。
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

PROJECTS = Path(os.environ.get("MHXY_PENCIL_RES", r"P:\pencil_res")) / "project"
SKIP = re.compile(r"demo|test|template", re.I)  # 试验和模板工程不能当范例
PICTURES = ("Filename", "FrontImg", "Bck", "BkImg", "MaskFilepath", "DefImg", "Icon")
WORDS = ("Text", "PreText", "Title")
SHOWN = (*PICTURES, *WORDS, "Flag", "GridInfo", "GridLocal", "Font", "Color", "EdgeLen", "EdgeColor", "Align", "StaticStyle", "Num", "BtnWidth", "Inter",
         "Direction", "Cols", "Gap", "ItemWidth", "ItemHeight", "Scroll", "SrlBar", "UIName")


def year(name):
    return max(map(int, re.findall(r"(?<!\d)20[1-4]\d", name)), default=0)


def projects(since, base=PROJECTS):
    """新的在前。"""
    found = [(year(e.name), e.path) for e in os.scandir(base) if e.name.endswith(".nxgui") and year(e.name) >= since and not SKIP.search(e.name)]
    return [Path(p) for _, p in sorted(found, key=lambda f: (-f[0], f[1]))]


def spellings(word):
    """文件里的中文有的直接写，有的写成 \\uXXXX，两种都要搜。"""
    return list(dict.fromkeys((word, json.dumps(word)[1:-1])))


def holding(folders, word):
    """含有这个词的界面文件，按 folders 的顺序。没有 rg 时全部返回，后面逐个打开看。"""
    tool = shutil.which("rg")

    def look(some):
        command = [tool, "-l", "-i", "-F", "--no-messages", "--glob", "*.mhprefab", *(a for s in spellings(word) for a in ("-e", s)), "--", *map(str, some)]
        return subprocess.run(command, capture_output=True, timeout=120).stdout.decode("utf-8", "replace").splitlines()
    if not tool:
        return [f for folder in folders for f in sorted(folder.glob("*.mhprefab"))]
    with ThreadPoolExecutor(4) as pool:  # 分批：命令行长度有限，P 盘同时读也更快
        lines = [line for part in pool.map(look, [folders[i:i + 60] for i in range(0, len(folders), 60)]) for line in part]
    order = {str(f).lower(): i for i, f in enumerate(folders)}
    return sorted((Path(line) for line in lines if line), key=lambda f: (order.get(str(f.parent).lower(), len(order)), f.name))


def controls(main, where=""):
    """运行时数据里的 [(控件路径, 控件)]。"""
    where = f"{where}/{main.get('Name', '')}".lstrip("/")
    yield where, main
    for child in main.get("ObjList") or []:
        if isinstance(main.get(f"{child}Map"), dict):
            yield from controls(main[f"{child}Map"], where)


def fits(control, wanted):
    def has(word, keys):
        return any(word.lower() in str(control.get(k) or "").replace("\\", "/").lower() for k in keys)
    return ((not wanted.get("type") or str(control.get("Type", "")).lower() == wanted["type"].lower())
            and (not wanted.get("image") or has(wanted["image"].replace("\\", "/"), PICTURES))
            and (not wanted.get("text") or has(wanted["text"], WORDS)) and (not wanted.get("name") or has(wanted["name"], ("Name",))))


def search(wanted, page=None, since=None, limit=10, base=PROJECTS, each=2):
    folders = projects(since or date.today().year - 1, base)
    if page:
        folders = [f for f in folders if f.name.startswith("M") == (page.upper() == "HT")]
    word = max((w for w in (wanted.get("image"), wanted.get("text"), wanted.get("name")) if w), key=len, default=wanted.get("type"))
    files, found = holding(folders, word) if folders else [], []

    def read(path):
        try:
            main = json.loads(path.read_text(encoding="utf-8-sig")).get("mhxy_data", {}).get("MainMap") or {}
        except (OSError, ValueError, AttributeError):
            return []
        return [(path, where, c) for where, c in controls(main) if fits(c, wanted)][:each]
    with ThreadPoolExecutor(8) as pool:
        for i in range(0, len(files), 16):  # 够数就停，不把剩下的都读完
            for hit in (hit for hits in pool.map(read, files[i:i + 16]) for hit in hits):
                if sum(f[0].parent == hit[0].parent for f in found) < 3:
                    found.append(hit)
            if len(found) >= limit:
                break
    return {"ok": bool(found), "projects": len(folders), "files": len(files), "found": [
        {"file": path.as_posix(), "control": where, "type": c.get("Type"), "size": [c.get("Width"), c.get("Height")],
         "set": {k: c[k] for k in SHOWN if c.get(k) not in (None, "", [], 0)}} for path, where, c in found[:limit]]}


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="在已有界面工程里找现成的搭法")
    for name, text in (("type", "控件的运行时类型"), ("image", "图片路径里的字"), ("text", "界面上的文字"), ("name", "控件名里的字")):
        parser.add_argument(f"--{name}", help=text)
    parser.add_argument("--page", choices=("PC", "HT"))
    parser.add_argument("--since", type=int, help="不早于哪一年的工程，默认去年")
    parser.add_argument("--limit", type=int, default=10)
    args = parser.parse_args(argv)
    wanted = {k: getattr(args, k) for k in ("type", "image", "text", "name") if getattr(args, k)}
    try:
        if not wanted:
            raise ValueError("至少写一个条件：--type、--image、--text、--name")
        result = search(wanted, args.page, args.since, args.limit)
        if not result["ok"]:
            result["error"] = "没找到；放宽条件，或用 --since 往前推几年"
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        result = {"ok": False, "error": str(error)}
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
