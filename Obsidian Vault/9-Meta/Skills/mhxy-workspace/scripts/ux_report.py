#!/usr/bin/env python3
"""界面和稿子叠在一起比：逐个控件打分、发现改坏的地方，出一份能滑动对比的验收报告（单个网页，不联网，直接发人）。

ux_verify.py 跑完会自动出。单独跑（重出报告，或接受现在的样子）：
  python ux_report.py --root <项目> --link <链接> --page PC|HT [--accept]

changed 是样子和上次确认过的截图不同的控件，只该有这次要改的；多出来的就是改动碰坏的。都对了加 --accept，以后按现在的比；不接受就一直列着。
score 是像稿子的程度（0～100）。
moved 是和稿子错开了几像素的控件。分数只用来定位，不当验收标准：示意头像、数值、状态和稿子不同，分就低。
结果在 figma/<稿子>/ 的 验收报告-<页>.html；确认过的截图在 图-<页>/基准/。退出码：0 出了报告；1 没出成。
"""
import argparse
import base64
from io import BytesIO
import json
from pathlib import Path
import re
import shutil
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ux_effect  # noqa: E402
import ux_linshi  # noqa: E402
import ux_preview  # noqa: E402
import ux_split as ux  # noqa: E402
import ux_style  # noqa: E402
import workspace  # noqa: E402

LOW, FAR, SURE = 70, 6, 0.35  # 低于它的列出来；最多找偏几像素；位置对上的把握
NEAR = ux_style.MOVE  # 错开这么多以内是稿子缩放、描边的正常误差，和样式检查一个标准
HOLDERS = ("Panel", "ShadowPanel", "ScrollPanel", "ScrollPanelMobile", "Dialog", "DialogTreeView", "RefPanel", "Animate", "ClickAnimate")  # 容器没有自己的样子，动画每次截的都不同
PAGE = Path(__file__).resolve().parents[1] / "assets" / "ux-report.html"


# ---------- 打分 ----------

def edges(image):
    """轮廓：和右边、下边的像素差得多的点。"""
    import numpy as np
    data = np.asarray(image.convert("RGB"), dtype=np.int16)
    result = np.zeros(data.shape[:2], dtype=bool)
    result[:, :-1] |= np.abs(np.diff(data, axis=1)).max(2) > 28
    result[:-1] |= np.abs(np.diff(data, axis=0)).max(2) > 28
    return result


def grow(mask):
    """往四周扩一个像素：差一个像素以内算对上。"""
    result = mask.copy()
    result[1:] |= mask[:-1]
    result[:-1] |= mask[1:]
    wide = result.copy()
    wide[:, 1:] |= result[:, :-1]
    wide[:, :-1] |= result[:, 1:]
    return wide


def agree(a, b):
    """两份轮廓对上的比例，0～1；都没有轮廓算一致。"""
    if not a.any() or not b.any():
        return float(a.any() == b.any())
    kept, extra = (a & grow(b)).sum() / a.sum(), (b & grow(a)).sum() / b.sum()
    return float(2 * kept * extra / (kept + extra)) if kept + extra else 0.0


def shifted(draft, real, near=NEAR):
    """现在的样子相对稿子偏了多少 (右, 下)；挪一下就能对上才算，否则 None。draft、real 是同一块的轮廓。"""
    height, width = draft.shape
    if min(height, width) < 12 or not draft.any() or not real.any():
        return None
    now = agree(draft, real)
    best, place = now, (0, 0)
    for dx in range(-FAR, FAR + 1):
        for dy in range(-min(FAR, height // 4), min(FAR, height // 4) + 1):
            a = draft[max(0, -dy):height - max(0, dy), max(0, -dx):width - max(0, dx)]
            b = real[max(0, dy):height - max(0, -dy), max(0, dx):width - max(0, -dx)]
            score = (a & b).sum() * 2 / max(1, a.sum() + b.sum())  # 找位置要精确重合，不放宽一像素
            if score > best or place == (0, 0) and score > (draft & real).sum() * 2 / max(1, draft.sum() + real.sum()) + 0.15:
                best, place = score, (dx, dy)
    return place if max(map(abs, place)) > near and best >= 0.6 else None


def rate(draft, real, controls):
    """两张同样大小的图，逐个控件打分：[{"path", "rect", "score", "moved"}]，低分在前。颜色和轮廓各占一半。"""
    import numpy as np
    a, b = (np.asarray(i.convert("RGB"), dtype=np.int16) for i in (draft, real))
    look = 1 - np.clip((np.abs(a - b).max(2) - 16) / 96, 0, 1)
    ea, eb = edges(draft), edges(real)
    rows, seen, paths = [], set(), [c["path"] for c in controls]
    for control in controls:
        x, y, w, h = map(round, control["rect"])
        box = left, top, right, bottom = max(0, x), max(0, y), min(draft.width, x + w), min(draft.height, y + h)
        if control["type"] in HOLDERS or right - left < 8 or bottom - top < 8 or box in seen or paths.count(control["path"]) > 1:
            continue
        seen.add(box)
        part = slice(top, bottom), slice(left, right)
        score = 50 * float(look[part].mean()) + 50 * agree(ea[part], eb[part])
        rows.append({"path": control["path"], "rect": [left, top, right - left, bottom - top], "score": round(score, 1),
                     "moved": shifted(ea[part], eb[part]) if score < 90 else None})
    return sorted(rows, key=lambda r: r["score"])


def locate(big, small):
    """small 在 big 里的位置 (x, y) 和把握（0～1）。效果图是整屏截图，窗口在哪没有数据，按轮廓找。"""
    import numpy as np
    a, b = edges(big).astype(np.float32), edges(small).astype(np.float32)
    if b.shape[0] > a.shape[0] or b.shape[1] > a.shape[1] or not b.any():
        return (0, 0), 0.0
    size = [2 ** int(np.ceil(np.log2(n))) for n in a.shape]
    hits = np.fft.irfft2(np.fft.rfft2(a, size) * np.conj(np.fft.rfft2(b, size)), size)[:a.shape[0] - b.shape[0] + 1, :a.shape[1] - b.shape[1] + 1]
    y, x = map(int, np.unravel_index(int(hits.argmax()), hits.shape))
    return (x, y), agree(a[y:y + b.shape[0], x:x + b.shape[1]] > 0, b > 0)


def settle(crop, real, reach=16):
    """稿子的窗口框常差几个像素，先整体对齐再比，免得每个控件都报错开。crop(dx, dy) 取偏移后的稿子。"""
    import numpy as np
    b = edges(real)
    best, place, start = 0, (0, 0), 0
    wide = edges(crop(-reach, -reach, 2 * reach))
    for dy in range(2 * reach + 1):
        for dx in range(2 * reach + 1):
            score = int(np.count_nonzero(wide[dy:dy + b.shape[0], dx:dx + b.shape[1]] & b))
            if (dx, dy) == (reach, reach):
                start = score
            if score > best:
                best, place = score, (dx - reach, dy - reach)
    return crop(*place, 0) if best > 1.3 * start else crop(0, 0, 0)


def brief(path):
    """给人看的控件路径：去掉开头的界面文件名。"""
    return re.sub(r"^(\[\d+\])?[^/]*/", lambda m: m[1] or "", path)


def touched(old, new, controls):
    """同一个界面前后两张截图，哪些控件的样子变了：[{"path", "rect", "moved"}]。变了的地方算到最小的那个控件头上，不连带它的底框。"""
    import numpy as np
    if old.size != new.size:
        return [{"path": "整个窗口", "rect": [0, 0, *new.size], "moved": None}]
    left = np.abs(np.asarray(old.convert("RGB"), dtype=np.int16) - np.asarray(new.convert("RGB"), dtype=np.int16)).max(2) > 8
    before, after, rows = edges(old), edges(new), []
    whole = {"path": "窗口里没有控件的地方", "type": "", "rect": [0, 0, *new.size]}
    boxes = [(c, [max(0, round(v)) for v in (c["rect"][0], c["rect"][1], c["rect"][0] + c["rect"][2], c["rect"][1] + c["rect"][3])]) for c in [*controls, whole]]
    for control, (x, y, right, bottom) in sorted(boxes, key=lambda b: ("Animate" not in b[0]["type"], (b[1][2] - b[1][0]) * (b[1][3] - b[1][1]))):
        if not left.any():
            break
        if left[y:bottom, x:right].sum() < 4:
            continue
        if "Animate" not in control["type"]:  # 动画每次截的都不同
            part = slice(y, bottom), slice(x, right)
            rows.append({"path": control["path"], "rect": [x, y, right - x, bottom - y], "moved": shifted(before[part], after[part], 0)})
        left[max(0, y - FAR):bottom + FAR, max(0, x - FAR):right + FAR] = False  # 挪走后留下的边也算它的
    return rows


def changes(folder, page, rated, accept=False):
    """每个界面和上次确认过的截图比（图-<页>/基准/），第一次出现的直接当基准。"""
    from PIL import Image
    shots, base, rows = folder / f"图-{page}" / "预览", folder / f"图-{page}" / "基准", []
    source = json.loads((folder / f"图-{page}" / "对照.json").read_text(encoding="utf-8"))
    base.mkdir(parents=True, exist_ok=True)
    for shot in sorted(shots.glob("*.png")):
        kept = base / shot.name
        if accept or not kept.is_file():
            shutil.copyfile(shot, kept)
            continue
        one = next((o for o in source if Path(o["shot"]).name == shot.name), {"controls": [], "title": shot.stem})
        title = ux_style.shot_name(one["title"])
        with Image.open(kept) as a, Image.open(shot) as b:
            found = touched(a, b, [{**c, "rect": [c["rect"][0] + ux_preview.LEFT, c["rect"][1] + ux_preview.TOP, *c["rect"][2:]]} for c in one["controls"]])
        scores = {r["path"]: r["score"] for r in rated.get(title, [])}
        rows += [{"ui": title, "control": r["path"], "moved": r["moved"], "score": scores.get(r["path"])} for r in found]
    return rows


# ---------- 报告 ----------

def duotone(draft, real):
    """只留轮廓：蓝是稿子才有的，红是现在才有的，灰是对上的。"""
    from PIL import Image
    import numpy as np
    a, b = edges(draft), edges(real)
    result = np.full((*a.shape, 3), 18, dtype=np.uint8)
    result[a & grow(b) | b & grow(a)] = (150, 150, 150)
    result[a & ~grow(b)] = (60, 150, 255)
    result[b & ~grow(a)] = (255, 80, 60)
    return Image.fromarray(result)


def embed(image):
    buffer = BytesIO()
    image.convert("RGB").save(buffer, "WEBP", quality=90)
    return "data:image/webp;base64," + base64.b64encode(buffer.getvalue()).decode()


def sources(folder, art=()):
    """界面用图的来源：{来源: [图]}。art 是这次 GUI 给的资源目录。"""
    own = ["/" + str(a).replace("\\", "/").rstrip("/").removesuffix("/xgt").rsplit("/", 1)[-1].lower() + "/" for a in art]
    result = {"这次 GUI 出的": [], "通用控件": [], "复用老界面的": [], "临时图": []}
    for name in sorted({f for one in ux_linshi.used_pictures(folder).values() for f in one.values()}):
        low = "/" + name.lower()
        kind = ("临时图" if ux_linshi.prefab.is_linshi(name) else "这次 GUI 出的" if any(o in low for o in own)
                else "通用控件" if low.startswith("/newuniversal") else "复用老界面的")
        result[kind].append(name)
    return result


def groups(folder, page, config):
    """每一组对照 (标题, 和什么比, 稿子图, 现在的图, 控件, 没处理的差异)，和没法比的原因。"""
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = None
    source, found, missing, boards = folder / f"图-{page}" / "对照.json", [], [], {}
    if not source.is_file():
        raise ux.UxError("还没有对照数据，先跑 ux_verify.py")
    effects, rows = ux_effect.references(folder, page), json.loads(source.read_text(encoding="utf-8"))
    there = {(one["title"].removesuffix(".mhprefab"), one["board_id"]) for one in rows}
    for pair in config.get("pairs") or []:
        name = pair.get("as") or pair.get("ui") or Path(pair["prefab"]).name
        if (name.removesuffix(".mhprefab"), pair["board"]) not in there:
            missing.append(f"{ux_style.shot_name(name)}：画板 {pair['board']} 里没找到对得上的窗口，自己看图比")
    names = [one["title"] for one in rows]
    for one in rows:
        title = ux_style.shot_name(one["title"])
        if names.count(one["title"]) > 1:  # 同一个面板在几个画板里各比一次
            title += f"·{re.split(r'[-—]', one['board'])[-1]}"
        shot, draft = folder / one["shot"], one["draft"]
        if not shot.is_file() or not Path(draft).is_file():
            missing.append(f"{title}：没有{'界面截图' if not shot.is_file() else '稿子的图，先跑 ux_accept.py images'}")
            continue
        x, y, w, h = one["place"]
        left, top = ux_preview.LEFT, ux_preview.TOP
        with Image.open(shot) as image:
            w, h = min(round(w), image.width - left), min(round(h), image.height - top)
            real = image.convert("RGB").crop((left, top, left + w, top + h))
        if draft not in boards:
            with Image.open(draft) as image:
                boards[draft] = image.convert("RGB")
        scale = boards[draft].width / (one["board_width"] or boards[draft].width)

        def crop(dx, dy, more, x=x, y=y, w=w, h=h, scale=scale, board=boards[draft]):
            box = x + dx, y + dy, x + dx + w + more, y + dy + h + more
            return board.crop([round(v * scale) for v in box]).resize((w + more, h + more))
        look = settle(crop, real)
        found.append((title, f"交互稿 {one['board']}", look, real, one["controls"], one["open"]))
        for picture in effects.get(one["board_id"], []):
            with Image.open(folder / picture) as image:
                big = image.convert("RGB")
            (a, b), sure = locate(big, real)
            if sure < SURE:
                missing.append(f"{title}：和效果图 {Path(picture).name} 对不上位置，多半是状态不同，自己看图比")
                continue
            found.append((f"{title}·效果图", f"效果图 {Path(picture).name}", big.crop((a, b, a + w, b + h)), real, one["controls"], []))
    return found, missing


def run(folder, page, accept=False, uncompared=None):
    """出报告。uncompared：没和稿子比过的界面，自查时传进来，单独重出时用上次的。"""
    folder = Path(folder)
    record = folder / f"图-{page}" / "没比过.json"
    config = json.loads((folder / f"样式-{page}.json").read_text(encoding="utf-8-sig"))
    found, missing = groups(folder, page, config)
    rated = {title: rate(draft, real, controls) for title, _, draft, real, controls, _ in found}
    changed = changes(folder, page, rated, accept)
    bad = {(c["ui"], c["control"]) for c in changed}
    if uncompared is None:
        uncompared = json.loads(record.read_text(encoding="utf-8")) if record.is_file() else []
    used = sources(config["dir"], ux_effect.settings(folder, page).get("art") or []) if config.get("dir") else {}
    items = [{"title": title, "against": against, "size": draft.size, "draft": embed(draft), "real": embed(real), "both": embed(duotone(draft, real)), "open": left,
              "controls": [{**r, "path": brief(r["path"]), "changed": (title, r["path"]) in bad} for r in rated[title] if r["score"] < LOW or r["moved"] or (title, r["path"]) in bad]}
             for title, against, draft, real, _, left in found]
    data = {"page": page, "project": Path(config.get("dir") or folder).name, "items": items, "missing": missing, "uncompared": uncompared, "looked": config.get("looked") or {},
            "changed": [{**c, "control": brief(c["control"])} for c in changed], "sources": {k: {"count": len(v), "names": v if k == "临时图" else []} for k, v in used.items()}}
    target = folder / f"验收报告-{page}.html"
    text = PAGE.read_text(encoding="utf-8").replace("__DATA__", json.dumps(data, ensure_ascii=False).replace("<", "\\u003c"))
    workspace.atomic_write(target, text.encode("utf-8"))
    workspace.atomic_write(record, json.dumps(list(uncompared), ensure_ascii=False).encode("utf-8"))
    return {"report": str(target), "compared": len(items), "changed": changed, "not_compared": missing,
            "moved": [f"{title} {brief(r['path'])}：右 {r['moved'][0]}、下 {r['moved'][1]}" for title, rows in rated.items() for r in rows if r["moved"]]}


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="界面和稿子的对比打分、验收报告")
    parser.add_argument("--root", default=".")
    parser.add_argument("--global-config", default=str(Path.home() / workspace.DIRECTORY / "config.json"))
    parser.add_argument("--link", required=True)
    parser.add_argument("--page", default="PC")
    parser.add_argument("--accept", action="store_true", help="变了的都看过、是有意改的：以后按现在的比")
    args = parser.parse_args(argv)
    try:
        root, personal, _ = workspace.paths(args.root, args.global_config)
        workspace.require_initialized(root)
        result = {"ok": True, **run(personal / "figma" / ux.parse_link(args.link)[0], args.page.strip().upper(), args.accept)}
    except (ux.UxError, workspace.WorkspaceError, ImportError, OSError, ValueError, KeyError) as error:
        result = {"ok": False, "error": str(error)}
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
