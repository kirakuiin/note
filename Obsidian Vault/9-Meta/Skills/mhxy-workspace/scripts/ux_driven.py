"""界面代码会改哪些控件：文字、图片、显隐。样式比对用它区分“程序填的”和“prefab 做错的”，只读代码，不运行。"""
from functools import lru_cache
from pathlib import Path
import re
import shutil
import subprocess

CALLS = {"set_text": "文字", "set_image": "图片", "set_file": "图片", "hide": "显隐", "set_coord": "位置", "resize": "位置", "set_title": "标题"}
CALL = re.compile(r"(?:getattr\([^()]*?f?[\"']([A-Za-z]+)(?:%d|\{[^}]*\})[\"'][^\n]*?\)|\b(\w+))\s*\.\s*(" + "|".join(CALLS) + r")\(\s*(f?[\"']#)?")
MADE = re.compile(r"[\w.]+\s*=\s*\[\s*getattr\([^()]*?f?[\"']([A-Za-z]+)(?:%d|\{[^}]*\})[\"']")  # 成排的控件先收进列表再逐个设


def bare(name):
    """界面名去掉 M 前缀和扩展名：两端代码里写的都是同一个名字。"""
    return re.sub(r"^M(?=\d)|\.mhprefab$", "", name)


@lru_cache(None)
def mentions(root, project):
    """项目里写到这个工程的代码：{文件: 内容}。"""
    tool = shutil.which("rg")
    if not tool:
        return {}
    found = subprocess.run([tool, "-l", "-F", "--no-messages", "--glob", "*.py", "--", f"{project}_", str(root)], capture_output=True, timeout=120)
    return {Path(p).name: Path(p).read_text(encoding="utf-8", errors="replace") for p in found.stdout.decode("utf-8", "replace").splitlines()}


def classes(text):
    """顶层的类：{类名: (基类文字, 内容)}。"""
    parts = re.split(r"(?m)^(?=class \w)", text)[1:]
    return {m[1]: (m[2] or "", re.split(r"(?m)^(?=[^\s#)\]}])", p[len(m[0]):], maxsplit=1)[0]) for p in parts if (m := re.match(r"class (\w+)\s*(?:\(([^)]*)\))?:", p))}


def read(text):
    """一段代码改的控件：{控件的代码名: {"文字", "图片", ...}}；成排的写成 rblNum*。写死颜色的文字另记“颜色”。"""
    found = {}
    for row, name, call, tint in CALL.findall(text):
        found.setdefault(row + "*" if row else name, set()).update({CALLS[call], *(["颜色"] if tint else [])})
    for row in MADE.findall(text):
        found.setdefault(row + "*", set()).update(("文字", "图片", "显隐"))
    return found


@lru_cache(None)
def driven(root, prefab):
    """(这个界面自己的类改的控件, 同一批代码里改的全部控件)；后者给列表项用，它们常是单独的类。"""
    name = bare(Path(prefab).name)
    own, every = {}, {}
    for text in mentions(root, name.split("_")[0]).values():
        if name not in text:
            continue
        for k, v in read(text).items():
            every.setdefault(k, set()).update(v)
        there = classes(text)
        todo = [c for c, (_, body) in there.items() if re.search(rf"[\"']M?{re.escape(name)}(?:\.mhprefab)?[\"']", body)]
        done = set()
        while todo:
            one = todo.pop()
            if one in done:
                continue
            done.add(one)
            bases, body = there[one]
            todo += [b for b in re.findall(r"\w+", bases) if b in there]
            for k, v in read(body).items():
                own.setdefault(k, set()).update(v)
    return own, every


def touched(root, path, kind, prefab, listed=False):
    """这个控件会被代码改哪些：{"文字", "图片", "显隐", ...}。path 是比对用的控件路径，引用的、拼上去的面板按它自己的界面查。"""
    from ux_code import PREFIX  # ux_code 要用 ux_prefab，放在开头会互相引用
    if not root:
        return set()
    path = re.sub(r"^\[\d+\]", "", path)
    inner = path.rpartition("→")[2]
    own, every = driven(root, inner.split("/")[0] if re.match(r"M?\d", inner) else prefab)
    code = PREFIX.get(kind, "") + re.sub(r"\[\d+\]$", "", inner.split("/")[-1]).removeprefix(kind)  # 路径最后一段是类型加名字
    table = every if listed else own
    found = set(table.get(code, ())) | set(table.get(re.sub(r"\d+$", "", code) + "*", ()) if re.search(r"\d$", code) else ())
    return found | ({"文字"} if kind == "Dialog" and any("标题" in v for v in own.values()) else set())
