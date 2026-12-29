#!/usr/bin/env python3
"""UX 样式检查：拿交互稿里的组件和 prefab 逐个控件比资源、位置尺寸、文字颜色、字号和内容。

流程见 references/ux-accept.md「样式检查」。稿子按游戏实际尺寸画，能直接比数值；图片拿稿子原图和
工程 TCP 逐像素比，不靠看图。只读 prefab 和资源，不改文件。先用 ux_split.py 拆稿。
稿子原图只在缺少时请求一次 Figma 并缓存；取不到图或解不了 TCP 时退回比名字，判断不了的才标“要看图”。

配置 `<项目>/.mhxy-workspace/figma/<文件 key>/样式-<页>.json`：
  {"pairs": [{"board": "画板 id", "prefab": "文件名或绝对路径", "frame": "可选：稿子窗口节点 id", "status": ["可选：代码打开界面时切到的状态名"]}],
   "decisions": {"差异编号": {"result": "不是问题|待确认", "note": "原因"}}}
退出码：0 跑完（不代表没有差异）；1 失败。
"""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ux_accept as accept  # noqa: E402
import ux_driven  # noqa: E402
import ux_effect  # noqa: E402
import tcp_view  # noqa: E402
import ux_preview  # noqa: E402
import ux_split as ux  # noqa: E402
import workspace  # noqa: E402

MOVE = 3  # 图片位置、尺寸允许的误差（像素）；稿子缩放和切九宫会差一两个像素
TEXT_MOVE = 6  # 文字受对齐和行高影响，放宽
SAME_COLOR = 32  # 每个通道差这么多以内肉眼难分，不报
MIN_OVERLAP = 0.4  # 重叠比例低于它不算同一个控件
EDGE = 24  # 对照图在窗口外多留的边
SAME_PIXELS = 8  # 同一张图的平均色差在 3 以内，不同的图在 25 以上
RESOURCE_ROOT = os.environ.get("MHXY_RES_ROOT", r"O:\pc_all\xyq_all_res")  # _test 里没有的资源从这里找
COMMON = ("newuniversal2020", "newuniversal2021_yellow")  # 通用控件目录，用来提示稿子要的是哪个资源
DECISIONS = ("不是问题", "待确认")
MANY = 5  # 一条规则放过这么多处以上就列出来
PROGRAM = "程序内容"  # 脚本自己下的结论：代码会填、会改，静态的值不用和稿子一样
FINE = ("不是问题", PROGRAM)
FEW = 3  # 稿子窗口里取到的内容少于它，说明那里贴的是图，没数据可比
KINDS = ("资源不同", "文字颜色不同", "字号不同", "文字不同", "位置或尺寸不同", "稿子有、prefab 没对上", "示意内容没有控件", "稿子没有、界面多出来", "各界面画得不一致", "临时资源", "要看图")
RESOURCE = re.compile(r"[A-Za-z]+\d*_\S")  # yellow_btn_黄按钮、img_框；“内底板”这种中文组件名认不出资源


# ---------- 稿子 ----------

def rect(node, origin=(0, 0)):
    box = node.get("absoluteBoundingBox") or {}
    return ((box.get("x") or 0) - origin[0], (box.get("y") or 0) - origin[1], box.get("width") or 0, box.get("height") or 0)


def paint(node):
    fills = [f for f in node.get("fills") or [] if f.get("visible", True)]
    return fills[-1] if fills else {}


def hex_color(fill):
    return "#%02X%02X%02X" % tuple(round(fill["color"][c] * 255) for c in "rgb") if fill.get("type") == "SOLID" else None


def text_colors(node):
    """一段文字用到的全部颜色。"""
    overrides, table = node.get("characterStyleOverrides") or [], node.get("styleOverrideTable") or {}
    main, result = hex_color(paint(node)), []
    if len(overrides) < len(node["characters"]) or 0 in overrides:
        result.append(main)
    for key in dict.fromkeys(overrides):
        if key:
            style = table.get(str(key), {})
            result.append(hex_color(paint(style)) if style.get("fills") else main)
    return [c for c in dict.fromkeys(result) if c]


def sliced(node, parent):
    """切成“名字_1”到“名字_9”（或 3 块）的底图合回一张；不是切片返回 None。"""
    base = re.fullmatch(r"(.+)_\d", node.get("name", ""))
    if not base or not parent:
        return None
    run, here = [], False  # 同名的两套切片挨着放时，从 _1 重新开始算另一张
    for child in parent.get("children", []):
        found = re.fullmatch(re.escape(base[1]) + r"_(\d)", child.get("name", ""))
        if not found or paint(child).get("type") != "IMAGE":
            continue
        if found[1] == "1":
            if here:
                break
            run = []
        run.append(child)
        here = here or child is node
    if not here or len(run) not in (3, 9):
        return None
    boxes = [rect(c) for c in run]
    left, top = min(b[0] for b in boxes), min(b[1] for b in boxes)
    size = max(b[0] + b[2] for b in boxes) - left, max(b[1] + b[3] for b in boxes) - top
    return {"id": run[0]["id"], "type": "GROUP", "name": base[1], "children": run,
            "absoluteBoundingBox": {"x": left, "y": top, "width": size[0], "height": size[1]}}


def draft_items(window, components):
    """窗口里的图片和文字。九宫格切片归到所在的组件，只算一个。"""
    origin, items, seen = rect(window)[:2], [], set()

    def names_of(node):
        component = components[0].get(node.get("componentId"), {})
        group = components[1].get(component.get("componentSetId"), {})
        return [node.get("name", ""), component.get("name", ""), group.get("name", "")]

    def visit(node, chain, parent=None):
        if not node.get("visible", True) or node.get("opacity", 1) == 0:
            return
        if node["type"] == "INSTANCE":
            chain = chain + [node]
        if node["type"] == "TEXT" and node["characters"].strip():
            items.append({"kind": "text", "id": node["id"], "align": (node.get("style") or {}).get("textAlignHorizontal"), "rect": rect(node, origin), "text": node["characters"].strip(),
                          "colors": text_colors(node), "size": (node.get("style") or {}).get("fontSize")})
        elif paint(node).get("type") == "IMAGE" and (whole := sliced(node, parent)):
            if whole["id"] not in seen:
                seen.add(whole["id"])
                alias = [n for n in reversed(chain) if overlap(rect(n), rect(whole)) > 0.9]
                items.append({"kind": "image", "id": whole["id"], "node": whole, "rect": rect(whole, origin),
                              "names": [n for n in dict.fromkeys(x for a in [whole] + alias for x in names_of(a)) if n]})
        elif paint(node).get("type") == "IMAGE":
            pieces = [c for c in (parent or node).get("children", []) if c["name"].startswith("Rectangle") and paint(c).get("type") == "IMAGE"]
            owner = parent if parent and node in pieces and len(pieces) >= 3 else node
            if owner["id"] not in seen:
                seen.add(owner["id"])
                # 父组件只在和自己一样大时才是同一张图的别名
                alias = [n for n in reversed(chain) if n is not owner and overlap(rect(n), rect(owner)) > 0.9]
                items.append({"kind": "image", "id": owner["id"], "node": owner, "rect": rect(owner, origin),
                              "names": [n for n in dict.fromkeys(x for a in [owner] + alias for x in names_of(a)) if n]})
        for child in node.get("children", []):
            visit(child, chain, node)
    visit(window, [])
    return items


# ---------- prefab ----------

def find_prefab(value, root, page):
    path = Path(value)
    if not path.is_absolute():
        name = path.name if path.suffix == ".mhprefab" else path.name + ".mhprefab"
        path = root.parent / "_test" / ("ui_ht" if page == "HT" else "ui") / name
    if not path.is_file():
        raise ux.UxError(f"找不到 prefab：{path}")
    return path


def load_prefab(path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))["mhxy_data"]["MainMap"]
    except (ValueError, KeyError, TypeError):
        raise ux.UxError(f"{path.name} 不是能识别的 mhprefab") from None


def number_color(value):
    return "#%06X" % value if isinstance(value, int) and 0 <= value <= 0xFFFFFF else None


def tabs(control):
    """一排页签（GroupButton）拆成单个按钮：[(文字, 位置)]。"""
    names = [t.strip() for t in str(control.get("Text", "")).split(";")]
    width, height, gap = control.get("Width") or 0, control.get("Height") or 0, control.get("Inter") or 0
    count = control.get("Num") or len(names)
    size = ((width if width > height else height) - gap * (count - 1)) / count
    step = (size + gap, 0) if width > height else (0, size + gap)
    box = (size, height) if width > height else (width, size)
    return [(name, (k * step[0], k * step[1], *box)) for k, name in enumerate(names[:count])]


def label(control):
    """返回 (去掉颜色码的文字, 颜色)。富文本的颜色写在 #cRRGGBB 里。"""
    raw = str(control.get("PreText") or "") + str(control.get("Text") or control.get("Title") or "")
    codes = [c.upper() for c in re.findall(r"#c([0-9a-fA-F]{6})", raw)]
    plain = re.sub(r"#c[0-9a-fA-F]{6}|#S\d+|#[rnbl]", "", raw)  # #l 恢复正文颜色，和 #n 一样不显示
    plain_colors = [control.get("Color")] + ([control.get("ColorCheck")] if control.get("Type") == "GroupButton" else [])
    base = [c for c in map(number_color, plain_colors) if c]
    if codes and any(re.sub(r"#[rnbl]", "", part) for part in [re.split("#c", raw)[0], *re.findall(r"#[nl]([^#]+)", raw)]):
        codes += [c[1:] for c in base or ["#FFFFFF"]]  # 只有几个字单独上色，其余是正文颜色，没写就是白色
    return plain.strip(), list(dict.fromkeys("#" + c for c in codes)) or base


def toggle(root, path, hidden):
    """按组合里写的控件名（带类型前缀，同代码）强制显示或隐藏。"""
    control = root
    for part in path.split("."):
        children = [control[c + "Map"] for c in control.get("ObjList") or []]
        control = max((c for c in children if c.get("Name") and part.endswith(c["Name"])), key=lambda c: len(c["Name"]), default=None)
        if control is None:
            raise ux.UxError(f"组合里写的控件 {path} 不存在")
    control["forced_hidden"] = hidden


def assembled(job, find, warnings, status=()):
    """按组合把子界面拼回窗口再取控件，和预览截图用同一份组合。"""
    root, items = prefab_items(find(job["file"]), warnings, status, job["hide"], job["show"])
    for k, m in enumerate(job["mount"]):
        base = next((i["rect"] for i in items if m["to"] and i["path"].split("/")[-1].endswith(re.sub("^[a-z]+", "", m["to"].split(".")[-1]))), (0, 0))
        for item in prefab_items(find(m["file"]), warnings, status)[1]:
            x, y, w, h = item["rect"]
            items.append({**item, "path": f"[{k + 1}]{item['path']}", "rect": (x + m["x"] + base[0], y + m["y"] + base[1], w, h)})
    return root, items


def prefab_items(path, warnings, status=(), hide=(), show=()):
    """展开整棵控件树（含引用的面板）。labels、files 含各个状态下的取值，位置用默认值。

    status 给出状态名时，有这个状态的控件组只按它取值，位置和显隐也一起换。
    """
    items, used = [], set()

    def visit(control, where, x, y, pitches, states, hidden, files, folder, forced=None):
        name = control.get("Name", "")
        kind = control.get("Type", "")
        forced = dict(forced or {})
        control = {**control, **forced.get((kind, name), {})}
        x, y = x + (control.get("X") or 0), y + (control.get("Y") or 0)
        own = [control] + [{**control, **s} for s in states.get((kind, name), [])]
        hidden = hidden or control.get("forced_hidden", all(v.get("Hided") for v in own))
        files_used = list(dict.fromkeys(str(v[f]) for v in own for f in ("Filename", "Bck", "BkImg", "FrontImg") if v.get(f)))
        items.append({"path": where, "type": kind, "rect": (x, y, control.get("Width") or 0, control.get("Height") or 0),
                      "pitches": pitches, "hidden": hidden, "images": [Path(f).name for f in files_used], "files": files_used,
                      "labels": [label(v) for v in own if v.get("Text") or v.get("PreText") or v.get("Title") or kind in ("RichLabel", "Edit")],
                      "font": re.search(r"(\d+)$", str(control.get("Font") or ""))})
        if kind == "GroupButton":
            whole = items.pop()
            colors = label(control)[1]
            items.extend({**whole, "path": f"{where}[{k}]", "rect": (x + box[0], y + box[1], box[2], box[3]), "labels": [(name, colors)]}
                         for k, (name, box) in enumerate(tabs(control)))
        states = dict(states)
        known = control.get("Status3") or {}
        chosen = [s for s in status if s in known]
        used.update(chosen)
        for state in [known[s] for s in chosen] or known.values():
            for key, value in state.items():
                if isinstance(value, dict) and "|" in key:
                    target = tuple(key.split("->")[-1].split("|", 1))
                    if chosen:
                        forced[target] = {**forced.get(target, {}), **value}
                    else:
                        states.setdefault(target, []).append(value)
        if kind.startswith("ScrollPanel"):
            gap = control.get("Gap") if isinstance(control.get("Gap"), (int, float)) else 0
            pitches = pitches + [((control.get("ItemWidth") or 0) + gap, (control.get("ItemHeight") or 0) + gap)]
        for child in control.get("ObjList") or []:
            if isinstance(control.get(child + "Map"), dict):
                visit(control[child + "Map"], f"{where}/{child}", x, y, pitches, states, hidden, files, folder, forced)
        if kind == "RefPanel" and control.get("UIName"):
            target = folder / Path(control["UIName"]).name
            if target in files:
                return
            if not target.is_file():
                warnings.append(f"{path.name} 引用的 {target.name} 不在本地，里面的控件没查")
                return
            visit({**load_prefab(target), "X": 0, "Y": 0}, f"{where}→{target.stem}", x, y, pitches, {}, hidden, files + [target], folder)
    root = load_prefab(path)
    for name in (*hide, *show):
        toggle(root, name, name in hide)
    visit({**root, "X": 0, "Y": 0}, path.stem, 0, 0, [], {}, False, [path], path.parent)
    if set(status) - used:
        warnings.append(f"{path.name} 里没有状态：{'、'.join(sorted(set(status) - used))}")
    return root, items


# ---------- 图片 ----------

class Pictures:
    """稿子原图、稿子截图和工程 TCP 的像素比较。缺 Pillow、解码库或资源时 same() 返回 None。"""

    def __init__(self, key, cache, page, root, config, warnings):
        self.key, self.cache, self.page, self.config, self.warnings = key, cache, page, config, warnings
        container = "wzife_ht" if page == "HT" else "wzife"
        bases = [root.parent / "_test", Path(RESOURCE_ROOT)]
        self.folders = [b / c for b in bases for c in dict.fromkeys((container, "wzife"))]
        self.frames, self.boards, self.core, self.image, self.failed, self.unsure = {}, {}, None, None, False, ""
        try:
            from PIL import Image
            self.image = Image
            Image.MAX_IMAGE_PIXELS = None
            self.core = tcp_view.TcpCore(tcp_view.find_dll())
        except ImportError:
            self.unsure = "没装 Pillow"
        except (tcp_view.TcpViewError, OSError) as error:
            self.unsure = f"不能解码 TCP：{error}"
        if self.unsure:
            warnings.append(f"{self.unsure}，图片只比名字")

    def close(self):
        if self.core:
            self.core.close()

    def download(self, items):
        """补齐用到的稿子原图；地址清单整份稿子只请求一次。"""
        if not self.core or self.failed:
            return
        folder, listing = self.cache / "fills", self.cache / "fills.json"
        refs = {ref for i in items if i["kind"] == "image" for ref in self.refs(i["node"])[1]}
        missing = [ref for ref in refs if not (folder / f"{ref}.png").is_file()]
        if not missing:
            return
        folder.mkdir(parents=True, exist_ok=True)
        try:
            urls = json.loads(listing.read_bytes())["meta"]["images"] if listing.is_file() else {}
            if any(ref not in urls for ref in missing):
                request = Request(f"https://api.figma.com/v1/files/{self.key}/images")
                request.add_unredirected_header("X-Figma-Token", ux.load_token(self.config))
                with urlopen(request, timeout=60) as response:
                    data = response.read()
                urls = json.loads(data)["meta"]["images"]
                workspace.atomic_write(listing, data)

            def fetch(ref):
                with urlopen(Request(urls[ref]), timeout=60) as response:
                    workspace.atomic_write(folder / f"{ref}.png", response.read())
            with ThreadPoolExecutor(8) as pool:
                list(pool.map(fetch, [ref for ref in missing if urls.get(ref)]))
            if left := sum(not urls.get(ref) for ref in missing):
                self.lack(f"Figma 没给 {left} 张图的地址")
        except (HTTPError, URLError, OSError, ValueError, KeyError, ux.UxError) as error:
            reason = f"HTTP {error.code}" if isinstance(error, HTTPError) else type(error).__name__
            if isinstance(error, HTTPError) and error.code == 403 and listing.is_file():
                listing.unlink()  # 图片地址会过期，下次重新取清单
            self.failed = True  # 令牌或地址有问题时再请求也一样，这次不再试
            self.lack(reason + ("，Figma 令牌失效" if reason in ("HTTP 401", "HTTP 403") else ""))

    def lack(self, reason):
        self.unsure = f"稿子原图没取全（{reason}）"
        if (text := f"{self.unsure}，缺的只比名字") not in self.warnings:
            self.warnings.append(text)

    @staticmethod
    def refs(node):
        """返回 (切片节点, 用到的图片编号)。"""
        pieces = [c for c in node.get("children", []) if paint(c).get("type") == "IMAGE"] or [node]
        return pieces, [ref for ref in dict.fromkeys(paint(p).get("imageRef") for p in pieces) if ref]

    def original(self, node):
        """稿子控件用的原图；九宫格切成 9 张的拼回去。"""
        pieces, refs = self.refs(node)
        paths = {ref: self.cache / "fills" / f"{ref}.png" for ref in refs}
        if not refs or not all(p.is_file() for p in paths.values()):
            return None
        images = {ref: self.image.open(p).convert("RGBA") for ref, p in paths.items()}
        if len(refs) == 1:
            return images[refs[0]]
        spots = {(round(rect(p)[0]), round(rect(p)[1])): images[paint(p)["imageRef"]] for p in pieces if paint(p).get("imageRef")}
        xs, ys = sorted({x for x, _ in spots}), sorted({y for _, y in spots})
        if len(spots) != len(xs) * len(ys):
            return None
        widths, heights = [spots[x, ys[0]].width for x in xs], [spots[xs[0], y].height for y in ys]
        result = self.image.new("RGBA", (sum(widths), sum(heights)))
        for i, x in enumerate(xs):
            for j, y in enumerate(ys):
                result.paste(spots[x, y], (sum(widths[:i]), sum(heights[:j])))
        return result

    def tcp(self, name):
        if name not in self.frames:
            path = next((f / name for f in self.folders if (f / name).is_file()), None)
            images = []
            try:
                for index in range(min(self.core.header(path)["frames"], 8) if path else 0):
                    layer = self.core.frame(path, index)
                    if layer:
                        images.append(self.image.frombytes("RGBA", (layer.w, layer.h), bytes(layer.pixels)))
            except (tcp_view.TcpViewError, OSError) as error:
                self.warnings.append(f"解不了 {name}：{error}")
            self.frames[name] = images
        return self.frames[name]

    def color_gap(self, a, b, share=None):
        """平均色差；给了 share 就取该分位数，不受盖在上面的文字影响。"""
        from PIL import ImageChops, ImageStat
        if abs(a.width - b.width) > 2 or abs(a.height - b.height) > 2:
            return None

        def solid(image):
            back = self.image.new("RGBA", image.size, (128, 128, 128, 255))
            back.alpha_composite(image)
            return back.convert("RGB")
        gap = ImageChops.difference(solid(a), solid(b.resize(a.size)))
        if share is None:
            return sum(ImageStat.Stat(gap).mean) / 3
        histogram, total = gap.convert("L").histogram(), 0
        for value, count in enumerate(histogram):
            total += count
            if total >= share * a.width * a.height:
                return value

    def shown(self, board, node):
        """稿子截图里这个控件的样子，缩回 1 倍。"""
        path = accept.picture_path(self.cache, board["id"])
        if board["id"] not in self.boards:
            self.boards[board["id"]] = self.image.open(path).convert("RGBA") if path.is_file() else None
        image = self.boards[board["id"]]
        if image is None:
            return None
        scale = image.width / (board["absoluteBoundingBox"].get("width") or image.width)
        x, y, width, height = rect(node, ux.position(board))
        size = max(1, round(width)), max(1, round(height))
        return image.crop([round(v * scale) for v in (x, y, x + width, y + height)]).resize(size)

    def same(self, board, item, files):
        """任一状态的图和稿子一致就是 True；都解出来了但都不一致是 False；没法比是 None。"""
        if not self.core:
            return None
        frames = [f for name in files for f in self.tcp(name)]
        original = self.original(item["node"])
        if original is None or not frames:
            return None
        gaps = [self.color_gap(original, f) for f in frames]
        if any(g is not None and g <= SAME_PIXELS for g in gaps):
            return True
        looks = self.shown(board, item["node"])  # 把底图拉伸好再导出的整图，和稿子上的样子比
        gaps = [self.color_gap(f, looks, 0.6) for f in frames] if looks else []
        return any(g is not None and g <= SAME_PIXELS for g in gaps)

    def suggest(self, names):
        """通用目录里和稿子组件同名的资源。"""
        for name in filter(None, map(resource, names)):
            for folder in self.folders:
                for common in COMMON:
                    if (folder / common / f"{name}.tcp").is_file():
                        return f"{common}/{name}.tcp"
        return ""


# ---------- 比较 ----------

def overlap(a, b):
    width = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
    height = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
    if width <= 0 or height <= 0:
        return 0
    return width * height / (a[2] * a[3] + b[2] * b[3] - width * height)


def placed(item, target):
    """滚动列表里只有一个模板，按格子间距平移到离目标最近的一格。"""
    x, y, w, h = item["rect"]
    for px, py in item["pitches"]:
        if px > 0:
            x += max(0, round((target[0] - x) / px)) * px
        if py > 0:
            y += max(0, round((target[1] - y) / py)) * py
    return x, y, w, h


def resource(name):
    """组件名或文件名 → 可比较的资源名；认不出返回 None。"""
    name = re.sub(r"\.tcp$", "", name.strip().split("/")[-1])
    name = re.sub(r"(\s*\d+|\s*0{2,}\d+)$", "", name) if re.search(r"\s\d+$|0{2,}\d+$", name) else name
    name = re.sub(r"^(btn|img)_(?=(yellow|blue)_)", "", name).strip()
    return name if RESOURCE.match(name) else None


def same_resource(names, files):
    left = {r for r in map(resource, names) if r}
    right = {r for r in map(resource, files) if r}
    if not left or not right:
        return None
    return any(a == b or (min(len(a), len(b)) >= 5 and (a.endswith(b) or b.endswith(a))) for a in left for b in right)


def plain_name(item):
    """给人看的名字；image 123 这类自动命名没有意义，统一叫“贴图”，便于合并。"""
    return next((n for n in item["names"] if not re.match(r"(image|Rectangle|Frame|Group)\b[\s_\w]*$", n)), "贴图")


def sample(item):
    """只有自动命名或头像、道具这类内容名的图，是示意内容，由代码填。"""
    return all(re.match(r"(image|Component|Group|Frame|Rectangle|图片)\b[\s_\w]*$|[\d\s]+$|模型|头像|角色头像|角色模型|道具|召唤兽|以图搜图|图标_|武器图标", n) for n in item["names"])


def close_color(a, b):
    return all(abs(int(a[k:k + 2], 16) - int(b[k:k + 2], 16)) <= SAME_COLOR for k in (1, 3, 5))


def placeholder(a, b):
    """只有数字不同，是示意数值。"""
    strip = lambda t: re.sub(r"[\d\s/%.+-]", "", t)
    return strip(a) == strip(b)


def squeeze(text):
    return re.sub(r"\s", "", text)


def near(a, b):
    """文字框和控件框的差：左、中、右任一对齐就算横向一致。"""
    dx = min(abs(a[0] - b[0]), abs(a[0] + a[2] / 2 - b[0] - b[2] / 2), abs(a[0] + a[2] - b[0] - b[2]))
    dy = min(abs(a[1] - b[1]), abs(a[1] + a[3] / 2 - b[1] - b[3] / 2))
    return dx, dy


def match(draft, controls):
    """返回 [(稿子控件, prefab 控件或 None, 平移后的位置, 是否按文字对上)]。"""
    pairs = []
    shown = [c for c in controls if not c["hidden"]]
    for item in draft:
        target = item["rect"]
        if item["kind"] == "text":
            exact = [c for c in shown if any(squeeze(t) == squeeze(item["text"]) for t, _ in c["labels"])]
            if exact:
                best = min(exact, key=lambda c: sum(near(target, placed(c, target))))
                pairs.append((item, best, placed(best, target), True))
                continue
            pool = [c for c in shown if c["labels"]]
        else:
            pool = [c for c in shown if c["images"]]
        ranked = []
        for control in pool:
            box = placed(control, target)
            score = overlap(target, box)
            if item["kind"] == "image" and score > MIN_OVERLAP and same_resource(item["names"], control["images"]):
                score += 1  # 位置接近时优先同名资源
            if item["kind"] == "text" and max(near(target, box)) <= 2 * TEXT_MOVE:  # 控件常比文字宽很多，看对齐，不看重叠
                score = 1 + MIN_OVERLAP - sum(near(target, box)) / 100
            elif item["kind"] == "text":  # 文字框常比控件小，中心落在控件里也算
                cx, cy = target[0] + target[2] / 2, target[1] + target[3] / 2
                if box[0] <= cx <= box[0] + box[2] and box[1] <= cy <= box[1] + box[3] and box[3] < target[3] * 2.5:
                    score = max(score, MIN_OVERLAP + 0.01)
            ranked.append((score, -box[2] * box[3], control["path"], control, box))
        best = max(ranked, key=lambda r: r[:3], default=None)
        pairs.append((item, best[3], best[4], False) if best and best[0] > MIN_OVERLAP else (item, None, None, False))
    return pairs


def window_score(draft, controls):
    """只有内容和位置都接近才得分，避免把窗口认错或错位。"""
    score = 0
    for item, control, box, exact in match(draft, controls):
        if control is None:
            continue
        if item["kind"] == "text":
            score += 3 if exact and max(near(item["rect"], box)) <= 2 * TEXT_MOVE else 0
        elif max(abs(a - b) for a, b in zip(item["rect"], box)) <= 2 * MOVE:
            score += 2 if same_resource(item["names"], control["images"]) else 1
    return score


def windows_in(board, origin):
    """画板里像窗口的节点，找不到对应窗口时列给调用方挑。"""
    found = {}
    for node in ux.visible(board):
        x, y, width, height = rect(node, origin)
        if node["type"] in ("FRAME", "INSTANCE", "GROUP", "COMPONENT") and width >= 150 and height >= 100 and (
                re.search(r"弹窗|界面|dlg|tips|底板|面板", node["name"], re.I)):
            found.setdefault((round(x), round(y), round(width), round(height)), f"{node['id']}（{node['name']}，%d×%d）" % (width, height))
    return list(found.values())


def locate(board, root, controls, components):
    """面板嵌在别的窗口里时没有同尺寸的节点：用同名文字和资源投票算出偏移，再取落在面板范围内的控件。"""
    items, votes = draft_items(board, components), {}
    for item in items:
        for control in controls:
            if control["hidden"] or control["pitches"]:
                continue
            if any(squeeze(t) == squeeze(item["text"]) for t, _ in control["labels"] if t) if item["kind"] == "text" else (
                    control["images"] and same_resource(item["names"], control["images"])
                    and max(abs(item["rect"][k] - control["rect"][k]) for k in (2, 3)) <= 4):
                shift = [item["rect"][k] + (item["rect"][k + 2] - control["rect"][k + 2]) / 2 - control["rect"][k] for k in (0, 1)]
                votes.setdefault((round(shift[0] / 6), round(shift[1] / 6)), []).append((item, control["path"], shift))
    best = max(votes.values(), key=lambda v: len({p for _, p, _ in v}), default=[])
    if len(best) < 3 or len({p for _, p, _ in best}) < 2:
        return None, None, 0
    middle = lambda k: sorted(v[2][k] for v in best)[len(best) // 2]
    x, y, width, height = middle(0), middle(1), root.get("Width") or 0, root.get("Height") or 0
    ids = {v[0]["id"] for v in best}
    holder = board  # 含有这些控件的最小节点；下层窗口露出来的内容不算
    while True:
        smaller = next((c for c in holder.get("children", []) if ids <= {n["id"] for n in ux.visible(c)}), None)
        if smaller is None:
            break
        holder = smaller
    inside = {n["id"] for n in ux.visible(holder)}
    left, top = ux.position(board)
    window = {"id": holder["id"], "name": f"{holder['name']}，按内容定位",
              "absoluteBoundingBox": {"x": left + x, "y": top + y, "width": width, "height": height}}
    kept = []
    for item in items:
        a, b, w, h = item["rect"]
        if item["id"] in inside and x <= a + w / 2 <= x + width and y <= b + h / 2 <= y + height and w * h <= width * height * 1.1:
            kept.append({**item, "rect": (a - x, b - y, w, h)})
    return window, kept, window_score(kept, controls)


def settle(window, draft, controls, size=(0, 0)):
    """稿子的窗口框常把露在外面的关闭按钮算进去，整体差十来个像素：按多数控件的偏移对齐，返回 (窗口, 控件)。"""
    shifts = Counter()
    for item, control, box, exact in match(draft, controls):
        if control is None or control["pitches"] or not (exact or item["kind"] == "image" and same_resource(item["names"], control["images"])):
            continue
        if exact:  # 文字框比控件小，左边和竖直中线对齐才说明是同一处
            shifts[round(item["rect"][0] - box[0]), round(item["rect"][1] + item["rect"][3] / 2 - box[1] - box[3] / 2)] += 1
        elif max(abs(item["rect"][k] - box[k]) for k in (2, 3)) <= MOVE:
            shifts[round(item["rect"][0] - box[0]), round(item["rect"][1] - box[1])] += 1
    if not shifts:
        return window, draft
    (dx, dy), _ = shifts.most_common(1)[0]
    near_by = sum(n for (x, y), n in shifts.items() if abs(x - dx) <= 1 and abs(y - dy) <= 1)
    if near_by < 4 or 2 * near_by < sum(shifts.values()) or max(abs(dx), abs(dy)) <= MOVE or max(abs(dx), abs(dy)) > 40:
        return window, draft
    place = window["absoluteBoundingBox"]
    moved = {**window, "absoluteBoundingBox": {**place, "x": place["x"] + dx, "y": place["y"] + dy, "width": place["width"] - dx, "height": place["height"] - dy}}
    if all(0 <= a - b <= 20 for a, b in zip(rect(moved)[2:], size)):
        moved["absoluteBoundingBox"].update(width=size[0], height=size[1])  # 多出来的是关闭按钮
    return moved, [{**i, "rect": (i["rect"][0] - dx, i["rect"][1] - dy, *i["rect"][2:])} for i in draft]


def inside(board, place, components):
    """直接给出窗口在画板里的位置时，取落在里面的内容；整张截图没有内容，只用来出对照图。"""
    x, y, width, height = place
    left, top = ux.position(board)
    kept = [{**i, "rect": (i["rect"][0] - x, i["rect"][1] - y, *i["rect"][2:])} for i in draft_items(board, components)
            if x <= i["rect"][0] + i["rect"][2] / 2 <= x + width and y <= i["rect"][1] + i["rect"][3] / 2 <= y + height
            and i["rect"][2] * i["rect"][3] <= width * height * 1.1]
    return {"id": "at", "name": "按给的位置", "absoluteBoundingBox": {"x": left + x, "y": top + y, "width": width, "height": height}}, kept


def find_window(board, root, controls, components, frame):
    """在画板里找和 prefab 尺寸接近、内容最像的窗口。"""
    nodes = [n for n in ux.visible(board) if n["type"] in ("FRAME", "INSTANCE", "GROUP", "COMPONENT")]
    if frame:
        chosen = next((n for n in nodes if n["id"] == frame), None)
        if chosen is None:
            raise ux.UxError(f"画板里没有节点 {frame}")
        items = draft_items(chosen, components)
        return chosen, items, window_score(items, controls)
    size, best = (root.get("Width") or 0, root.get("Height") or 0), (0, None, None)
    for node in nodes:
        _, _, width, height = rect(node)
        if abs(width - size[0]) > max(12, size[0] * 0.05) or abs(height - size[1]) > max(12, size[1] * 0.05):
            continue
        items = draft_items(node, components)
        score = window_score(items, controls)
        if score > best[0]:
            best = (score, node, items)
    window, items, score = locate(board, root, controls, components)
    return (window, items, score) if score > best[0] else (best[1], best[2], best[0])


def number(*parts):
    """差异编号只取决于内容，重跑不变。"""
    return "S" + hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()[:6]


def differences(prefab, root, draft, controls, window_size=None, pictures=None, board=None):
    """返回 (差异列表, 皮肤画的底板, 由代码填的文字数)。同一控件的同类差异合并；编号只取决于内容，重跑不变。"""
    found, skinned, dynamic = {}, [], 0

    def add(kind, item, control, wanted, actual, same=""):
        """same 相同的合并成一条。"""
        where = re.sub(r"\d+$", "*", control["path"]) if control else ""  # Bg1、Bg2……成排的同款控件算一处
        name = "" if not item else item["text"] if item["kind"] == "text" else plain_name(item)
        ident = number(prefab, kind, where, name if item and item["kind"] == "image" or not control else "", same or wanted)
        entry = found.setdefault(ident, {"id": ident, "kind": kind, "where": where, "rects": [], "draft": wanted, "actual": actual, "name": name,
                                         "control": control and {k: control[k] for k in ("path", "type", "pitches")}, "exact": exact})
        if item and item["rect"] not in entry["rects"]:
            entry["rects"].append(item["rect"])
    skin = bool(root.get("Filename")) and root.get("Type") == "Dialog"
    size = (0, 0, root.get("Width") or 0, root.get("Height") or 0)
    for item, control, box, exact in match(draft, controls):
        target = item["rect"]
        if skin and item["kind"] == "image" and control is None and re.search(r"关闭|close", "".join(item["names"]), re.I) and target[1] < 45:
            skinned.append(item["names"][0])
            continue
        if skin and item["kind"] == "image" and (overlap(target, size) > 0.8 or target[1] < 45 and target[3] <= 40 and (
                control is None or control["type"] == "Dialog")):
            skinned.append(item["names"][0])  # 底板、顶条、关闭按钮由窗口皮肤画，prefab 里没有单独控件
            continue
        measure = "%d×%d" % target[2:]
        shown = f"{'、'.join(item['names'][:2])}，{measure}" if item["kind"] == "image" else f"“{ux.flat(item['text'])}”"
        if item["kind"] == "image" and sample(item):
            if control is None and target[2] * target[3] < size[2] * size[3] / 8:
                add("示意内容没有控件", {**item, "names": ["示意图"]}, None, f"示意图，{measure}", "没有控件，多半由代码创建", measure)
            else:
                dynamic += 1
            continue
        if control is None:
            add("稿子有、prefab 没对上", item, None, shown, "没有位置接近的控件", "" if item["kind"] == "text" else measure)
            continue
        delta = [round(b - a) for a, b in zip(target, box)]
        if item["kind"] == "image":
            files = "、".join(dict.fromkeys(control["files"]))
            pixels = pictures.same(board, item, control["files"]) if pictures else None
            same = pixels or same_resource(item["names"], control["images"])
            if not same and control["type"] in ("Item", "ItemBox") and max(map(abs, delta)) > MOVE:
                dynamic += 1  # 格子里的道具图标由代码放
                continue
            if not same and same is None and pixels is None:
                add("要看图", item, control, shown, files, measure + files)
            elif not same:
                wanted = pictures.suggest(item["names"]) if pictures else ""
                add("资源不同", item, control, shown + (f"（工程里有 {wanted}）" if wanted else ""), files, measure + files)
            if max(map(abs, delta)) > MOVE:
                add("位置或尺寸不同", item, control, "%d,%d %d×%d" % target, "%d,%d %d×%d" % box, str(delta))
            continue
        texts = [c for t, c in control["labels"] if squeeze(t) == squeeze(item["text"])] if exact else [c for _, c in control["labels"]]
        if not exact:
            if control["pitches"] or not any(t for t, _ in control["labels"]) or any(t and placeholder(t, item["text"]) for t, _ in control["labels"]):
                dynamic += 1  # 列表模板和空文本由代码填，静态比不了
            else:
                add("文字不同", item, control, shown, "、".join(dict.fromkeys(f"“{ux.flat(t)}”" for t, _ in control["labels"] if t)))
        if item["colors"] and any(texts) and control["type"] != "Dialog" and not any(close_color(a, b) for group in texts for a in item["colors"] for b in group):
            add("文字颜色不同", item, control, "、".join(item["colors"]), "、".join(dict.fromkeys(c for group in texts for c in group)),
                "、".join(item["colors"]))
        elif exact and len(item["colors"]) > 1 and all(len(group) < 2 for group in texts):  # 没写颜色的也要报
            add("文字颜色不同", item, control, "分段上色 " + "、".join(item["colors"]), "整段一个颜色", "分段")
        if item["size"] and control["font"] and abs(int(control["font"][1]) - item["size"]) >= 1:
            add("字号不同", item, control, f"{item['size']:g}", control["font"][1])
        off = near(target, box)
        if max(off) > TEXT_MOVE and control["type"] not in ("Dialog", "GroupButton"):
            add("位置或尺寸不同", item, control, "文字 %d,%d %d×%d" % target, "控件 %d,%d %d×%d" % box, f"文字{round(off[0])},{round(off[1])}")
    if window_size and max(abs(a - b) for a, b in zip(window_size, size[2:])) > MOVE:
        add("位置或尺寸不同", None, controls[0], "窗口 %d×%d" % window_size, "窗口 %d×%d" % size[2:])
    temporary = sorted({f for c in controls for f in c["files"] if "linshi" in f.lower().split("/")[:-1]})
    if temporary:
        add("临时资源", None, None, "正式目录的资源", "、".join(temporary))
    return list(found.values()), skinned, dynamic


def shapes(window):
    """稿子里不是图片的色块、渐变和线：界面常用一张图来画。"""
    origin = rect(window)[:2]
    return [rect(n, origin) for n in ux.visible(window) if n["type"] not in ("TEXT", "FRAME", "INSTANCE", "GROUP")
            and (paint(n).get("type", "IMAGE") != "IMAGE" or [x for x in n.get("strokes") or [] if x.get("visible", True)])]


def covered(draft, controls):
    """稿子里有对应内容的控件：直接对上的，和叠在同一位置、大小相近的（底框和图标叠放时只会对上一个）。"""
    places = [i["rect"] for i in draft if i["kind"] == "image"]
    return {c["path"] for _, c, _, _ in match(draft, controls) if c} | {
        c["path"] for c in controls if any(overlap(p, placed(c, p)) > MIN_OVERLAP for p in places)}


def shown_name(control):
    return next((t for t, _ in control["labels"] if t), "") or (control["files"] or [""])[0]


def extras(prefab, controls, used):
    """一直显示、稿子里没有的图片和按钮；used 要合并这个 prefab 对照过的全部画板。"""
    found = {}
    for c in controls:
        if c["hidden"] or c["path"] in used or c["type"] not in ("Image", "Button", "GroupButton") or not shown_name(c) or min(c["rect"][2:]) <= 4:
            continue
        kind, where = "稿子没有、界面多出来", re.sub(r"\d+$", "*", c["path"])
        ident = number(prefab, kind, where, shown_name(c))
        found.setdefault(ident, {"id": ident, "kind": kind, "where": where, "rects": [], "draft": "没有", "actual": shown_name(c),
                                 "name": "", "exact": False, "control": {k: c[k] for k in ("path", "type", "pitches")}})["rects"].append(c["rect"])
    return list(found.values())


def inconsistent(prefabs):
    """成组的图标（Icon1、Icon2……）在不同界面用的图部分相同、部分不同，多半有一处画错；稿子自己也会画错，所以只比 prefab。"""
    groups = {}
    for name, controls in prefabs.items():
        for c in controls:
            if not c["hidden"] and c["type"] == "Image" and c["files"] and re.search(r"\d$", c["path"]):
                groups.setdefault((name, re.sub(r"\d+$", "*", c["path"])), set()).add(re.sub("^底图", "", Path(c["files"][0]).stem.split("_")[-1]))
    groups, found = sorted((k, v) for k, v in groups.items() if len(v) >= 3), []
    for k, ((name, where), icons) in enumerate(groups):
        for (other, place), theirs in groups[k + 1:]:
            if name != other and icons & theirs and icons != theirs:
                left, right = "、".join(sorted(icons)), "、".join(sorted(theirs))
                found.append({"id": number(where, place, left, right), "kind": "各界面画得不一致", "where": f"{where} 和 {place}", "rects": [],
                              "draft": left, "actual": right, "name": ""})
    return found


# ---------- 输出 ----------

def mark(cache, board_id, board, window, found, target, real=None):
    """左边是稿子，框出差异；有预览截图时右边放游戏界面代码画出来的样子，同样大小。"""
    source = accept.picture_path(cache, board_id)
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return False
    if not source.is_file():
        return False
    Image.MAX_IMAGE_PIXELS = None
    left, top = ux.position(board)
    x, y, width, height = rect(window, (left, top))
    x, y, width, height = x - EDGE, y - EDGE, width + 2 * EDGE, height + 2 * EDGE  # 关闭按钮常露在窗口外
    with Image.open(source) as opened:
        scale = opened.width / (board["absoluteBoundingBox"].get("width") or opened.width)
        image = opened.convert("RGB").crop([round(v * scale) for v in (x, y, x + width, y + height)])
    draw = ImageDraw.Draw(image)
    for item in found:
        for place in item["rects"]:
            a, b, w, h = (place[0] + EDGE) * scale, (place[1] + EDGE) * scale, place[2] * scale, place[3] * scale
            draw.rectangle([a, b, a + w, b + h], outline="red", width=2)
            draw.text((a + 3, b + 2), item["id"], fill="red")
    if real and real.is_file():
        with Image.open(real) as opened:
            shot = opened.convert("RGB").crop((ux_preview.LEFT - EDGE, ux_preview.TOP - EDGE, ux_preview.LEFT - EDGE + round(width), ux_preview.TOP - EDGE + round(height)))
        both = Image.new("RGB", (image.width * 2 + 20, image.height), "gray")
        both.paste(image, (0, 0))
        both.paste(shot.resize(image.size), (image.width + 20, 0))
        image = both
    target.parent.mkdir(parents=True, exist_ok=True)
    image.save(target)
    return True


def shot_name(title):
    """预览截图的文件名：prefab 名去掉工程前缀和 _UI。"""
    found = re.search(r"(?:^|_)((?:Dialog|Panel)_.+?)(?:_UI)?(?:\.mhprefab)?$", title)
    return found[1] if found else title


def beside_effect(reports, effects, folder):
    """有效果图的界面：效果图和我们的截图放一起看，最终要和效果图一致。"""
    out = []
    for board in dict.fromkeys(r["board_id"] for r in reports if r["board_id"] in effects):
        some = [r for r in reports if r["board_id"] == board]
        out += ["", f"### {some[0]['board']}"] + [t for p in effects[board] for t in ("", f"![效果图](<{p}>)")]
        shots = [r for r in some if (folder / r["real"]).is_file()]
        out += [t for r in shots for t in ("", f"![现在：{r['prefab']}](<{r['real']}>)")] or ["", "还没有界面截图，先跑 ux_verify.py。"]
    return ["", "## 效果图对照", "", "界面样子以效果图为准：逐张比布局、间距、用图、颜色。和下面稿子的差异冲突时，照效果图改，差异记“不是问题”并写明效果图是这样。"] + out if out else []


def render(name, page, reports, decisions, warnings, beside=()):
    rows = [f for r in reports for f in r["found"]]
    left = [f for f in rows if f["id"] not in decisions]
    listed = lambda r: [f for f in r["found"] if decisions.get(f["id"], {}).get("result") not in FINE]
    out = [f"# {name}：{page} 样式检查", "", f"由 `ux_style.py` 生成，重跑会覆盖；结论写进 `样式-{page}.json` 的 `decisions`。", "",
           f"比了 {len(reports)} 个 prefab，差异 {len(rows)} 处，其中 {len(left)} 处还没处理。" +
           "、".join(f"{k} {n}" for k, n in Counter(f["kind"] for f in left).items())]
    waiting = [f for f in rows if decisions.get(f["id"], {}).get("result") == "待确认"]
    if waiting:
        out += ["", "## 需要你决定", ""] + [f"- **{f['id']}** {f['kind']}{'，' if f['name'] else ''}{ux.flat(f['name'] or '')}：稿子 {f['draft']}，现在 {f['actual']}。"
                                       f"{ux.flat(decisions[f['id']]['note'])}" for f in waiting]
    if warnings:
        out += ["", "## 没查到的", ""] + [f"- {w}" for w in warnings]
    out += ["", "## 对照范围", "", "由代码填的文字、图标和窗口皮肤要在客户端里看。判为“不是问题”的只计数，原因在 JSON 里。", "",
            "| prefab | 稿子画板 | 对上 | 由代码填 | 窗口皮肤 | 不是问题 |", "| --- | --- | --- | --- | --- | --- |"]
    out += [f"| {r['prefab']} | {r['board']} | {r['matched']}/{r['items']} | {r['dynamic']} | {r['skin'] or '-'} | {len(r['found']) - len(listed(r))} |"
            for r in reports]
    out += beside
    for r in reports:
        if not listed(r):
            continue
        out += ["", f"## {r['prefab']}", "", f"对照稿子：{r['board']}，窗口节点 {r['frame']}（{r['frame_name']}），稿子控件 {r['items']} 个，对上 {r['matched']} 个；{r['dynamic']} 处文字或图标由代码填，要在客户端里看。"]
        if r["skin"]:
            out += [f"窗口皮肤 `{r['skin']}`；稿子的底板和顶条：{'、'.join(dict.fromkeys(r['skinned'])) or '没认出'}。截图确认是否一致。"]
        if r["picture"]:
            out += ["", f"![差异位置]({r['picture']})"]
        for kind in KINDS:
            some = [f for f in listed(r) if f["kind"] == kind]
            if some:
                out += ["", f"### {kind}（{len(some)}）", "", "| 编号 | 稿子控件 | 稿子 | 现在 | prefab 控件 | 结论 |", "| --- | --- | --- | --- | --- | --- |"]
                for f in some:
                    decision = decisions.get(f["id"], {})
                    done = f"{decision['result']}：{ux.flat(decision['note'])}" if decision else ""
                    cells = [f["id"], (f["name"] or "") + (f"（{len(f['rects'])} 处）" if len(f["rects"]) > 1 else ""), f["draft"], f["actual"], f["where"], done]
                    out.append("| " + " | ".join(ux.flat(c) if c else "-" for c in cells) + " |")
    if filled := [(r, f) for r in reports for f in r["found"] if decisions.get(f["id"], {}).get("result") == PROGRAM]:
        out += ["", f"## 程序内容（{len(filled)}）", "", "代码会填、会改，不用和稿子一样；觉得归错了，在 `decisions` 里写“待确认”就会重新列出来。", ""]
        out += [f"- {shot_name(r['prefab'])} {ux.flat(f['name'] or f['where'].split('/')[-1])}：{f['kind']}，{decisions[f['id']]['note']}" for r, f in filled]
    return "\n".join(out) + "\n"


def settled_by_rules(config, reports):
    """rules 里写的条件都符合就套用同一个结论：同一种原因的差异只写一次。单条写的 decisions 优先。

    只写了界面、种类的规则不生效：整个界面这一类差异以后都不会再报。返回 (结论, 提醒)。
    """
    decisions, unused, used = dict(config.get("decisions") or {}), [], []
    for rule in config.get("rules") or []:
        wanted = {k: v for k, v in rule.items() if k in ("prefab", "kind", "name", "draft", "actual", "where")}
        if not wanted or not all(wanted.values()) or rule.get("result") not in DECISIONS or not rule.get("note"):
            raise ux.UxError(f"rules 每条要写条件（不能留空，空的会盖住所有差异）、result（{'、'.join(DECISIONS)}）和 note：{rule}")
        hits = [(f["id"], r["prefab"]) for r in reports for f in r["found"] if all(v in {**f, "prefab": r["prefab"]}[k] for k, v in wanted.items())]
        shown, places = json.dumps(wanted, ensure_ascii=False), len({p for _, p in hits})
        if not hits:
            unused.append(f"没用到的规则，可以删：{shown}")
        elif not wanted.keys() & {"name", "draft", "actual", "where"}:
            unused.append(f"规则太宽，没有生效，要写明是哪个控件或内容（name、where、draft、actual）：{shown}，会放过 {len(hits)} 处")
            continue
        else:
            used.append((len(hits), places, shown))
        for ident, _ in hits:
            decisions.setdefault(ident, {"result": rule["result"], "note": rule["note"]})
    if many := sorted((u for u in used if u[0] > MANY), reverse=True):
        unused.append(f"{len(used)} 条规则在用，这些放过得多，确认每条都是同一个原因：{'；'.join(f'{shown} {n} 处、{places} 个界面' for n, places, shown in many)}")
    return decisions, unused


def best_page(groups, load, board, components, pair):
    """叠在一起的页签，稿子一次只画一页：每页单独试，返回最像的 (控件, 截图名后缀, 其余页的后缀)。"""
    best, others = None, set()
    for group in groups:
        for one in group:
            top, controls = load([p for p in group if p != one], [one])
            draft = (inside(board, pair["at"], components) if pair.get("at") else find_window(board, top, controls, components, pair.get("frame")))[1] or []
            score = sum(1 + exact for _, c, _, exact in match(draft, controls) if c)
            others.add(f"@{one}")
            if best is None or score > best[0]:
                best = score, controls, f"@{one}"
    return best[1], best[2], others - {best[2]}


def program(found, root, prefab):
    """这条差异是不是程序内容；是就返回依据，没有依据返回空，留给人看。"""
    if found["kind"] == "示意内容没有控件":
        return "头像、模型、道具这类示意图，由代码创建"
    control = found.get("control")
    if not control:
        return ""
    changed = ux_driven.touched(str(root), control["path"], control["type"], prefab, bool(control["pitches"]))
    name = control["path"].split("/")[-1]
    if found["kind"] == "文字不同" and "文字" in changed:
        return f"代码会设 {name} 的文字"
    if found["kind"] == "文字不同" and re.fullmatch(r"[\d\s/%.+-]+", found["name"] or "") and not re.search(r"\d", found["actual"]):
        return "稿子写的是示意数值"
    if found["kind"] == "文字颜色不同" and "颜色" in changed:
        return f"代码设 {name} 的文字时带了颜色"
    if found["kind"] == "资源不同" and "图片" in changed:
        return f"代码会换 {name} 的图"
    if found["kind"] == "位置或尺寸不同" and ("位置" in changed or "文字" in changed and not found["exact"]):
        return f"代码会改 {name}，稿子那处是示意内容"
    if found["kind"] == "稿子没有、界面多出来" and changed & {"图片", "显隐"}:
        return f"代码控制 {name} 显示什么、显不显示"
    return ""


def compare_pairs(config, page, folder, cache, root, boards, nodes, components, pictures, reports, warnings, layout=None):
    pages_seen, pages_left = {}, {}
    seen, used, windows = {}, {}, []  # used 只记稿子内容对得上的 prefab；对上不到一半说明稿子里那块是截图，查不了多余控件
    for pair in config.get("pairs") or []:
        if pair.get("board") not in nodes:
            raise ux.UxError(f"{page} 页没有画板 {pair.get('board')}")
        board = nodes[pair["board"]]
        if pair.get("ui"):
            jobs, outside = ux_preview.plan(config["dir"], layout, [pair["ui"]], [root.parent / "_test"])
            top, controls = assembled(jobs[0], lambda f: Path(outside.get(f) or Path(config["dir"]) / f), warnings, pair.get("status", ()))
            title = pair["ui"]
        else:
            path = find_prefab(pair["prefab"], root, page)
            top, controls = prefab_items(path, warnings, pair.get("status", ()))
            title = path.name
        if pair.get("as"):
            title = pair["as"]  # 同一个窗口在几个画板里各比一次时用来区分
        if pages := ux_preview.stacked(top, *((jobs[0]["hide"], jobs[0]["show"]) if pair.get("ui") else ())):
            def again(hide, show, pair=pair):
                if pair.get("ui"):
                    return assembled({**jobs[0], "hide": [*jobs[0]["hide"], *hide], "show": [*jobs[0]["show"], *show]}, lambda f: Path(outside.get(f) or Path(config["dir"]) / f), [], pair.get("status", ()))
                return prefab_items(path, [], pair.get("status", ()), hide, show)
            controls, shown, unseen = best_page(pages, again, board, components, pair)
            pages_seen.setdefault(title, set()).add(shown)
            pages_left.setdefault(title, set()).update(unseen)
        else:
            shown = ""
        seen.setdefault(title, controls)
        if pair.get("at"):
            (window, draft), score = inside(board, pair["at"], components), 1
        else:
            window, draft, score = find_window(board, top, controls, components, pair.get("frame"))
        if window is None or not (score or pair.get("frame")):
            warnings.append(f"{title}（{top.get('Width')}×{top.get('Height')}）：画板里没找到对得上的窗口。确认画板对不对，或用 frame 指定节点，"
                            f"候选：{'；'.join(windows_in(board, ux.position(board))[:12]) or '无，稿子里可能是整张截图，只能看图比'}")
            continue
        window, draft = settle(window, draft, controls, (top.get("Width") or 0, top.get("Height") or 0))
        pictures.download(draft)
        if len(draft) >= FEW and "按" not in window["name"] and 2 * sum(1 for m in match(draft, controls) if m[1]) >= len(draft):
            used.setdefault(title, set()).update(covered(draft + [{"kind": "image", "rect": r, "names": []} for r in shapes(window)], controls))
        found, skinned, dynamic = differences(title, top, draft, controls, rect(window)[2:], pictures, board)
        picture = f"图-{page}/样式-{Path(title).stem}.png"
        reports.append({"prefab": title, "board_id": pair["board"], "real": f"图-{page}/预览/{shot_name(pair.get('ui') or title)}{shown}.png", "board": ux.names(boards[pair["board"]]), "frame": window["id"], "frame_name": window["name"],
                        "items": len(draft), "matched": sum(1 for m in match(draft, controls) if m[1]), "skin": top.get("Filename"),
                        "skinned": skinned, "dynamic": dynamic, "found": found, "picture": picture})
        reports[-1]["pair"], reports[-1]["shown"] = pair, shown.lstrip("@")
        reports[-1]["data"] = len(draft) >= FEW and 2 * reports[-1]["matched"] >= len(draft)  # 对上不到一半，说明稿子里贴的是图
        reports[-1]["place"] = rect(window, ux.position(board))
        reports[-1]["controls"] = [{"path": c["path"], "type": c["type"], "rect": c["rect"]} for c in controls if not c["hidden"]]
        windows.append((pair["board"], board, window, folder / f"图-{page}" / "预览" / f"{shot_name(pair.get('ui') or title)}{shown}.png"))
    for name, left in pages_left.items():
        if left := left - pages_seen[name]:
            warnings.append(f"{shot_name(name)} 这些页签没和稿子比过：{'、'.join(sorted(p.lstrip('@') for p in left))}")
    first = {r["prefab"]: r for r in reversed(reports)}
    for name, report in first.items():
        report["found"] += extras(name, seen[name], used[name]) if name in used else []
    for name in sorted(seen.keys() - used.keys()):
        buttons = dict.fromkeys(filter(None, (shown_name(c) for c in seen[name] if not c["hidden"] and c["type"] in ("Button", "GroupButton"))))
        if buttons:
            warnings.append(f"{name} 没有稿子数据可比，对着稿子的图逐个确认这些按钮该不该有：{'、'.join(buttons)}")
    if reports:
        reports[0]["found"] += inconsistent(seen)
    decisions, unused = settled_by_rules(config, reports)
    warnings += unused
    for report in reports:
        for f in report["found"]:
            if why := program(f, root, report["prefab"]):
                decisions.setdefault(f["id"], {"result": PROGRAM, "note": why})
    for report, (board_id, board, window, real) in zip(reports, windows):
        left = [f for f in report["found"] if decisions.get(f["id"], {}).get("result") not in FINE]
        if not (left or real.is_file()) or not mark(cache, board_id, board, window, left, folder / report["picture"], real):
            report["picture"] = None
    return decisions


def guess(folder, boards, nodes, components, layout=None, only=()):
    """给工程里每个界面找对应的画板和窗口，返回 (pairs, 没找到的界面)。同一个界面对上几个画板时都写上，用 as 区分。"""
    layout, pairs, missing = layout or {}, [], []
    mounted = set() if only else {m["ui"] for one in layout.values() for m in one.get("mount", [])} | {one.get("ui") for one in layout.values()}
    jobs, _ = ux_preview.plan(folder, layout, only)
    for job in jobs:
        if job["name"] in mounted:
            continue  # 拼在别的窗口里一起比
        top, controls = assembled(job, lambda f: Path(folder) / f, [])
        shown = [c for c in controls if not c["hidden"] and (c["images"] or any(t for t, _ in c["labels"]))]
        hits = []
        for ident in boards:
            window, draft, score = find_window(nodes[ident], top, controls, components, None)
            exact = {squeeze(i["text"]) for i, c, _, same in match(draft or [], controls) if same and i["kind"] == "text"}
            if window is not None and score >= max(8, len(shown) * 0.4) and len(exact) >= 2:
                hits.append((score, ident))
        best = max(hits, default=(0, None))[0]
        hits = [h for h in sorted(hits, reverse=True) if h[0] >= best * 0.6]
        pairs += [{"board": i, "ui": job["name"], **({"as": f"{job['name']}-{n + 1}"} if n else {})} for n, (_, i) in enumerate(hits)]
        if not hits:
            missing.append(job["name"])
    return pairs, missing


def run(args):
    key, _ = ux.parse_link(args.link)
    root, personal, global_config = workspace.paths(args.root, args.global_config)
    workspace.require_initialized(root)
    cache = global_config.parent / "figma-cache" / key
    if not (cache / "file.json").is_file():
        raise ux.UxError("还没拆稿，先运行 ux_split.py")
    data, _ = ux.load_file(key, cache.parent, {})
    boards, nodes = accept.select_page(data, args.page)
    page, folder = args.page.strip().upper(), personal / "figma" / key
    source = folder / f"样式-{page}.json"
    if not source.is_file():
        raise ux.UxError(f"没有 {source}，先写明每个 prefab 对应哪个画板，格式见 ux-accept.md")
    try:
        config = json.loads(source.read_text(encoding="utf-8-sig"))
    except ValueError as error:
        raise ux.UxError(f"{source.name} 不是合法 JSON：{error}") from None
    decisions = config.get("decisions") or {}
    bad = [i for i, d in decisions.items() if d.get("result") not in DECISIONS or not d.get("note")]
    if bad:
        raise ux.UxError(f"decisions 要写 result（{'、'.join(DECISIONS)}）和 note：{'、'.join(bad)}")
    settings = workspace.load_config(args.root, args.global_config)
    components, reports, warnings = (data.get("components") or {}, data.get("componentSets") or {}), [], []
    pictures = Pictures(key, cache, page, root, settings, warnings)
    source = folder / f"组合-{page}.json"
    layout = json.loads(source.read_text(encoding="utf-8")) if source.is_file() else {}
    try:
        decisions = compare_pairs(config, page, folder, cache, root, boards, nodes, components, pictures, reports, warnings, layout)
    except (KeyError, ValueError) as error:
        raise ux.UxError(f"样式-{page}.json 或组合-{page}.json 写得不对：{error}") from None
    finally:
        pictures.close()
    if not reports and not warnings:
        raise ux.UxError("pairs 是空的")
    used = {pair["board"] for pair in config["pairs"]}
    unpaired = [ux.names(b) for i, b in boards.items() if i not in used]
    warnings += [f"画板“{name}”没有对应的 prefab" for name in unpaired]
    warnings += [note] if (note := ux_effect.state(folder, page)) else []
    ids = {f["id"] for r in reports for f in r["found"]}
    pictured = folder / f"图-{page}"
    pictured.mkdir(parents=True, exist_ok=True)
    workspace.atomic_write(pictured / "对照.json", json.dumps([  # 给 ux_report.py 打分、出验收报告用
        {"title": r["prefab"], "board": r["board"], "board_id": r["board_id"], "draft": str(accept.picture_path(cache, r["board_id"])),
         "board_width": (nodes[r["board_id"]].get("absoluteBoundingBox") or {}).get("width"), "place": r["place"], "shot": r["real"], "controls": r["controls"],
         "open": [{"kind": f["kind"], "name": f["name"] or f["where"], "draft": f["draft"], "actual": f["actual"], "note": decisions.get(f["id"], {}).get("note", "")}
                  for f in r["found"] if decisions.get(f["id"], {}).get("result") not in FINE]} for r in reports], ensure_ascii=False).encode("utf-8"))
    report = folder / f"样式-{page}.md"
    workspace.atomic_write(report, render(data.get("name", key), page, reports, decisions, warnings,
                                             beside_effect(reports, ux_effect.references(folder, page), folder)).encode("utf-8"))
    return {"report": str(report), "prefabs": {r["prefab"]: {"frame": r["frame"], "items": r["items"], "matched": r["matched"],
            "differences": dict(Counter(f["kind"] for f in r["found"]))} for r in reports},
            "open": len(ids - set(decisions)), "unpaired": unpaired, "unsure": pictures.unsure,
            "pairs": [{"pair": p, "board": ux.names(boards[p["board"]]), **next(({"data": r["data"], "shown": r["shown"]} for r in reports if r["pair"] is p), {"data": False, "shown": ""})}
                      for p in config["pairs"]],
            "waiting": [f"{r['prefab']} {f['name'] or f['where']}：{decisions[f['id']]['note']}" for r in reports for f in r["found"]
                        if decisions.get(f["id"], {}).get("result") == "待确认"], "stale_decisions": sorted(set(config.get("decisions") or {}) - ids), "warnings": warnings}


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="比较交互稿和 prefab 的资源、位置、文字颜色和字号")
    parser.add_argument("--root", default=".")
    parser.add_argument("--global-config", default=str(Path.home() / workspace.DIRECTORY / "config.json"))
    parser.add_argument("--link", required=True)
    parser.add_argument("--page", default="PC", help="稿子的页面名，如 PC、HT")
    try:
        result = {"ok": True, **run(parser.parse_args(argv))}
    except (ux.UxError, workspace.WorkspaceError, OSError) as error:
        result = {"ok": False, "error": str(error)}
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
