#!/usr/bin/env python3
"""由交互稿做 prefab 时能用脚本完成的部分：拷贝来源界面并改名、由稿子生成初版、结构检查。流程见 references/ux-prefab.md。

  copy   把来源 prefab 和它引用的子面板拷到自己的工程，统一改名，引用改指自己的工程；不覆盖已有文件。
  draft  由稿子的一个窗口生成新界面的初版：文字的内容、位置、颜色、字号直接转；图片先按名字、再按图找资源，
         九宫格查工程的表；找不到的列出名字和位置。按图找的结果拼成一张核对图。第一次查要几分钟，放后台跑。
  pictures  取图：--art 按美术给的 SVN 地址只更新那一个目录；--frame 列出稿子窗口用到的图对应哪个资源，工程里没有的导出稿子原图。
  check  编辑器数据（objects）和运行时数据（mhxy_data）是否一致、编号重复、引用缺失；给 --root 时再查图片尺寸、拉伸接缝和图标偏位，给 --pc 时再查互通端缺了哪些控件。
  grids  编辑器数据里被清零的九宫按总表补回，运行时数据不动；不加 --apply 只列出要改的。

改已有 prefab 用 ux_editor.save() 写，编辑器里开着的会跟着重新载入。退出码：0 成功；1 失败或检查有问题。
"""
import argparse
from collections import Counter
import hashlib
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
from urllib.parse import unquote

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ux_accept as accept  # noqa: E402
import ux_driven  # noqa: E402
import ux_preview  # noqa: E402
import ux_split as ux  # noqa: E402
import ux_style as style  # noqa: E402
import workspace  # noqa: E402


# ---------- 读写 ----------

def load(path):
    try:
        text = path.read_bytes().decode("utf-8-sig")
        data = json.loads(text)
        data["objects"], data["mhxy_data"]["MainMap"]
    except (OSError, ValueError, KeyError, TypeError):
        raise ux.UxError(f"{path} 不是能识别的 mhprefab") from None
    ux.READ[Path(path).resolve()] = text
    return data, text


def dump(data, like):
    """按编辑器的写法输出，没改的地方逐字节不变。"""
    crlf = "\r\n" in like
    options = {"indent": "\t", "separators": (",", ":")} if crlf else {"indent": 2, "separators": (",", ": ")}
    text = json.dumps(data, ensure_ascii="\\u" in like, **options) + ("\n" if like.endswith("\n") else "")
    return (text.replace("\n", "\r\n") if crlf else text).encode("utf-8")


def writable_format(data, text):
    return dump(data, text) == text.lstrip("\ufeff").encode("utf-8")


def tree(data):
    """两层数据按层级、名字和类型对应，返回 [(路径, 编辑器节点, 编辑器组件列表, 运行时控件)] 和对不上的地方。"""
    objects = {o["fuid"]: o for o in data["objects"]}
    found, problems = [], []

    def parts(actor, field):
        return [objects[i] for i in actor.get(field, []) if i in objects]

    def visit(actor, control, where):
        components = parts(actor, "component_list")
        found.append((where, actor, components, control))
        left = [(k, control[k + "Map"]) for k in control.get("ObjList") or [] if isinstance(control.get(k + "Map"), dict)]
        for child in parts(actor, "child_list"):
            kinds = {re.sub("^MV?", "", c["type_name"]) for c in parts(child, "component_list")}
            same = [p for p in left if p[1].get("Name") == child.get("name")]
            if len(same) > 1:
                same = [p for p in same if p[1].get("Type") in kinds or "MV" + str(p[1].get("Type")) in kinds] or same
            if not same:
                problems.append(f"{where}/{child.get('name')} 只在编辑器数据里有")
                continue
            left.remove(same[0])
            visit(child, same[0][1], f"{where}/{same[0][0]}")
        problems.extend(f"{where}/{key} 只在运行时数据里有" for key, _ in left)
    roots = [o for o in data["objects"] if o.get("__type") == "Actor" and o.get("parent") == 0]
    if len(roots) != 1:
        return [], [f"根节点有 {len(roots)} 个"]
    visit(roots[0], data["mhxy_data"]["MainMap"], "")
    return found, problems


def references(data):
    """引用的子面板：[(所在的字典, 路径)]，两层数据各算一次。"""
    found = [(o, o["UIName"]) for o in data["objects"] if o.get("UIName")]

    def visit(control):
        if control.get("UIName"):
            found.append((control, control["UIName"]))
        for value in control.values():
            if isinstance(value, dict):
                visit(value)
    visit(data["mhxy_data"]["MainMap"])
    return found


# ---------- copy ----------

def project_name(folder):
    return re.sub(r"\.(nxgui|ui)$", "", folder.name)


def new_name(source, target, renames):
    stem = source.stem
    if stem in renames:
        return renames[stem]
    old = project_name(source.parent)
    rest = stem[len(old):] if stem.startswith(old) else "_" + stem.split("_", 1)[-1]
    return project_name(target) + rest


def copy(sources, target, renames, page):
    target = Path(target)
    if not target.is_dir():
        raise ux.UxError(f"目标工程目录不存在：{target}；放哪里先问用户")
    if page == "HT" and not project_name(target).startswith("M"):
        raise ux.UxError(f"互通端的工程名要以 M 开头：{target.name}")
    queue, plan, warnings = [Path(s) for s in sources], {}, []
    while queue:
        path = queue.pop(0)
        if path in plan:
            continue
        data, text = load(path)
        plan[path] = (data, text, new_name(path, target, renames))
        for name in dict.fromkeys(n for _, n in references(data)):
            child = next((p for p in (path.parent.parent / name, path.parent / Path(name).name) if p.is_file()), None)
            if child is None:
                warnings.append(f"{path.name} 引用的 {name} 找不到，仍指向原处")
            else:
                queue.append(child)
    names = {p.name: n for p, (_, _, n) in plan.items()}
    double = [n for n, count in Counter(names.values()).items() if count > 1]
    taken = [n for n in names.values() if (target / f"{n}.mhprefab").exists()]
    if double or taken:
        raise ux.UxError(f"改名后重名：{'、'.join(double)}" if double else f"目标已有同名文件，不覆盖：{'、'.join(taken)}")
    for path, (data, text, name) in plan.items():
        if not writable_format(data, text):
            warnings.append(f"{path.name} 的格式和编辑器写的不同，拷贝后在编辑器里存一次")
        mode = data["mhxy_data"].get("ResourceMode")
        if mode and mode != page:
            warnings.append(f"{path.name} 是 {mode} 的界面，要做的是 {page}")
        data["mhxy_data"]["Name"] = f"{name}.mhprefab"
        for holder, value in references(data):
            if Path(value).name in names:
                holder["UIName"] = f"{target.name}/{names[Path(value).name]}.mhprefab"
    for data, text, name in plan.values():
        (target / f"{name}.mhprefab").write_bytes(dump(data, text))
    return {"copied": {str(p): f"{n}.mhprefab" for p, (_, _, n) in plan.items()}, "warnings": warnings}


# ---------- 临时图 ----------

LINSHI = "临时图.json"  # 个人目录里的登记，格式见 ux_linshi.py


def is_linshi(name):
    """路径里任何一层目录叫 linshi 就是临时图，不只看开头。"""
    return "linshi" in re.split(r"[\\/]", str(name).lower())[:-1]


def linshi(data):
    """界面用到的临时图：{去掉 wzife/ 的路径: [控件]}；两层数据都查，状态里换的图也算。"""
    found = {}

    def visit(value, where):
        if isinstance(value, str) and is_linshi(value):
            places = found.setdefault(value.replace("\\", "/").removeprefix("wzife/"), [])
            if where not in places:
                places.append(where)
        elif isinstance(value, dict):
            for key, item in value.items():
                visit(item, f"{where}/{item.get('Name') or key[:-3]}".lstrip("/") if key.endswith("Map") and isinstance(item, dict) else where)
        elif isinstance(value, list):
            for item in value:
                visit(item, where)
    if "mhxy_data" not in data or "objects" not in data:  # 认不出结构时整份都扫，不漏报
        visit(data, "界面")
        return found
    for key, value in data["mhxy_data"].items():
        visit(value, "" if key == "MainMap" else key)
    runtime = set(found)
    actors = {o["fuid"]: o.get("name") for o in data["objects"]}
    for one in data["objects"]:
        extra, found = found, {}
        visit(one, str(one.get("name") or actors.get(one.get("parent")) or "根节点"))
        extra, found = found, extra
        for name, where in extra.items():
            if name not in runtime:  # 运行时数据里有的已经写了完整层级
                found.setdefault(name, []).extend(w for w in where if w not in found[name])
    return {name: [w or "根节点" for w in where] for name, where in found.items()}


def linshi_keep(root):
    """界面负责人确认可以一直留着的临时图：{图: 谁确认的}。"""
    path = Path(root) / workspace.DIRECTORY / LINSHI
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else {}
        return {n.removeprefix("wzife/"): str(v) for n, v in (data.get("keep") or {}).items()}
    except (ValueError, AttributeError):
        raise ux.UxError(f"{path} 不是能识别的登记文件") from None


def linshi_left(files, root):
    """还没换掉的临时图，只提醒：GUI 的图常常来得晚，开发、提交工程都不拦，提测时才拦（ux_linshi.gate）。"""
    keep = linshi_keep(root) if root else {}
    return [f"{path.name}：{'、'.join(where)} 用的是临时图 {name}，提测前要换成正式图"
            for path in files for name, where in linshi(json.loads(path.read_text(encoding="utf-8-sig"))).items() if name not in keep]


# ---------- check ----------

LOADERS = "ui-loaders.json"  # 代码提到哪些界面的缓存，删掉会重建

def python_files(folder):
    """[(路径, 修改时间, 大小)]。目录列表里就有时间和大小，不用逐个打开文件。"""
    found, todo = [], [folder]
    while todo:
        try:
            with os.scandir(todo.pop()) as entries:
                for one in entries:
                    if one.is_dir():
                        todo.append(one.path)
                    elif one.name.endswith(".py"):
                        stat = one.stat()
                        found.append((one.path, stat.st_mtime_ns, stat.st_size))
        except FileNotFoundError:
            pass
    return sorted(found)


def loaders(root, wanted):
    """{界面文件名: 加载它的界面代码}，只取 wanted 里的界面。互通端和 PC 共用代码，代码里写的多是 PC 的名字。

    每个代码文件提到哪些界面记在 LOADERS，时间和大小没变的不再读：全读一遍有一万多个文件，要一分多钟。
    """
    root, cache = Path(root), Path(root) / workspace.DIRECTORY / LOADERS
    wanted = {n for name in wanted for n in (name, plain(name))}
    try:
        known = json.loads(cache.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        known = {}
    now, found = {}, {}
    for path, modified, size in (one for d in ("westworld", "gameplay") for one in python_files(root / d)):
        old, text = known.get(path), None
        if old and old[:2] == [modified, size]:
            names = old[2]
        else:
            text = Path(path).read_bytes()
            names = sorted(set(re.findall(r"[\w.-]+\.mhprefab", text.decode("utf-8", "replace")))) if b".mhprefab" in text else []
        now[path] = [modified, size, names]
        if hits := wanted.intersection(names):
            text = (text or Path(path).read_bytes()).decode("utf-8", "replace")
            for name in hits:
                found.setdefault(name, []).append(text)
    if now != known and cache.parent.is_dir():
        workspace.atomic_write(cache, json.dumps(now, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    return found


def plain(name):
    """互通端界面对应的 PC 名字。"""
    return re.sub(r"^M(?=\d)", "", name)


def users(datas, texts, mounts=()):
    """{界面文件名: 用到它的代码}。被引用的、代码挂上去的子面板，父窗口的代码也算它的。mounts 是 [(父窗口, 子面板)]。"""
    inside = {}
    for name, data in datas.items():
        inside.setdefault(name, set()).update(Path(str(used).replace("\\", "/")).name for _, used in references(data))
    for parent, child in mounts:
        inside.setdefault(parent, set()).add(child)
    found = {name: [] for name in datas}
    for name in datas:
        own = [t for n in dict.fromkeys((name, plain(name))) for t in texts.get(n, [])]
        todo, seen = [name], set()
        while todo and own:
            one = todo.pop()
            if one not in seen:
                seen.add(one)
                found.setdefault(one, []).extend(t for t in own if t not in found.get(one, ()))
                todo += inside.get(one, ())
    return found


def measured(nodes, codes):
    """代码会取大小、宽高却是 0 的控件：按大小算位置的都会错。随父节点铺满的不算。"""
    found = []
    for where, _, _, control in nodes:
        low, high = control.get("AnchorMin") or [0, 0], control.get("AnchorMax") or [0, 0]
        zero = [word for word, key, i in (("宽", "Width", 0), ("高", "Height", 1)) if not control.get(key) and low[i] == high[i]]
        if where and zero and any(re.search(rf"\.[a-z]+{re.escape(str(control.get('Name')))}\.get_(size|width|height)\(", c) for c in codes):
            found.append(f"{where} 的{'、'.join(zero)}是 0，但代码要取它的大小；填回原来的大小，图片控件还要有图")
    return found


def cleared_grids(nodes, table):
    """会拉伸、总表里有九宫、编辑器数据却全是 0 的图：[(控件, 组件, 总表的值)]。单独九宫的归 lone_grids。"""
    found = []
    for where, _, components, _ in nodes:
        for one in components:
            own, name = one.get("GridOffset"), re.sub(r"^wzife(_ht)?/|\.tcp$", "", str(one.get("Filename") or "")).lower()
            shared = (table.get(name) or [0])[:4]
            if own is not None and one.get("Flag") and not one.get("GridLocal") and any(shared) and not any(own.values()):
                found.append((where, one, shared))
    return found


def refill(folder, root, only=(), apply=False):
    """补回清零的九宫，只写编辑器数据的 GridOffset。"""
    import ux_editor
    folder, files, changed = Path(folder), {}, {}
    page = "HT" if folder.name.startswith("M") else "PC"
    if not (table := grids(Path(root), page)):
        raise ux.UxError(f"{root} 里读不到九宫总表")
    table.update(slices(folder / "grid.txt"))
    for path in sorted(p for p in folder.glob("*.mhprefab") if not only or p.name in only or p.stem in only):
        data, text = load(path)
        if not (found := cleared_grids(tree(data)[0], table)):
            continue
        if not writable_format(data, text):
            raise ux.UxError(f"{path.name} 的格式和编辑器写的不同，先在编辑器里存一次")
        for _, one, (left, right, top, bottom) in found:
            one["GridOffset"] = {"left": left, "top": top, "right": right, "bottom": bottom}
        changed[path.name] = [f"{where} {Path(one['Filename']).stem} {shared}" for where, one, shared in found]
        files[path] = dump(data, text)
    popups = ux_editor.save(files) if apply and files else []
    return {"applied": apply, "count": sum(map(len, changed.values())), "changed": changed, "popups": popups}


def lone_grids(nodes, table):
    """勾了单独九宫（GridLocal）的图：换图后常留着旧图的值。返回 (清零的, 和总表不同的)。"""
    wrong, noted = [], []
    for where, _, components, _ in nodes:
        for one in components:
            own, name = one.get("GridOffset"), re.sub(r"^wzife(_ht)?/|\.tcp$", "", str(one.get("Filename") or "")).lower()
            shared = (table.get(name) or [0])[:4]
            if not one.get("GridLocal") or not own or not one.get("Flag") or not any(shared):
                continue
            own = [own.get(k, 0) for k in ("left", "right", "top", "bottom")]
            if not any(own):
                wrong.append(f"{where} 勾了单独九宫，值却全是 0，图不会按九宫拉伸；取消单独九宫，用总表的 {list(shared)}")
            elif own != list(shared):
                noted.append(f"{where} 的单独九宫 {own} 和总表 {list(shared)} 不同；换过图的多半是旧图留下的，不是有意改的就取消")
    return wrong, noted


@lru_cache(None)
def picture(name, page, folder, root):
    """资源文件头里的 (宽, 高, 中心点 x, y)；依次找工程本地、项目的 _test、整包资源，找不到返回 None。"""
    pack = "wzife_ht" if page == "HT" else "wzife"
    for base in (folder / ("_test_ht" if page == "HT" else "_test_pc"), root.parent / "_test", Path(style.RESOURCE_ROOT)):
        try:
            with open(base / pack / name, "rb") as f:
                head = f.read(16)
        except OSError:
            continue
        if len(head) == 16 and head[:2] in (b"SP", b"TP"):
            return struct.unpack("<4h", head[8:])
    return None


def misfits(main, page, folder, root, table):
    """改了宽高但图不会跟着变的：九宫表里没有的按钮、只认缩放的动画。返回 (问题, 找不到的图)。"""
    wrong, lost = [], []

    def visit(parent, where, x, y, sx, sy, buttons):
        children = [parent[name + "Map"] for name in parent.get("ObjList") or []]
        placed = []
        for c in children:
            scale = c.get("LocalScale") or (1, 1)
            placed.append((c, x + (c.get("X") or 0) * sx, y + (c.get("Y") or 0) * sy, sx * scale[0], sy * scale[1]))
        buttons = buttons + [(c["Name"], a, b, (c.get("Width") or 0) * u, (c.get("Height") or 0) * v) for c, a, b, u, v in placed if c.get("Type") == "Button"]
        for c, a, b, u, v in placed:
            here, name = where + str(c.get("Name")), c.get("Filename")
            image = picture(name, page, folder, root) if name and c.get("Type") in ("Button", "Animate") else None
            if name and c.get("Type") in ("Button", "Animate") and not image:
                lost.append(name)
            if image and c["Type"] == "Button":
                if any(abs(s - 1) > 0.01 for s in c.get("LocalScale") or ()):
                    wrong.append(f"{here} 设了缩放：按钮不认缩放，总按原图画；要小一号得换图")
                key = re.sub(r"\.tcp$", "", name.lower())
                grid = table.get(key) or table.get(re.sub("^vstyle/", "", key)) or (0, 0, 0, 0)
                box = c.get("Width") or 0, c.get("Height") or 0
                if any(abs(box[i] - image[i]) > 1 and not grid[2 * i] + grid[2 * i + 1] for i in (0, 1)):
                    wrong.append(f"{here} 的框是 {box[0]}×{box[1]}，图是 {image[0]}×{image[1]} 而且没有九宫、不会拉伸，会露出别的帧或缺边；框改成和图一样大")
            if image and c["Type"] == "Animate":
                left, top, width, height = a - image[2] * u, b - image[3] * v, image[0] * u, image[1] * v
                for button, bx, by, bw, bh in buttons:
                    both = max(0, min(left + width, bx + bw) - max(left, bx)) * max(0, min(top + height, by + bh) - max(top, by))
                    if both > 0.5 * width * height and both < 0.9 * bw * bh:  # 大半落在按钮上，是给它配的光效
                        wrong.append(f"{here} 只盖住按钮 {button} 的 {both / (bw * bh):.0%}：动画不跟宽高变，要改缩放（LocalScale）并对齐按钮中心")
            visit(c, here + "/", a, b, u, v, buttons)
    visit(main, "", 0, 0, 1, 1, [])
    return wrong, lost


def misdrawn(main, page, folder, root, table):
    """框摆对了、画出来却不对的图片：九宫登记为 0 的方向拉大会重复画出接缝，资源自带中心点偏移的会偏出底框。

    表里没登记的图引擎有默认拉伸，不报。
    """
    wrong = []

    def visit(parent, where):
        images = []
        for key in parent.get("ObjList") or []:
            c = parent[key + "Map"]
            here, name = where + str(c.get("Name")), str(c.get("Filename") or "")
            x, y, w, h = (c.get(k) or 0 for k in ("X", "Y", "Width", "Height"))
            image = picture(name.removeprefix("wzife/"), page, folder, root) if name and c.get("Type") == "Image" else None
            if image:
                images.append((here, x, y, w, h, image, c.get("Flag") or 0, [abs(s) for s in c.get("LocalScale") or (1, 1)]))
                low = re.sub(r"^wzife(_ht)?/|\.tcp$", "", name.lower())
                grid = c.get("GridInfo") or table.get(low) or table.get(re.sub("^vstyle/", "", low)) or (1, 1, 1, 1)
                for i, (side, size) in enumerate((("宽", w), ("高", h))):
                    if (c.get("Flag") or 0) & (i + 1) and size > image[i] + 1 and not grid[2 * i] + grid[2 * i + 1]:
                        wrong.append(f"{here} {side} {size}，图只有 {image[i]}，九宫表里这个方向是 0，多出来的会从头再画一遍；{side}改成 {image[i]} 或换能拉伸的图")
            visit(c, here + "/")
        for here, x, y, w, h, image, flag, scale in images:
            if flag or max(abs(image[2]), abs(image[3])) < 4 or scale != [1, 1]:
                continue
            for _, a, b, c, d, under, *_ in images:  # 按框看在底框正中，说明摆的时候没算偏移
                off = x + w / 2 - a - c / 2, y + h / 2 - b - d / 2
                real = off[0] - image[2] + under[2], off[1] - image[3] + under[3]
                if w < c <= 3 * w and h < d <= 3 * h and max(map(abs, off)) <= 3 < max(map(abs, real)):
                    wrong.append(f"{here} 的框在底框正中，但图自带偏移，画出来右 {-image[2]}、下 {-image[3]}；位置改成 {round(a + c / 2 - image[0] / 2 + image[2])}, {round(b + d / 2 - image[1] / 2 + image[3])}")
                    break
    visit(main, "/")
    return wrong


def ready_made(folder, files):
    """工程自己新加的图，和界面里在用的现成图同名：多半是从稿子抠了一张已经有的。"""
    used = {}
    for path in files:
        for where, _, _, control in tree(load(path)[0])[0]:
            if name := str(control.get("Filename") or "").removeprefix("wzife/"):
                used.setdefault(name, f"{path.name}：{where}")
    own = {n for n in used for pack in ("_test_ht/wzife_ht", "_test_pc/wzife") if (Path(folder) / pack / n).is_file()}
    return [f"{used[n]} 用的 {n} 是工程自己加的，{other} 是现成的同名图；看着一样就换成现成的，不另外出图"
            for n in sorted(own) for other in sorted(used.keys() - own) if n.rsplit("/", 1)[-1] == other.rsplit("/", 1)[-1]]


def crowded(main, filled=lambda name: False):
    """显示着的文字互相压住三成以上，或超出窗口。字宽按字号估：汉字一格，其他半格。

    叠在同一处的页签不会同时显示，两页之间不比；filled 说明是代码填的，两段都是示例文字时也不报。
    """
    groups = [[re.sub(r"(^|\.)pal", r"\1Panel", p).replace(".", "/") + "/" for p in g] for g in ux_preview.pages(main)]
    texts, wrong = [], []

    def visit(parent, where, x, y):
        for name in parent.get("ObjList") or []:
            c = parent[name + "Map"]
            if c.get("Hided"):
                continue
            left, top = x + (c.get("X") or 0), y + (c.get("Y") or 0)
            text = re.sub(r"#c[0-9a-fA-F]{6}|#S\d+|#[A-Za-z]", "", str(c.get("Text") or "")).strip()
            size = int((re.findall(r"\d+", str(c.get("Font"))) or [16])[-1])
            if c.get("Type") == "RichLabel" and text and c.get("Width"):
                length = max(sum(size if ord(ch) > 255 else size / 2 for ch in line) for line in re.split(r"#r|\n", text))
                width = min(length, c["Width"])
                shift = {1: (c["Width"] - width) / 2, 2: c["Width"] - width}.get(c.get("Align"), 0)
                texts.append((where + name, text, left + shift, top, width, size * -(-length // c["Width"])))
            visit(c, where + name + "/", left, top)
    visit(main, "", 0, 0)
    for i, (one, text, x, y, w, h) in enumerate(texts):
        for two, other, a, b, u, v in texts[i + 1:]:
            both = max(0, min(x + w, a + u) - max(x, a)) * max(0, min(y + h, b + v) - max(y, b))
            apart = any(p != q and one.startswith(p) and two.startswith(q) for g in groups for p in g for q in g)
            if apart or filled(one.split("/")[-1]) and filled(two.split("/")[-1]):
                continue
            if text != other and both > 0.3 * min(w * h, u * v):  # 同一句叠两层是描边、阴影效果
                wrong.append(f"文字压在一起：{one}“{text[:12]}”和 {two}“{other[:12]}”；不会同时显示的把其中一个设为隐藏")
        if main.get("Type") == "Dialog" and (x < -3 or y < -3 or x + w > main["Width"] + 3 or y + h > main["Height"] + 3):
            wrong.append(f"文字超出窗口：{one}“{text[:12]}”")
    return wrong


def check(folder, only=(), pc=None, root=None):
    folder, problems, lost, extra = Path(folder), [], [], []
    files = sorted(p for p in folder.glob("*.mhprefab") if not only or p.name in only or p.stem in only)
    if not files:
        raise ux.UxError(f"{folder} 里没有要查的 prefab")
    tables, codes = {}, loaders(root, [p.name for p in files]) if root else {}
    for path in files:
        data, _ = load(path)
        nodes, wrong = tree(data)
        count = Counter(o["fuid"] for o in data["objects"])
        wrong += [f"编号重复：{i}" for i, n in count.items() if n > 1]
        wrong += [f"{o.get('name', o['fuid'])} 的子节点或组件 {i} 不存在" for o in data["objects"]
                  for i in [*o.get("child_list", []), *o.get("component_list", [])] if i not in count]
        if data["mhxy_data"].get("Name") != path.name:
            wrong.append(f"内部名字是 {data['mhxy_data'].get('Name')}，和文件名不同")
        for name in dict.fromkeys(n for _, n in references(data)):
            if not (folder.parent / name).is_file():
                wrong.append(f"引用的 {name} 不存在")
            elif Path(name).parent.name != folder.name:
                wrong.append(f"引用了别的工程：{name}")
        for where, _, components, control in nodes:
            box = next((c for c in components if c["type_name"] == "UITransform"), {})
            if "position" in box and max(abs(box["position"]["x"] - (control.get("X") or 0)), abs(-box["position"]["y"] - (control.get("Y") or 0))) > 1:
                wrong.append(f"{where or '根节点'} 两层数据的位置不同")
            if control.get("Type") == "Button" and "Text" not in control:
                wrong.append(f"{where} 没填文字，游戏里会显示“新按钮”；不要文字就填空")
            if control.get("Type") == "RichLabel" and control.get("TextStyle") == 0:
                wrong.append(f"{where} 是临时文本，游戏里会发淡并提示有待确认文案；改成正式文本（TextStyle 2）或程序文本（1）")
            if control.get("RollEnable") and re.search(r"#r|\n", str(control.get("Text"))):
                wrong.append(f"{where} 是多行文字却勾了滚动（RollEnable），游戏里只显示第一行；关掉滚动")
            if data["mhxy_data"].get("ResourceMode") == "HT" and "宋体" in str(control.get("Font")):
                wrong.append(f"{where} 用的是{control['Font']}，互通端界面用华康圆体")
        wrong += crowded(data["mhxy_data"]["MainMap"], lambda n: "文字" in ux_driven.touched(root and str(root), n, "RichLabel", path.name, True))
        if root:
            page = "HT" if data["mhxy_data"].get("ResourceMode") == "HT" else "PC"
            if page not in tables:
                tables[page] = {**grids(Path(root), page), **slices(folder / "grid.txt")}
            found, missing = misfits(data["mhxy_data"]["MainMap"], page, folder, Path(root), tables[page])
            wrong += found + misdrawn(data["mhxy_data"]["MainMap"], page, folder, Path(root), tables[page])
            lost += missing
            wrong += measured(nodes, codes.get(re.sub("^M(?=\\d)", "", path.name), []))
            if zero := cleared_grids(nodes, tables[page]):
                wrong.append(f"{len(zero)} 处九宫被清零（{'、'.join(w for w, _, _ in zero[:3])}…），编辑器里看不到九宫；用 grids --apply 按总表补回")
            found, noted = lone_grids(nodes, tables[page])
            wrong += found
            extra += [f"{path.name}：{n}" for n in noted]
        if pc:
            stem = re.sub("^M", "", path.stem)
            other = Path(pc) / f"{stem}.mhprefab"
            if other.is_file():
                def same(kind):  # 互通端的滚动列表是手机版类型，代码写法一样
                    return "ScrollPanel" if kind == "ScrollPanelMobile" else kind
                mine = {(same(c.get("Type")), c.get("Name")) for _, _, _, c in nodes}
                for kind, name in dict.fromkeys((c.get("Type"), c.get("Name")) for w, _, _, c in tree(load(other)[0])[0] if w):
                    if kind != "VScrollSingle" and (same(kind), name) not in mine:
                        wrong.append(f"缺少 PC 有的控件 {name}（{kind}）")
            else:
                wrong.append(f"PC 没有对应的 {stem}")
        problems += [f"{path.name}：{w}" for w in wrong]
    notes = [f"找不到图，没查尺寸：{n}" for n in dict.fromkeys(lost)] if root else ["没查图片尺寸：要加 --root <项目>"]
    notes += linshi_left(files, root) + extra + ready_made(folder, sorted(folder.glob("*.mhprefab")))
    return {"ok": not problems, "files": len(files), "problems": problems, "notes": notes}


# ---------- draft ----------

CORNER = {"pivot": {"x": 0.0, "y": 1.0}, "anchor_min": {"x": 0.0, "y": 1.0}, "anchor_max": {"x": 0.0, "y": 1.0}}
MODULES = {"Panel": "panel", "Image": "vimage", "RichLabel": "vrichlabel"}
FIELDS = {  # 类型: (编辑器组件的默认字段, 运行时控件的默认字段)
    "Panel": ({"Style": 2}, {"Style": 2, "StaticStyle": True}),
    "Image": ({"Color": 0xFFFFFF}, {"Color": 0xFFFFFF, "MaskFilepath": ""}),
    "RichLabel": ({"EdgeColor": 0, "EdgeLen": 0, "TextStyle": 2, "StaticStyle": True, "Space": 4, "FontSpace": 0, "Align": 0,
                   "AutoCreateFont": True, "AutoResetHeight": False},) * 2}
ALIGN = {"CENTER": 1, "RIGHT": 2}
TITLE_BAR = 45  # 窗口皮肤自己画的顶条高度


class Builder:
    """按编辑器的两层数据格式从空窗口往里加控件；先加的在下层。"""

    def __init__(self, template, name, size):
        source, self.text = load(template)
        root = next(o for o in source["objects"] if o.get("__type") == "Actor" and o.get("parent") == 0)
        kept = [o for o in source["objects"] if o["fuid"] in root["component_list"] and o["type_name"] in ("UITransform", "MVDialog", "MVPanel")]
        main = {k: v for k, v in source["mhxy_data"]["MainMap"].items() if k not in ("ObjList", "Status3") and not isinstance(v, dict)}
        main.update(Width=size[0], Height=size[1], SizeDelta=[float(size[0]), float(size[1])], ObjList=[])
        next(o for o in kept if o["type_name"] == "UITransform")["size"] = {"x": float(size[0]), "y": float(size[1])}
        root["name"] = main["Name"] = re.sub(r"^.*?_(Dialog|Panel)_|_UI$", "", name)
        root.update(component_list=[o["fuid"] for o in kept], child_list=[])
        source["objects"] = [root, *kept]
        source["mhxy_data"].update(Name=f"{name}.mhprefab", MainMap=main)
        self.data, self.next, self.root, self.kept = source, max(o["fuid"] for o in source["objects"]) + 1, (root, main), kept

    def add(self, parent, kind, name, box, editor, runtime):
        actor, control = parent
        first, self.next = self.next, self.next + 3
        x, y, width, height = map(round, box)
        node = {"parent": actor["fuid"], "__type": "Actor", "type_name": "XActor", "module_name": "neox.xwidgets", "fuid": first,
                "name": name, "active": True, "__editor": {}, "component_list": [first + 1, first + 2], "child_list": []}
        common = {"parent": first, "__type": "Component"}
        defaults = FIELDS[kind]
        self.data["objects"] += [node, {**common, "type_name": "UITransform", "module_name": "neox.nxgui", "fuid": first + 1,
                                 "position": {"x": float(x), "y": float(-y), "z": 0.0}, "size": {"x": float(width), "y": float(height)}, **CORNER},
                                 {**common, "type_name": f"MV{kind}", "module_name": f"nxgui_editor.mhui.{MODULES[kind]}", "fuid": first + 2,
                                  **defaults[0], **editor}]
        made = {"Name": name, "Hided": 0, "X": x, "Y": y, "Width": width, "Height": height, "AnchoredPosition": [float(x), float(-y)],
                "SizeDelta": [float(width), float(height)], "AnchoredPositionOffset": [0.0, 0.0], "LocalScale": [1.0, 1.0],
                "LocalRotation": [0.0, 0.0, 0.0], "AnchorMin": [0.0, 1.0], "AnchorMax": [0.0, 1.0], "OffsetMin": [0.0, 0.0],
                "OffsetMax": [0.0, 0.0], "Pivot": [0.0, 1.0], "Alpha": 255, **defaults[1], **runtime, "Type": kind}
        if kind == "Panel":
            made["ObjList"] = []
        actor["child_list"].append(first)
        control["ObjList"].insert(0, kind + name)  # 运行时数据里先列上层的
        control[kind + name + "Map"] = made
        return node, made


def grids(root, page):
    """工程里的九宫格表：{资源名: [左, 右, 上, 下]}；互通端有单独一份，优先用。"""
    path = root / "share" / "ui_data" / "infovstylegrid_share.py"
    try:
        shared, _, mobile = path.read_text(encoding="utf-8", errors="replace").partition("HTGridTableDic")
    except OSError:
        return {}
    return {**parse_grids(shared), **(parse_grids(mobile) if page == "HT" else {})}


def parse_grids(text):
    return {name.lower(): [int(v) for v in values.split(",")[:4]]
            for name, values in re.findall(r'^\s*"([^"]+)"\s*:\s*\((\s*\d+\s*(?:,\s*\d+\s*){3,})', text, re.M)}


def slices(path):
    """界面工程自己加的、还没进项目总表的九宫。"""
    return parse_grids(path.read_text(encoding="utf-8", errors="replace")) if path.is_file() else {}


def merge_slices(items):
    """稿子把一张图切成 9 块或 3 块、每块都放原图的，合回一张。"""
    result, i = [], 0
    while i < len(items):
        for count in (9, 3):
            run = items[i:i + count]
            if len(run) < count or not run[0].get("look") or any(r.get("look") != run[0]["look"] for r in run):
                continue
            left, top = min(r["rect"][0] for r in run), min(r["rect"][1] for r in run)
            width, height = max(r["rect"][0] + r["rect"][2] for r in run) - left, max(r["rect"][1] + r["rect"][3] for r in run) - top
            sides = {round(r["rect"][0]) for r in run}, {round(r["rect"][1]) for r in run}
            if len(sides[0]) * len(sides[1]) == count and abs(sum(r["rect"][2] * r["rect"][3] for r in run) - width * height) < 0.03 * width * height:
                result.append({**run[0], "rect": (left, top, width, height)})
                i += count
                break
        else:
            result.append(items[i])
            i += 1
    return result


def stretch(size, box, grid):
    """按原图和显示的大小算拉伸：(Flag, GridOffset)；Flag 1 拉宽、2 拉高、3 都拉。"""
    flag = (abs(size[0] - box[0]) > style.MOVE) + 2 * (abs(size[1] - box[1]) > style.MOVE)
    return flag, dict(zip(("left", "right", "top", "bottom"), grid)) if flag and grid else None


FINDER = Path(os.environ.get("MHXY_TCP_SIMILARITY", r"P:\pencil_res\client_tool\tcp_similarity"))  # 组内共用的按图找资源库，只查询
ART = os.environ.get("MHXY_PENCIL_RES", r"P:\pencil_res")  # 美术资源的 SVN 工作副本
QUERY = """
import json, sys
sys.path.insert(0, sys.argv[1])
from tcp_similarity_api import find_similar_resources
for path in sys.argv[3:]:
    try:
        found = find_similar_resources(path, platform=sys.argv[2], include_candidates=True, limit=8)
    except ValueError:
        found = []
    print(json.dumps([path, [[m["path"], bool(m.get("confirmed", m["level"] < 4)), m.get("margins")] for m in found]]), flush=True)
"""


def find(images, page, folder, warnings):
    """按图找资源。images 是 {指纹: 图}；返回 {指纹: [[资源, 是否确定, 九宫格]]}，查过的记在 folder，中断后接着查。"""
    record = folder / f"资源-{page}.json"
    known = json.loads(record.read_bytes()) if record.is_file() else {}
    missing = {h: image for h, image in images.items() if h not in known}
    if not missing:
        return known
    python = FINDER / "runtime" / "python.exe"
    if not python.is_file():
        warnings.append(f"没有按图找资源的工具（{FINDER}），只按名字认")
        return known
    with tempfile.TemporaryDirectory() as temporary:
        paths = []
        for h, image in missing.items():
            paths.append(str(Path(temporary) / f"{h}.png"))
            image.save(paths[-1])
        environment = {**os.environ, "TCP_SIMILARITY_VERIFY_BUDGET": "256"}
        with subprocess.Popen([str(python), "-B", "-X", "utf8", "-c", QUERY, str(FINDER), page, *paths], env=environment,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding="utf-8") as process:
            for line in process.stdout:
                path, found = json.loads(line)
                known[Path(path).stem] = [[re.split(r"[\\/]wzife(?:_ht)?[\\/]", p)[-1].replace("\\", "/"), sure, margins] for p, sure, margins in found]
                workspace.atomic_write(record, json.dumps(known, ensure_ascii=False).encode("utf-8"))
        if process.returncode:
            warnings.append("按图找资源中途失败，没查到的只按名字认；重跑会接着查")
    return known


def choose(found, pictures):
    """从候选里挑：不要临时资源和工程里没有的；先看确定的，再看通用目录的。"""
    usable = [f for f in found if not is_linshi(f[0]) and pictures.tcp(f[0])]
    return min(usable, key=lambda f: (not f[1], not f[0].startswith(style.COMMON)), default=None)


def sheet(pairs, pictures, path):
    """稿子的图和找到的资源左右并排，一张图看完。pairs：[(序号, 稿子图, 资源)]。"""
    from PIL import ImageDraw
    columns, width, height = 5, 230, 90
    page = pictures.image.new("RGB", (columns * width, -(-len(pairs) // columns) * height), (90, 110, 130))
    for i, (label, image, file) in enumerate(pairs):
        x, y = i % columns * width, i // columns * height
        ImageDraw.Draw(page).text((x + 4, y + 2), label, fill="white")
        for offset, picture in ((4, image), (118, pictures.tcp(file)[0])):
            small = picture.copy()
            small.thumbnail((105, 68))
            page.paste(small, (x + offset, y + 16), small)
    path.parent.mkdir(exist_ok=True)
    page.save(path)
    return str(path)


def panels_of(window, chosen):
    """--panel 指定的稿子节点：{节点 id: (名字, 位置, 里面的全部节点 id)}，外层在前。"""
    origin, found = style.rect(window)[:2], {}
    for node in ux.visible(window):
        if node["id"] in chosen:
            found[node["id"]] = (chosen[node["id"]], style.rect(node, origin), {n["id"] for n in ux.visible(node)})
    if missing := set(chosen) - set(found):
        raise ux.UxError(f"窗口里没有这些节点：{'、'.join(sorted(missing))}")
    return found


def draft(args):
    """由稿子的一个窗口生成初版：文字全部生成，图片只建找到资源的，找不到的列出名字和位置。"""
    key, _ = ux.parse_link(args.link)
    root, personal, global_config = workspace.paths(args.root, args.global_config)
    workspace.require_initialized(root)
    cache = global_config.parent / "figma-cache"
    if not (cache / key / "file.json").is_file():
        raise ux.UxError("还没拆稿，先运行 ux_split.py")
    data = ux.load_file(key, cache)[0]
    nodes = accept.select_page(data, args.page)[1]
    window = next((n for board in nodes.values() for n in ux.visible(board) if n["id"] == args.frame), None)
    if window is None:
        raise ux.UxError(f"{args.page} 页没有节点 {args.frame}")
    target, template = Path(args.dir) / f"{args.name}.mhprefab", Path(args.template)
    if target.exists():
        raise ux.UxError(f"已有同名文件，不覆盖：{target.name}")
    if not target.parent.is_dir():
        raise ux.UxError(f"目标工程目录不存在：{target.parent}；放哪里先问用户")
    size = [round(v) for v in style.rect(window)[2:]]
    builder, warnings, table = Builder(template, args.name, size), [], grids(root, args.page)
    if builder.data["mhxy_data"].get("ResourceMode") != args.page:
        raise ux.UxError(f"模板是 {builder.data['mhxy_data'].get('ResourceMode')} 的界面，要做的是 {args.page}")
    font = next((re.sub(r"\d+$", "", json.loads(f'"{f}"')) for f in re.findall(r'"Font"\s*:\s*"([^"]+)"', builder.text)), None)
    if font is None:
        raise ux.UxError("模板里没有文字控件，换一个有文字的，字体照它的用")
    dialog = next((o for o in builder.kept if o["type_name"] == "MVDialog"), None)
    skin = bool(dialog and dialog.get("Filename"))
    panels, made = panels_of(window, dict(p.split("=", 1) for p in args.panel)), {}

    def inside(ident, skip=None):
        """最靠里的面板；返回 (父控件, 父控件的位置)。"""
        holder = [k for k, (_, _, ids) in panels.items() if ident in ids and k != skip and k in made]
        return (made[holder[-1]], panels[holder[-1]][1]) if holder else (builder.root, (0, 0))
    for ident, (name, box, _) in panels.items():
        parent, base = inside(ident, ident)
        made[ident] = builder.add(parent, "Panel", name, (box[0] - base[0], box[1] - base[1], *box[2:]), {}, {})
    components = (data.get("components") or {}, data.get("componentSets") or {})
    pictures = style.Pictures(key, cache / key, args.page, root, workspace.load_config(args.root, args.global_config), warnings)
    todo, missing, texts, images, skipped, titled = [], {}, 0, 0, [], False
    pairs, numbers = [], {}
    try:
        items = style.draft_items(window, components)
        pictures.download(items)
        looks = {}
        for item in items:
            image = pictures.original(item["node"]) if item["kind"] == "image" and pictures.core and not pictures.suggest(item["names"]) else None
            if image and min(image.size) > 3:
                item["look"] = hashlib.md5(repr(image.size).encode() + image.tobytes()).hexdigest()
                looks[item["look"]] = image
        known = find(looks, args.page, cache / key, warnings) if looks else {}
        for item in merge_slices(items):
            x, y, width, height = item["rect"]
            if skin and item["kind"] == "image" and (style.overlap(item["rect"], (0, 0, *size)) > 0.8 or y < TITLE_BAR and height <= 40):
                skipped.append(style.plain_name(item))
                continue
            if skin and item["kind"] == "text" and y + height < TITLE_BAR and not titled:
                titled = True
                dialog["Title"] = builder.root[1]["Title"] = item["text"]
                continue
            parent, base = inside(item["id"])
            box = (x - base[0], y - base[1], width, height)
            if item["kind"] == "text":
                texts += 1
                value = {"Text": item["text"].replace("\n", "#r"), "Font": f"{font}{round(item['size'] or 14)}",
                         "Color": int((item["colors"] or ["#000000"])[0][1:], 16),
                         "Align": ALIGN.get(item["align"], 0)}
                builder.add(parent, "RichLabel", f"Label{texts}", box, value, {**value, "BoundHeight": round(height)})
                if len(item["colors"]) > 1:
                    todo.append(f"Label{texts}：“{ux.flat(item['text'])[:20]}”有几种颜色 {'、'.join(item['colors'])}，用 #c 颜色码补")
                continue
            file, margins, hit = pictures.suggest(item["names"]), None, None
            if not file and (hit := choose(known.get(item.get("look"), []), pictures)):
                file, _, margins = hit
            if not file:
                missing.setdefault(re.sub(r"[_\s\d]+$", "", style.plain_name(item)), []).append("%d,%d %d×%d" % (x, y, width, height))
                continue
            images += 1
            name = f"Image{images}"
            if hit and item["look"] not in numbers:
                numbers[item["look"]] = file
                pairs.append((name + ("" if hit[1] else " ?"), looks[item["look"]], file))
            frames, grid = pictures.tcp(file), table.get(file[:-4].lower()) or (margins and [margins[k] for k in ("left", "right", "top", "bottom")])
            flag, offset = stretch(frames[0].size, (width, height), grid) if frames else (0, None)
            extra = {"Flag": flag}
            builder.add(parent, "Image", name, box, {"Filename": f"wzife/{file}", **extra, **({"GridOffset": offset} if offset else {})},
                        {"Filename": file, **extra})
            if flag and not offset:
                todo.append("%s（%d,%d %d×%d）：原图 %d×%d，表里没有九宫格" % (name, x, y, width, height, *frames[0].size))
        look = sheet(pairs, pictures, root / workspace.DIRECTORY / "figma" / key / f"图-{args.page}" / f"资源-{args.name}.png") if pairs else None
    finally:
        pictures.close()
    target.write_bytes(dump(builder.data, builder.text))
    return {"file": str(target), "texts": texts, "images": images, "check_picture": look, "skin_drawn": skipped, "todo": todo,
            "images_not_made": {name: spots[:3] + ([f"共 {len(spots)} 处"] if len(spots) > 3 else []) for name, spots in missing.items()}, "warnings": warnings}


def art(address, base=ART):
    """美术给的 SVN 地址对应的本机目录；只更新这一个目录，返回 (目录, svn 的输出)。"""
    head, found, tail = unquote(address.strip().rstrip("/")).replace("\\", "/").partition("/pencil_res/")
    if not found or not tail or ".." in tail.split("/"):
        raise ux.UxError(f"地址里没有 pencil_res/ 下的目录：{address}")
    folder = Path(base) / tail
    above = next((p for p in folder.parents if p.is_dir()), None)
    if above is None or not (folder.is_dir() or above == folder.parent):
        raise ux.UxError(f"本机没有上层目录：{folder.parent}")
    where = subprocess.run(["svn", "info", "--show-item", "url", "--non-interactive", str(above)], capture_output=True)
    url = unquote(where.stdout.decode("utf-8", "replace").strip())
    if where.returncode or head and f"{url}/{folder.relative_to(above).as_posix()}" != f"{head}/pencil_res/{tail}":
        raise ux.UxError(f"{above} 不是这个地址的工作副本，没有更新")
    done = subprocess.run(["svn", "update", "--non-interactive", str(folder)], capture_output=True)
    text = (done.stdout + done.stderr).decode("utf-8", "replace")
    if done.returncode or not folder.exists():
        raise ux.UxError(f"更新失败：{text.strip()[-300:]}")
    return folder, text


def fetch(args):
    """取图：先用美术上传的和工程里已有的，都没有才从稿子里导出原图。"""
    result = {}
    if args.art:
        folder, _ = art(args.art)
        result["art"] = {"dir": str(folder), "pictures": sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*.png"))}
    if not args.frame:
        return result
    if not args.link or not args.page:
        raise ux.UxError("按稿子取图要同时给 --link、--page、--frame")
    key, _ = ux.parse_link(args.link)
    root, personal, global_config = workspace.paths(args.root, args.global_config)
    workspace.require_initialized(root)
    cache, warnings = global_config.parent / "figma-cache", []
    if not (cache / key / "file.json").is_file():
        raise ux.UxError("还没拆稿，先运行 ux_split.py")
    data = ux.load_file(key, cache)[0]
    nodes = accept.select_page(data, args.page)[1]
    window = next((n for b in nodes.values() for n in ux.visible(b) if n["id"] == args.frame), None)
    if window is None:
        raise ux.UxError(f"{args.page} 页没有节点 {args.frame}")
    pictures = style.Pictures(key, cache / key, args.page, root, workspace.load_config(args.root, args.global_config), warnings)
    try:
        items = [i for i in style.draft_items(window, (data.get("components") or {}, data.get("componentSets") or {})) if i["kind"] == "image"]
        pictures.download(items)
        rows, looks = {}, {}
        for item in items:
            image = pictures.original(item["node"]) if pictures.core else None
            look = hashlib.md5(repr(image.size).encode() + image.tobytes()).hexdigest() if image and min(image.size) > 3 else None
            row = rows.setdefault(look or style.plain_name(item), {"name": style.plain_name(item), "resource": pictures.suggest(item["names"]), "rects": []})
            row["rects"].append([round(v) for v in item["rect"]])
            if look:
                looks[look] = image
        known = find({h: i for h, i in looks.items() if not rows[h]["resource"]}, args.page, cache / key, warnings)
        out = root / workspace.DIRECTORY / "figma" / key / f"图-{args.page}" / "原图"
        for ident, row in rows.items():
            row["count"], row["rects"] = len(row["rects"]), row["rects"][:3]
            if row["resource"]:
                continue
            if hit := choose(known.get(ident, []), pictures):
                row["resource"], row["sure"] = hit[0], hit[1]
            if ident in looks and not (hit and hit[1]):
                out.mkdir(parents=True, exist_ok=True)
                path = out / "{}_{}.png".format(re.sub(r"[^\w-]+", "_", row["name"]), ident[:6])
                looks[ident].save(path)
                row["file"] = str(path)
    finally:
        pictures.close()
    return {**result, "pictures": list(rows.values()), "warnings": warnings}


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="拷贝、生成和检查 prefab")
    sub = parser.add_subparsers(dest="action", required=True)
    one = sub.add_parser("copy", help="拷贝来源界面并改名")
    one.add_argument("--source", nargs="+", required=True, help="来源 prefab 的绝对路径；子面板会自动带上")
    one.add_argument("--dir", required=True, help="自己的工程目录")
    one.add_argument("--rename", nargs="*", default=[], metavar="旧名=新名", help="不按默认规则改名的，都不带扩展名")
    one.add_argument("--page", choices=("PC", "HT"), required=True)
    two = sub.add_parser("draft", help="由稿子生成新界面的初版")
    two.add_argument("--root", default=".")
    two.add_argument("--global-config", default=str(Path.home() / workspace.DIRECTORY / "config.json"))
    two.add_argument("--link", required=True)
    two.add_argument("--page", choices=("PC", "HT"), required=True)
    two.add_argument("--frame", required=True, help="稿子里窗口的节点 id")
    two.add_argument("--template", required=True, help="同一端、同样皮肤的现有窗口：沿用它的皮肤和字体，不带控件")
    two.add_argument("--dir", required=True, help="自己的工程目录")
    two.add_argument("--name", required=True, help="新文件名，不带扩展名")
    two.add_argument("--panel", nargs="*", default=[], metavar="节点id=名字", help="稿子里的这些分组做成面板，编辑器以后换不了父节点，要先分好")
    three = sub.add_parser("check", help="检查结构")
    three.add_argument("--dir", required=True)
    three.add_argument("--root", help="项目目录：再查按钮的框和图是否一样大、光效盖不盖得满按钮")
    three.add_argument("--only", nargs="*", default=[])
    three.add_argument("--pc", help="PC 工程目录：列出互通端比 PC 少的控件；代码用没用到由 ux_code.py 查")
    five = sub.add_parser("grids", help="按总表补回被清零的九宫")
    five.add_argument("--dir", required=True)
    five.add_argument("--root", required=True, help="项目目录，九宫总表在里面")
    five.add_argument("--only", nargs="*", default=[])
    five.add_argument("--apply", action="store_true", help="写文件")
    four = sub.add_parser("pictures", help="取图：更新美术上传的目录，列出稿子窗口用到的图对应哪个资源，没有的导出原图")
    four.add_argument("--art", help="美术给的 SVN 地址（含 pencil_res/），只更新这个目录")
    four.add_argument("--root", default=".")
    four.add_argument("--global-config", default=str(Path.home() / workspace.DIRECTORY / "config.json"))
    four.add_argument("--link")
    four.add_argument("--page", choices=("PC", "HT"))
    four.add_argument("--frame", help="稿子里窗口的节点 id")
    args = parser.parse_args(argv)
    try:
        if args.action == "copy":
            renames = dict(r.split("=", 1) for r in args.rename if "=" in r)
            result = {"ok": True, **copy(args.source, args.dir, renames, args.page)}
        elif args.action == "draft":
            result = {"ok": True, **draft(args)}
        elif args.action == "grids":
            result = {"ok": True, **refill(args.dir, args.root, args.only, args.apply)}
        elif args.action == "pictures":
            result = {"ok": True, **fetch(args)}
        else:
            result = check(args.dir, args.only, args.pc, args.root)
    except (ux.UxError, workspace.WorkspaceError, OSError) as error:
        result = {"ok": False, "error": str(error)}
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
