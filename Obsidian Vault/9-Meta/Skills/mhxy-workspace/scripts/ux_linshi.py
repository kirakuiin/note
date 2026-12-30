#!/usr/bin/env python3
"""管理界面里的临时图（路径里任何一层目录叫 linshi）：放进工程、找正式图、换掉。

临时图是从稿子上直接抠下来的图，只在找不到现成的图、用组件也拼不出来时用。GUI 出图前照常开发、提交工程、进游戏看，提测时才拦。
正式路径以 GUI 提交的为准；GUI 提交到 linshi 的，请他们改路径。

  add      --dir <工程> --name <界面英文名> --pictures <png> [...]
           把抠下来的图转成 tcp，放进工程的 linshi/<界面英文名>/，返回控件里要写的路径；同名的覆盖
  list     --dir <工程> [...]            哪些界面、哪些控件用了临时图，工程里还留着哪些临时图文件（换完要删）。只读，几秒
  match    --dir <工程> [--other <另一端工程>] [--search]
           给每张临时图找正式图：另一端同名控件用的图、通用目录和两端工程用过的目录里的图（按九宫拉到同样大小逐像素比）；
           --search 再查按图找资源的库（慢，要几分钟，放后台；会漏掉要靠九宫拉伸的底图，所以不能只靠它）。
           same_use 是长得不一样、但用途和大小合适的（线、按钮、页签），由人看图选；
           parts 是大图拆开后每一块能用的底板：same 一样，plate 只有边框像（中间还画着别的东西）。
           输出核对图和给 GUI 的缺图清单
  replace  --dir <工程> --map 临时图=正式图 [...] [--apply]   两层数据一起换，九宫按工程的表改；不加 --apply 只列出要改的地方

登记文件 <项目>/.mhxy-workspace/临时图.json：{"keep": {"临时图": "谁确认可以保留"}}，提测时放行。
只写界面负责人确认过可以保留的（如跟着线上界面复制来的），不自己写。
退出码：0 没有要处理的；1 有临时图、有问题或没跑成。
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import struct
import subprocess
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ux_editor  # noqa: E402
import ux_prefab as prefab  # noqa: E402
import ux_split as ux  # noqa: E402
import ux_style as style  # noqa: E402
import workspace  # noqa: E402

SAME, CLOSE = 2, 10  # 平均色差（0~255）：不超过 SAME 且没有明显不同的地方算同一张，不超过 CLOSE 算相似
CONVERTER = Path("P:/pencil_res/client_tool/resconverter/ResConverter.exe")
BIG = 100  # 宽高都超过它的单帧图当底板看，拆开找
SPOT = 24  # 单个像素差到这么多就看得出来


def page_of(folder):
    return "HT" if Path(folder).name.startswith("M") else "PC"


def registered(root):
    """登记过界面工程的目录（样式-<页>.json 的 dir）。"""
    found = {}
    for path in sorted((Path(root) / workspace.DIRECTORY / "figma").glob("*/样式-*.json")):
        try:
            folder = json.loads(path.read_text(encoding="utf-8-sig")).get("dir")
        except (OSError, ValueError, AttributeError):
            raise ux.UxError(f"{path} 读不出来") from None
        if folder:
            found[Path(folder)] = path
    return list(found)


def leftovers(folder, keep=()):
    """工程里的临时图文件；png2tcp 是编辑器在本机转图用的，不进 SVN，不算。"""
    folder = Path(folder)
    names = {re.sub(r"^wzife/|\.\w+$", "", n) for n in keep}
    return sorted(p.relative_to(folder).as_posix() for top in folder.iterdir() if top.is_dir() and top.name not in ("png2tcp", ".svn")
                  for d in [top, *top.rglob("*")] if d.is_dir() and d.name.lower() == "linshi"
                  for p in d.rglob("*") if p.is_file() and re.sub(r"^.*?wzife(_ht)?/|\.\w+$", "", p.relative_to(folder).as_posix()) not in names)


def gate(root, folders=(), skip=()):
    """提测前：登记过的界面工程和项目 _test 里的同名界面都不能有临时图，工程里也不能留着临时图文件，只放行 keep。skip 是别的需求的工程。返回 (问题, 说明)。"""
    root = Path(root).resolve()
    folders = list(dict.fromkeys([*map(Path, folders), *(f for f in registered(root) if f not in skip)]))
    if not folders:
        return [], ["没有登记界面工程，没查临时图；这次改了界面的，加 --ui <界面工程目录>"]
    problems, keep = [], prefab.linshi_keep(root)
    for folder in folders:
        if not folder.is_dir():
            problems.append(f"界面工程目录不存在，没法查临时图：{folder}")
            continue
        copies = root.parent / "_test" / ("ui_ht" if page_of(folder) == "HT" else "ui")
        for path in sorted(folder.glob("*.mhprefab")):
            for place, one in (("工程", path), ("_test", copies / path.name)):
                if one.is_file():
                    problems += [f"{place} {path.name}：{name}（{'、'.join(where)}）" for name, where in prefab.linshi(prefab.load(one)[0]).items() if name not in keep]
        if files := leftovers(folder, keep):
            problems.append(f"{folder.name} 里还留着 {len(files)} 个临时图文件，如 {files[0]}；确认没有别处在用，连 _test 里的一起删")
    return problems, []


def usages(folder):
    """{临时图: {界面文件: [控件]}}。"""
    found = {}
    for path in sorted(Path(folder).glob("*.mhprefab")):
        for name, where in prefab.linshi(prefab.load(path)[0]).items():
            found.setdefault(name, {})[path.name] = where
    return found


# ---------- add ----------

def add(folder, name, pictures):
    """抠下来的 png 转成 tcp 放进工程的临时目录，和 GUI 的正式图分开放。"""
    from PIL import Image
    folder = Path(folder)
    if not re.fullmatch(r"\w+", name or "", re.ASCII):
        raise ux.UxError("--name 写界面的英文名，只用字母、数字、下划线")
    files = [Path(p).resolve() for p in pictures]
    if bad := [str(p) for p in files if p.suffix.lower() != ".png" or not p.is_file()]:
        raise ux.UxError(f"不是能用的 png：{'、'.join(bad)}")
    if len({p.stem.lower() for p in files}) < len(files):
        raise ux.UxError("有重名的图，先改名")
    if not CONVERTER.is_file():
        raise ux.UxError(f"没有转图工具 {CONVERTER}，确认 P 盘已连接")
    target = folder / ("_test_ht/wzife_ht" if page_of(folder) == "HT" else "_test_pc/wzife") / "linshi" / name
    target.mkdir(parents=True, exist_ok=True)
    added, notes = {}, []
    for path in files:
        out = target / f"{path.stem}.tcp"
        out.unlink(missing_ok=True)  # 转换失败时不能把旧图当成新图
        subprocess.run([str(CONVERTER), "totcp2", str(path), str(out)], capture_output=True, timeout=60)
        if not out.is_file():
            raise ux.UxError(f"{path.name} 没转出来")
        added[path.name] = f"linshi/{name}/{out.name}"
        with Image.open(path) as image:
            if min(image.size) > BIG:
                notes.append(f"{path.name} 是 {image.width}×{image.height} 的大图：底板、数值框先用通用图拼，只抠里面真正没有的图案")
    return {"ok": True, "added": added, "notes": notes}


# ---------- match ----------

def nine(image, size, grid):
    """按九宫 (左, 右, 上, 下) 把图拉到 size。"""
    (w, h), (width, height), (left, right, top, bottom) = image.size, size, grid
    if left + right >= min(w, width) or top + bottom >= min(h, height):
        return None
    if abs(w - width) > 1 and not left + right or abs(h - height) > 1 and not top + bottom:
        return None  # 这个方向没有九宫，按钮、进度条不会拉伸，硬拉着比会误判成一致
    result = image.copy().resize(size)
    for a, b, c, d in ((0, left, 0, left), (left, w - right, left, width - right), (w - right, w, width - right, width)):
        for e, f, g, k in ((0, top, 0, top), (top, h - bottom, top, height - bottom), (h - bottom, h, height - bottom, height)):
            if b > a and f > e and d > c and k > g:
                result.paste(image.crop((a, e, b, f)).resize((d - c, k - g)), (c, g))
    return result


def gap(a, b):
    """两张同样大小的图垫在黑底和白底上比，返回 (平均色差, 看得出不同的像素占比)，取差得多的一次。

    a 是连着界面底色切下来的（整张不透明，b 只有边角透明）时，垫 a 角上的颜色比，不把四角算成差别。
    """
    from PIL import Image, ImageChops, ImageStat
    worst, backs = (0, 0), [(0, 0, 0, 255), (255, 255, 255, 255)]
    clear = b.getchannel("A")
    if a.getchannel("A").getextrema()[0] == 255 and clear.getextrema()[0] < 255 and ImageStat.Stat(clear).mean[0] > 230:
        backs = [a.getpixel((0, 0))]
    for color in backs:
        flat = []
        for image in (a, b):
            back = Image.new("RGBA", image.size, color)
            back.alpha_composite(image)
            flat.append(back.convert("RGB"))
        bands = ImageChops.difference(*flat).split()
        most = ImageChops.lighter(ImageChops.lighter(bands[0], bands[1]), bands[2]).histogram()
        total = sum(most)
        worst = max(worst, (sum(v * n for v, n in enumerate(most)) / total, sum(most[SPOT:]) / total))
    return worst


def compare(temporary, candidate, grid):
    """每一帧都比，返回最差一帧的 (平均色差, 不同像素占比)；帧数不够或大小对不上返回 None。"""
    if not temporary or len(candidate) < len(temporary):
        return None
    worst = (0, 0)
    for a, b in zip(temporary, candidate):
        if a.size != b.size:
            b = nine(b, a.size, grid) if grid and any(grid) else None
            if b is None:
                return None
        worst = max(worst, gap(a, b))
        if worst[0] > CLOSE:
            return None
    return worst


def resized(temporary, candidate, grid):
    """正式图只差几个像素、又不能往那个方向拉时，控件该改成多大：返回 [宽, 高]，不像就返回 None。进度条、按钮常见。"""
    if not temporary or not candidate:
        return None
    size, own, grid = temporary[0].size, candidate[0].size, grid or (0, 0, 0, 0)
    want = tuple(size[i] if grid[2 * i] + grid[2 * i + 1] else own[i] for i in (0, 1))
    if want == size or any(abs(want[i] - size[i]) > 4 for i in (0, 1)):
        return None
    result = compare([temporary[0].resize(want)], candidate[:1], grid)
    return list(want) if result and result[0] <= SAME else None


def by_use(temporary, candidates):
    """长得不一样、但能当同一种东西用的正式图：线对线，多状态的按钮、页签对帧数够且大小合适的。按颜色接近排，最多 5 个。

    candidates：{资源: (各帧, 九宫)}。
    """
    if not temporary:
        return []
    first, found = temporary[0], []
    line = min(first.size) <= 3
    if not line and len(temporary) < 2:
        return []
    for name, (frames, grid) in candidates.items():
        if len(frames) < len(temporary):
            continue
        own, grid = frames[0], grid or (0, 0, 0, 0)
        fits = [abs(own.size[i] - first.size[i]) <= 4 or grid[2 * i] + grid[2 * i + 1] > 0 and own.size[i] <= first.size[i] * 2 for i in (0, 1)]
        if not all(fits):
            continue
        if line:
            if min(own.size) > 3 or (own.width > own.height) != (first.width > first.height):
                continue
        elif (own.width > own.height) != (first.width > first.height):
            continue
        found.append((gap(first, own.resize(first.size))[0], name))
    return [name for _, name in sorted(found)[:5]]


def blocks(image, least=16):
    """按透明的缝把图拆成几块，返回 [(左, 上, 右, 下)]；太小的不要。"""
    def runs(line):
        start, result = None, []
        for i, solid in enumerate([*line, False]):
            if solid and start is None:
                start = i
            elif not solid and start is not None:
                result.append((start, i))
                start = None
        return result

    def cut(box):
        """先横后竖切，两个方向都切不动就是一块。"""
        part = mask.crop(box)
        width, height = part.size
        data = part.tobytes()
        rows = runs([any(data[y * width:(y + 1) * width]) for y in range(height)])
        columns = runs([any(data[x::width]) for x in range(width)])
        if len(rows) > 1 or len(columns) > 1:
            pieces = [(box[0], box[1] + a, box[2], box[1] + b) for a, b in rows] if len(rows) > 1 else [(box[0] + a, box[1], box[0] + b, box[3]) for a, b in columns]
            return [b for p in pieces for b in cut(p)]
        if not rows:
            return []
        return [(box[0] + columns[0][0], box[1] + rows[0][0], box[0] + columns[0][1], box[1] + rows[0][1])]
    mask = image.getchannel("A").point(lambda v: 255 if v > 8 else 0)
    return [b for b in cut((0, 0, *image.size)) if b[2] - b[0] >= least and b[3] - b[1] >= least]


def rim(image, wide=8):
    """只留四周一圈，中间挖空：底板上画着别的东西时比边框。"""
    result = image.copy()
    result.paste((0, 0, 0, 0), (wide, wide, image.width - wide, image.height - wide))
    return result


def parts(image, plates):
    """大图每一块能用哪张底板：[{"box": [x, y, 宽, 高], "same": [...], "plate": [...]}]。plates：{资源: (图, 九宫)}，四个方向都有九宫的。"""
    result = []
    for box in blocks(image):
        piece, same, similar = image.crop(box), [], []
        if min(piece.size) < 40:
            continue
        for name, (plate, grid) in plates.items():
            pulled = nine(plate, piece.size, grid)
            if pulled is None:
                continue
            if same_picture(whole := gap(piece, pulled)):
                same.append((whole[0], name))
                continue
            edge = gap(rim(piece), rim(pulled))
            area = 1 - max(0, piece.width - 16) * max(0, piece.height - 16) / (piece.width * piece.height)
            if edge[0] / area <= CLOSE:
                similar.append((edge[0], name))
        result.append({"box": [box[0], box[1], *piece.size], "same": [n for _, n in sorted(same)[:3]], "plate": [n for _, n in sorted(similar)[:3]]})
    return result


def possible(names, looks, table, folders):
    """只读文件头，留下可能一样的 {资源: [临时图]}：帧数够，大小相同或有九宫能拉过去。资源在网络盘上，同时读。"""
    def header(name):
        for folder in folders:
            try:
                with open(folder / name, "rb") as f:
                    return struct.unpack("<2s5H", f.read(12))
            except (OSError, struct.error):
                continue
        return None
    with ThreadPoolExecutor(16) as threads:
        heads = dict(zip(names, threads.map(header, names)))
    result = {}
    for name, head in heads.items():
        if not head:
            continue
        kind, _, directions, frames, width, height = head
        grid = table.get(re.sub(r"\.tcp$", "", name.lower())) or (0, 0, 0, 0)
        for temporary, images in looks.items():
            if images and kind in (b"SP", b"TP") and directions * frames >= len(images) and (
                    images[0].size == (width, height) or any(grid) or max(abs(images[0].width - width), abs(images[0].height - height)) <= 4):
                result.setdefault(name, []).append(temporary)
    return result


def same_picture(result):
    return bool(result) and result[0] <= SAME and result[1] <= 0.01


def used_pictures(folder):
    """界面 {去掉 M 的文件名: {控件: 图}}，只取运行时数据。"""
    result = {}
    for path in Path(folder).glob("*.mhprefab"):
        own = result.setdefault(path.name.removeprefix("M"), {})
        for _, _, _, control in prefab.tree(prefab.load(path)[0])[0]:
            if str(control.get("Filename", "")).endswith(".tcp"):
                own[control.get("Name")] = control["Filename"].removeprefix("wzife/")
    return result


def match(folder, root, other, search, config):
    folder, page, warnings = Path(folder), page_of(folder), []
    uses = usages(folder)
    if not uses:
        return {"ok": True, "pictures": []}
    pictures = style.Pictures("", folder, page, root, config, warnings)
    pictures.folders.insert(0, folder / ("_test_ht/wzife_ht" if page == "HT" else "_test_pc/wzife"))
    if not pictures.core:
        raise ux.UxError(f"解不了 TCP，没法比图：{'；'.join(warnings)}")
    try:
        table = {**prefab.grids(root, page), **prefab.slices(folder / "grid.txt")}
        theirs, mine = used_pictures(other) if other else {}, used_pictures(folder)
        used = {f for one in (*theirs.values(), *mine.values()) for f in one.values()}
        nearby = {f.rsplit("/", 1)[0] for f in used if "/" in f and not prefab.is_linshi(f)} | set(style.COMMON)
        pool = {f"{d}/{p.name}" for d in nearby for base in pictures.folders if (base / d).is_dir() for p in (base / d).glob("*.tcp")}
        looks = {name: pictures.tcp(name) for name in uses}
        looked = {}
        if search:
            first = {name: frames[0] for name, frames in looks.items() if frames}
            out = root / workspace.DIRECTORY / "tmp"
            out.mkdir(parents=True, exist_ok=True)
            keys = {re.sub(r"\W+", "_", name): name for name in first}
            looked = {keys[k]: v for k, v in prefab.find({k: first[n] for k, n in keys.items()}, page, out, warnings).items() if k in keys}
        hits = {f[0] for one in looked.values() for f in one}
        maybe = possible(sorted(n for n in pool | used | hits if not prefab.is_linshi(n)), looks, table, pictures.folders)
        rows, pairs = [], []
        for number, (name, places) in enumerate(uses.items(), 1):
            frames = looks[name]
            if not frames:
                warnings.append(f"找不到或解不了 {name}")
            peers = {}
            for file, controls in places.items():
                for control in controls:
                    if hit := theirs.get(file.removeprefix("M"), {}).get(control.rsplit("/", 1)[-1]):
                        peers.setdefault(hit, None)
            found, states, sizes = [], [], []
            for file in (f for f, wanted in maybe.items() if name in wanted):
                result = compare(frames, pictures.tcp(file), table.get(re.sub(r"\.tcp$", "", file.lower())))
                if not result and len(frames) > 1 and same_picture(compare(frames[:1], pictures.tcp(file), table.get(re.sub(r"\.tcp$", "", file.lower())))):
                    states.append(file)  # 临时图的按下、禁用等状态多是自己调色生成的，只有平时的样子可靠
                if not result and (want := resized(frames, pictures.tcp(file), table.get(re.sub(r"\.tcp$", "", file.lower())))):
                    sizes.append({"file": file, "control_size": want})
                if result:
                    found.append({"file": file, "difference": round(result[0], 1), "same": same_picture(result)})
            found.sort(key=lambda f: (not f["same"], f["file"] not in peers, f["difference"]))
            row = {"number": number, "temporary": name, "size": list(frames[0].size) if frames else None, "frames": len(frames), "used_by": places,
                   "same": [f["file"] for f in found if f["same"]][:5], "same_first_frame": states[:5], "same_if_resized": sizes[:3], "similar": [f for f in found if not f["same"]][:3],
                   "other_end": [p for p in peers if not prefab.is_linshi(p)]}
            if not (row["same"] or states or sizes):
                pick = {f: (pictures.tcp(f), table.get(re.sub(r"\.tcp$", "", f.lower()))) for f, wanted in maybe.items() if name in wanted}
                row["same_use"] = by_use(frames, pick)
                if len(frames) == 1 and min(frames[0].size) > BIG:
                    row["parts"] = parts(frames[0], {f: (images[0], grid) for f, (images, grid) in pick.items() if len(images) == 1 and grid and all(grid)})
            rows.append(row)
            if frames and not any(f.getchannel("A").getextrema()[1] for f in frames):
                row["note"] = "整张透明，看不见；不需要图的话去掉引用就行"
            show = (row["same"] or states or [s["file"] for s in sizes] or row["other_end"] or row.get("same_use") or [f["file"] for f in row["similar"]] or [None])[0]
            if frames and show and pictures.tcp(show):
                pairs.append((f"{number}{'' if row['same'] else '?'}", frames[0], show))
        out = root / workspace.DIRECTORY / "linshi"
        out.mkdir(parents=True, exist_ok=True)
        result = {"ok": False, "pictures": rows, "warnings": warnings}
        if pairs:
            result["check_picture"] = prefab.sheet(pairs, pictures, out / f"核对-{page}.png")
        lines = ["# 要 GUI 出的图", "", "正式路径以 GUI 提交的为准，不要提交到 linshi 目录。“先看看”里有能用的就不用出。", "",
                 "| 界面 | 控件 | 尺寸 | 帧数 | 样图 | 先看看 |", "| --- | --- | --- | --- | --- | --- |"]
        head = len(lines)
        for row in rows:
            if row["same"] or row["same_first_frame"] or row["same_if_resized"] or "note" in row:
                continue
            image = out / f"{Path(row['temporary']).stem}-{page}.png"
            if looks[row["temporary"]]:
                looks[row["temporary"]][0].save(image)
            maybe_use = dict.fromkeys([*row.get("same_use", []), *(f for one in row.get("parts", []) for f in one["same"] + one["plate"])])
            for file, controls in row["used_by"].items():
                lines.append(f"| {file} | {'、'.join(controls)} | {'×'.join(map(str, row['size'] or ['?']))} | {row['frames']} | {image.name} | {'、'.join(maybe_use)} |")
        if len(lines) > head:
            path = out / f"缺图清单-{page}.md"
            workspace.atomic_write(path, "\n".join([*lines, ""]).encode("utf-8"))
            result["request"] = str(path)
        return result
    finally:
        pictures.close()


# ---------- replace ----------

def swap(data, mapping, table, sizes):
    """两层数据里的临时图换成正式图，九宫按表改，拉伸方式按 sizes（正式图的宽高）和控件大小改。

    返回 (改了几处, 要在编辑器或客户端里看一眼的控件)。临时图常是按显示大小切的，Flag 是 0；换成九宫底图后不改就不拉伸。
    """
    count, look = 0, []
    hit = {c["fuid"] for c in data["objects"] if any(isinstance(v, str) and v.removeprefix("wzife/") in mapping for v in c.values())}

    def visit(value):
        nonlocal count
        if isinstance(value, list):
            for item in value:
                visit(item)
        if not isinstance(value, dict):
            return
        for key, item in list(value.items()):
            if not isinstance(item, str) or item.removeprefix("wzife/") not in mapping:
                visit(item)
                continue
            new = mapping[item.removeprefix("wzife/")]
            value[key] = ("wzife/" if item.startswith("wzife/") else "") + new
            count += 1
            grid = table.get(re.sub(r"\.tcp$", "", new.lower()))
            if key == "Filename" and "GridOffset" in value:
                left, right, top, bottom = grid or (0, 0, 0, 0)
                value["GridOffset"] = {"left": left, "top": top, "right": right, "bottom": bottom}
            if key == "Filename" and (value.get("GridLocal") or "GridInfo" in value):  # 用总表里的九宫，不再单独写
                value["GridLocal"] = 0
                value.pop("GridInfo", None)
    visit(data["objects"])
    visit(data["mhxy_data"])
    for _, _, components, control in prefab.tree(data)[0]:
        changed = [c for c in components if c["fuid"] in hit]
        if not changed:
            continue
        name = str(control.get("Filename", "")).removeprefix("wzife/")
        if control.get("Type") != "Image" or name not in sizes:
            look.append(f"{control.get('Name')} 是 {control.get('Type')}，只换了图和九宫，大小、拉伸和各状态要看一眼")
            continue
        flag = prefab.stretch(sizes[name], (control.get("Width") or 0, control.get("Height") or 0), None)[0]
        for one in (control, *changed):
            one["Flag"] = flag
    return count, look


def replace(folder, root, mapping, apply):
    folder, page = Path(folder), page_of(folder)
    table = {**prefab.grids(root, page), **prefab.slices(folder / "grid.txt")}
    uses, files, changed, notes = usages(folder), {}, {}, []
    if unknown := [n for n in mapping if n not in uses]:
        raise ux.UxError(f"工程里没用到这些临时图：{'、'.join(unknown)}")
    if bad := [n for n in mapping.values() if prefab.is_linshi(n)]:
        raise ux.UxError(f"换成的图也在 linshi 目录：{'、'.join(bad)}")
    sizes = {n: prefab.picture(n, page, folder, root) for n in dict.fromkeys(mapping.values())}
    if lost := [n for n, size in sizes.items() if not size]:
        raise ux.UxError(f"找不到这些正式图：{'、'.join(lost)}")
    for new in dict.fromkeys(mapping.values()):
        if re.sub(r"\.tcp$", "", new.lower()) not in table:
            notes.append(f"{new} 不在九宫表里，不会拉伸；显示大小和原图不同的要看一眼")
    for path in sorted(folder.glob("*.mhprefab")):
        data, text = prefab.load(path)
        if not set(prefab.linshi(data)) & set(mapping):
            continue
        if not prefab.writable_format(data, text):
            raise ux.UxError(f"{path.name} 的格式和编辑器写的不同，先在编辑器里存一次")
        changed[path.name], look = swap(data, mapping, table, {n: s[:2] for n, s in sizes.items()})
        notes += [f"{path.name}：{t}" for t in look]
        if left := set(prefab.linshi(data)) & set(mapping):
            raise ux.UxError(f"{path.name} 里还有没换掉的：{'、'.join(left)}")
        files[path] = prefab.dump(data, text)
    popups = ux_editor.save(files) if apply else []
    return {"ok": True, "applied": apply, "changed": changed, "notes": notes, "popups": popups,
            "left": {n: u for n, u in uses.items() if n not in mapping}}


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="找出并替换界面里的 linshi 临时图")
    parser.add_argument("action", choices=("add", "list", "match", "replace"))
    parser.add_argument("--root", default=".")
    parser.add_argument("--global-config", default=str(Path.home() / workspace.DIRECTORY / "config.json"))
    parser.add_argument("--dir", required=True, nargs="+", help="界面工程目录；list 可以写几个")
    parser.add_argument("--name", help="add：界面英文名，做临时目录名")
    parser.add_argument("--pictures", nargs="+", default=[], help="add：抠下来的 png")
    parser.add_argument("--other", help="match：另一端的工程目录，参照同名控件用的图")
    parser.add_argument("--search", action="store_true", help="match：再查按图找资源的库，要几分钟")
    parser.add_argument("--map", nargs="+", default=[], metavar="临时图=正式图")
    parser.add_argument("--apply", action="store_true", help="replace：写文件")
    args = parser.parse_args(argv)
    try:
        for folder in args.dir:
            if not Path(folder).is_dir():
                raise ux.UxError(f"没有这个目录：{folder}")
        if args.action == "list":
            found = {Path(d).name: usages(d) for d in args.dir}
            files = {Path(d).name: leftovers(d) for d in args.dir}
            result = {"ok": not any(found.values()) and not any(files.values()), "found": found, "files": files}
        elif args.action == "add":
            if not args.pictures or len(args.dir) > 1:
                raise ux.UxError("--pictures 写要放进来的 png，一次只放一个工程")
            result = add(args.dir[0], args.name, args.pictures)
        else:
            root, _, _ = workspace.paths(args.root, args.global_config)
            workspace.require_initialized(root)
            if len(args.dir) > 1:
                raise ux.UxError("一次只处理一个工程")
            if args.action == "match":
                result = match(args.dir[0], root, args.other, args.search, workspace.load_config(args.root, args.global_config))
            else:
                mapping = dict(m.removeprefix("wzife/").split("=", 1) for m in args.map if "=" in m)
                if not mapping or len(mapping) != len(args.map):
                    raise ux.UxError("--map 要写成 临时图=正式图，每张临时图一条")
                result = replace(args.dir[0], root, {k: v.removeprefix("wzife/") for k, v in mapping.items()}, args.apply)
    except (ux.UxError, workspace.WorkspaceError, OSError, ValueError, ImportError, subprocess.SubprocessError) as error:
        result = {"ok": False, "error": str(error)}
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
