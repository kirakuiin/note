#!/usr/bin/env python3
"""UX 验收文档：导出画板图、核对验收条目和稿子原文、生成文档，并汇总验收结论。

流程和条目字段见 references/ux-accept.md。先用 ux_split.py 拆稿（本脚本用它的缓存）。
  images  导出某一页全部画板的图，只请求 Figma 一次并缓存。
  build   核对 `验收-<页>.json` 并生成 `验收-<页>.md`；--lock 锁定预期，之后改了预期会报错。

装了 Pillow 时按小节裁图，没装就引用整张画板图。退出码：0 成功；1 失败。
"""
import argparse
from collections import Counter
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import shutil
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ux_effect  # noqa: E402
import ux_figma  # noqa: E402
import ux_split as ux  # noqa: E402
import workspace  # noqa: E402

MAIN = "主图"  # 画板左栏的界面图；其他小节名取稿子右栏的标题
SCALE = 2
MIN_UI_TEXT = 6  # 界面示意里短于这个字数的多是按钮和占位，不强制逐个验收
BEFORE = ("board", "title", "pre", "steps", "expect", "quote", "from_image")  # 早先的锁只锁这些
LOCKED = BEFORE + ("how", "server", "phases", "sections", "inferred")
BASIS = re.compile(r"[A-Za-z]\w*_\w+|\w+\.(?:py|c|h|pto)\b")  # “服务端负责”的依据：协议名或代码位置
PASSED = ("通过", "通过（模拟数据）", "已修复")
PHASES = ("数据未到", "重复刷新", "切走再切回")  # 用到服务端数据的画板都要验的过程状态
RESULTS = PASSED + ("不通过", "服务端负责", "没验到", "待确认", "未验")
RULES = """1. **重点是界面操作逻辑**：点击后去哪、状态怎么变、按钮和弹窗对不对、文字对不对。资源、位置、颜色和字号由 `ux_style.py` 单独比，这里不重复验。
2. **预期已锁定**：不能为了通过去改预期或原文，觉得预期有错就记“待确认”。
3. **先绑定再执行**：对着代码补上控件名、造状态的方法和用例。找不到对应实现的记“不通过”，写明疑似漏做。
4. **优先比数据**：文字、颜色、位置、显隐都从控件上读出来判断。看图慢、费 token 又不准，只有数据判断不了的才截图；标“录像”的看连续画面。引号里的文字逐字比对；图里的数值、玩家名等占位不比。
5. **服务端内容当场判断**：“可能涉及服务端”只是提示，以代码为准，逐个“应看到”判断。客户端有代码处理的用模拟数据照验；完全由服务端决定的记“服务端负责”，写明依据（协议或代码位置）。判断不了的记“没验到”，不要归给服务端。
6. **确定的 bug 直接修**，代码和 prefab 都可以改。原文明确、能稳定复现、原因已找到才算确定。修完重验该条和受影响的条目，记“已修复”；同一条最多修 3 轮。
7. **决定不了的先记下，继续往下验，中途不打断用户**：原文有歧义、疑似稿子已变更、要改公共界面或公共控件、修了 3 轮仍不通过。有争议的那一点记“待确认”，其余照验。
8. **全部验完才汇报一次**：改了什么、哪些要用户决定、哪些没验到和原因。修复只留在本地，提交由用户确认。"""


def as_list(value):
    return [value] if isinstance(value, str) else list(value or [])


def question(value):
    """疑问可以只写问题，也可以写成 {"q", "answer", "by", "date"}；统一成后一种。"""
    return {"q": value} if isinstance(value, str) else value


def select_page(data, name):
    """返回 (该页的画板, 画板节点)。"""
    pages, _ = ux.parse_file(data)
    found = next((k for k in pages if k.strip().upper() == name.strip().upper()), None)
    if found is None:
        raise ux.UxError(f"稿子里没有“{name}”页，有：{'、'.join(pages)}")
    boards = {b["id"]: b for b in pages[found]}
    nodes = {c["id"]: c for p in data["document"]["children"] for l in p.get("children", [])
             for c in l.get("children", []) if c["id"] in boards}
    return boards, nodes


EXPORTED = "pictures.json"  # 每张画板图对应的画板指纹


def picture_path(folder, board_id):
    return folder / f"{board_id.replace(':', '-')}@2x.png"


def digest(data, board_id):
    """画板内容的指纹：位置按画板左上角算，别的画板变长把它往下挤不算改过。"""
    board = next((c for p in data["document"]["children"] for l in p.get("children", []) for c in l.get("children", []) if c["id"] == board_id), None)
    if board is None:
        return None
    origin = board.get("absoluteBoundingBox") or {}

    def same(value, key=""):
        if isinstance(value, dict):
            moved = origin if key in ("absoluteBoundingBox", "absoluteRenderBounds") else {}
            return {k: same(v - (moved.get(k) or 0) if k in ("x", "y") and moved and v is not None else v, k) for k, v in value.items()}
        if isinstance(value, list):
            return [same(v) for v in value]
        return round(value, 1) + 0.0 if isinstance(value, float) or type(value) is int else value
    return hashlib.sha1(json.dumps(same(board), sort_keys=True).encode()).hexdigest()


def exported(folder):
    """{画板: 导出那张图时的指纹}。"""
    try:
        return json.loads((folder / EXPORTED).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def has_picture(folder, board_id, data):
    """有图，而且导出以后这个画板没改过。没记指纹的旧图看是不是稿子最后一次修改之后导出的。"""
    path = picture_path(folder, board_id)
    if not path.is_file():
        return False
    if mark := exported(folder).get(board_id):
        return mark == digest(data, board_id)
    try:
        modified = datetime.fromisoformat(data["lastModified"].replace("Z", "+00:00")).timestamp()
    except (KeyError, ValueError):
        modified = (folder / "file.json").stat().st_mtime
    return path.stat().st_mtime >= modified


def export_images(key, ids, folder, data):
    """导出缺少的画板图，导一张存一张；失败即停，已经导出的留着。"""
    try:
        with ux_figma.Figma(key, folder.parent.parent) as figma:
            for board_id, picture in figma.boards(ids, SCALE):
                workspace.atomic_write(picture_path(folder, board_id), picture)
                marks = {**exported(folder), board_id: digest(data, board_id)}
                workspace.atomic_write(folder / EXPORTED, json.dumps(marks).encode("utf-8"))
    except ux_figma.FigmaError as error:
        raise ux.UxError(f"导图失败：{error}") from None


# ---------- 核对 ----------

def check(doc, boards):
    """返回问题列表。引用必须是稿子原文；说明和较长的界面文字都要有条目或写明为什么不验。"""
    errors, items = [], doc.get("items") or []
    questions, skip = doc.get("questions") or {}, doc.get("skip") or {}
    scope = doc.get("scope") or list(boards)
    errors += [f"scope 里的画板不存在：{b}" for b in scope if b not in boards]
    errors += [f"条目编号重复：{i}" for i, n in Counter(item.get("id") for item in items).items() if n > 1]
    for item in items:
        label, board = item.get("id"), boards.get(item.get("board"))
        if board is None or item["board"] not in scope:
            errors.append(f"{label} 的画板不存在或不在 scope 里")
            continue
        missing = [f for f in ("id", "title", "pre", "steps", "expect", "how", "sections") if not item.get(f)]
        if missing:
            errors.append(f"{label} 缺少字段：{'、'.join(missing)}")
        originals = set(ux.lines(board)) | set(board["ui_texts"]) | {s["title"] for s in board["screens"]}
        titles = {MAIN} | {s["title"] for s in board["sections"]}
        errors += [f"{label} 引用的不是稿子原文：{q[:40]}" for q in as_list(item.get("quote")) if q not in originals]
        errors += [f"{label} 没有这个小节：{s}" for s in as_list(item.get("sections")) if s not in titles]
        errors += [f"{label} 没有这个问题：{q}" for q in as_list(item.get("ask")) if q not in questions]
        errors += [f"{label} 的 phases 只能是：{'、'.join(PHASES)}" for p in as_list(item.get("phases")) if p not in PHASES]
        if not (as_list(item.get("quote")) or as_list(item.get("from_image")) or item.get("inferred")):
            errors.append(f"{label} 没有原文依据；是按常理补充的就写 inferred: true")
        result = item.get("result", "未验")
        if result not in RESULTS:
            errors.append(f"{label} 的结论“{result}”不对，只能是：{'、'.join(RESULTS)}")
        elif result not in ("通过", "通过（模拟数据）", "未验") and not item.get("note"):
            errors.append(f"{label} 的结论是“{result}”，要在 note 写原因或改了什么")
    quoted = {q for item in items for q in as_list(item.get("quote"))}
    for board_id in (b for b in scope if b in boards):
        board = boards[board_id]
        own = {q for item in items if item.get("board") == board_id for q in as_list(item.get("quote"))}
        errors += [f"{ux.names(board)}：说明没有对应条目：{ux.flat(t)[:60]}"
                   for t in ux.lines(board) if t not in own and t not in skip]
        errors += [f"{ux.names(board)}：界面文字没有对应条目：{ux.flat(t)[:60]}" for t in dict.fromkeys(board["ui_texts"])
                   if len(t) >= MIN_UI_TEXT and t not in quoted and t not in skip]
        rows = [i for i in items if i.get("board") == board_id]
        if any(i.get("server") for i in rows):
            skipped = (doc.get("skip_phases") or {}).get(board_id) or {}
            missing = [p for p in PHASES if not skipped.get(p) and not any(p in as_list(i.get("phases")) for i in rows)]
            if missing:
                errors.append(f"{ux.names(board)}：用到服务端数据，缺少过程状态的条目：{'、'.join(missing)}（条目写 phases，不适用的在 skip_phases 写原因）")
    for q, value in questions.items():
        value, asked = question(value), [i for i in items if q in as_list(i.get("ask"))]
        if not asked:
            errors.append(f"问题 {q} 没有条目引用")
        if value.get("answer"):
            errors += [f"问题 {q} 有结论，还要写 {f}" for f in ("by", "date") if not value.get(f)]
        else:
            errors += [f"{i['id']} 已判通过，但问题 {q} 还没写结论（answer）" for i in asked if i.get("result") in PASSED]
    errors += [f"adjustments 第 {k} 条要写 text、by、date" for k, a in enumerate(doc.get("adjustments") or [], 1)
               if not all(a.get(f) for f in ("text", "by", "date"))]
    return errors


def fingerprints(items, fields=LOCKED):
    return {i["id"]: hashlib.sha256(json.dumps([i.get(f) for f in fields], ensure_ascii=False).encode()).hexdigest()
            for i in items}


def standing(item):
    """条目实际算什么结论：“服务端负责”没写协议或代码位置的，算没验到。"""
    result = item.get("result", "未验")
    return "没验到" if result == "服务端负责" and not BASIS.search(ux.flat(item.get("note") or "")) else result


def check_lock(items, path, lock):
    old = json.loads(path.read_bytes()) if path.is_file() else {}
    wide = "fields" in old  # 早先的锁没有记锁了哪些字段
    old, current = old["items"] if wide else old, fingerprints(items, tuple(old["fields"]) if wide else BEFORE)

    def write():
        workspace.atomic_write(path, json.dumps({"fields": LOCKED, "items": fingerprints(items)}, indent=1).encode())
    if lock:
        if stale := sorted(i["id"] for i in items if old and i.get("result") in PASSED and old.get(i["id"]) != current[i["id"]]):
            raise ux.UxError(f"这些条目的预期改了或是新加的，结论却还是通过；先把 result 改成“未验”再 --lock，重验后再写：{'、'.join(stale)}")
        write()
        return
    if not path.is_file():
        if any(i.get("result", "未验") != "未验" for i in items):
            raise ux.UxError("预期还没锁定就有结论了；先用 --lock 锁定再验收")
        return
    changed = sorted(i for i in {**old, **current} if current.get(i) != old.get(i))
    if changed:
        raise ux.UxError(f"锁定后预期被改、被删或新加：{'、'.join(changed)}。改回去；确实要改的先征得用户同意，再加 --lock")
    if not wide:
        write()


# ---------- 生成 ----------

def crop(boards, nodes, cache, folder, relative, data):
    """返回 {(画板, 小节): 图片相对路径}。"""
    try:
        from PIL import Image
    except ImportError:
        Image = None
    folder.mkdir(parents=True, exist_ok=True)
    result = {}
    for number, (board_id, board) in enumerate(boards.items(), 1):
        source = picture_path(cache, board_id)
        if not has_picture(cache, board_id, data):
            raise ux.UxError("缺少画板图或图比稿子旧，先运行 ux_accept.py images")
        titles = [MAIN] + [s["title"] for s in board["sections"]]
        if Image is None:
            shutil.copyfile(source, folder / f"{number:02d}.png")
            result.update({(board_id, t): f"{relative}/{number:02d}.png" for t in titles})
            continue
        Image.MAX_IMAGE_PIXELS = None  # 自己导出的长图，不是来路不明的文件
        node = nodes[board_id]
        left, top = ux.position(node)
        with Image.open(source) as opened:
            image = opened.convert("RGB")
        scale = image.width / (node["absoluteBoundingBox"].get("width") or image.width)
        right = min(ux.LEFT_WIDTH, image.width / scale)
        heads = sorted((ux.position(n)[1] - top, n["characters"].strip()) for n in ux.visible(node)
                       if n["type"] == "TEXT" and (n.get("style") or {}).get("fontSize", 0) >= ux.TITLE_SIZE
                       and ux.position(n)[0] - left > ux.LEFT_WIDTH)
        boxes = [(MAIN, 0, 0, right, image.height / scale)]
        for k, (y, title) in enumerate(heads):
            end = heads[k + 1][0] - 12 if k + 1 < len(heads) else image.height / scale
            boxes.append((title, right, max(0, y - 12), image.width / scale, end))
        for k, (title, *box) in enumerate(boxes):
            if (board_id, title) in result or box[2] <= box[0] or box[3] <= box[1]:
                continue
            part = image.crop([round(v * scale) for v in box])
            part = part.resize((max(1, part.width * 2 // 3), max(1, part.height * 2 // 3)))
            name = f"{number:02d}-{k}.png"
            part.save(folder / name)
            result[board_id, title] = f"{relative}/{name}"
        for title in titles:  # 没有单独位置的小节用主图
            result.setdefault((board_id, title), result[board_id, MAIN])
    return result


def summary(items):
    count = Counter(i.get("result", "未验") for i in items)
    out = ["## 验收结果", "", "，".join(f"{r} {count[r]}" for r in RESULTS if count[r]) + f"，共 {len(items)} 条。"]
    for title, results in (("已修复", ("已修复",)), ("需要你决定", ("待确认", "不通过")), ("没验到", ("没验到",)), ("服务端负责", ("服务端负责",))):
        notes = {}  # 原因相同的合并成一行
        for i in items:
            if i.get("result") in results:
                notes.setdefault(ux.flat(i["note"]), []).append(f"{i['id']} {i['title']}")
        if notes:
            out += ["", f"### {title}", ""] + [f"- **{'、'.join(names)}**：{note}" for note, names in notes.items()]
    return out


def decided(doc):
    """已定的结论：答复过的疑问，和用户同意的、与稿子不同的调整。"""
    rows = [(f"{q} {ux.flat(v['answer'])}", v) for q, v in ((q, question(v)) for q, v in (doc.get("questions") or {}).items()) if v.get("answer")]
    rows += [(ux.flat(a["text"]), a) for a in doc.get("adjustments") or []]
    return ["## 已定的结论（按它判断，别改回稿子的样子）", ""] + [f"- {text}（{v['by']}，{v['date']}）" for text, v in rows] + [""] if rows else []


def expanded(item):
    """还要有人看或动手的条目才全文展开；有结论的只留一行，全文在 JSON 里。"""
    return item.get("result", "未验") not in PASSED + ("服务端负责",)


def render(doc, data, key, page, boards, pictures, effects=None, note=""):
    effects = effects or {}
    items = doc["items"]
    questions = {q: question(v)["q"] for q, v in (doc.get("questions") or {}).items() if not question(v).get("answer")}
    out = [f"# {data.get('name', key)}：{page} 验收文档", "",
           f"由 `ux_accept.py` 从 `验收-{page}.json` 生成，不要直接改本文件；绑定和结论写进 JSON 后重新生成。",
           f"稿子版本 {data.get('version', '?')}，修改时间 {data.get('lastModified', '?')}，共 {len(items)} 条。", ""]
    out += [f"> {note}", ""] if note else []
    if any(i.get("result", "未验") != "未验" for i in items):
        out += summary(items) + [""]
    out += decided(doc)
    if any(map(expanded, items)):
        out += ["## 验收规则（执行的 AI 先读）", "", RULES, ""]
    if questions:
        out += ["## 稿子没说清的", "", "| 编号 | 问题 | 影响 |", "| --- | --- | --- |"]
        out += [f"| {q} | {ux.flat(t)} | {'、'.join(i['id'] for i in items if q in as_list(i.get('ask')))} |"
                for q, t in questions.items()] + [""]
    done = [i for i in items if i.get("result") in PASSED[:2]]
    if done:
        out += ["## 已通过", "", "操作、预期和绑定见 JSON。", ""] + [
            f"- {i['id']} {i['title']}" + (f"：{ux.flat(i['note'])}" if i.get("note") else "") for i in done]
    again = [b for b in boards if effects.get(b) and not any(i["board"] == b and expanded(i) for i in items)]
    if again:
        out += ["", "## 对照效果图", "", "这些界面的条目都通过了，但样子要以后来的效果图为准：拿界面截图逐张对，不一致的改界面。"]
        out += [t for b in again for t in ["", f"### {ux.names(boards[b])}"] + [x for p in effects[b] for x in ("", f"![效果图](<{p}>)")]]
    for board_id, board in boards.items():
        rows = [i for i in items if i["board"] == board_id and expanded(i)]
        if not rows:
            continue
        link = f"https://www.figma.com/design/{key}/?node-id={board_id.replace(':', '-')}"
        out += ["", f"## {ux.names(board)}", "", f"[稿子]({link})"]
        shown = dict.fromkeys(pictures[board_id, t] for t in [MAIN] + [s["title"] for s in board["sections"]])
        if effects.get(board_id):
            out += ["", "**效果图**：界面样子以它为准，操作、文字和规则看后面的稿子。"] + [t for p in effects[board_id] for t in ("", f"![效果图](<{p}>)")]
        for path in shown:
            title = next(t for (b, t), p in pictures.items() if b == board_id and p == path)
            out += ["", f"![{title}]({path})"]
        for i in rows:
            tags = [i["how"]] + (["可能涉及服务端"] if i.get("server") else []) + as_list(i.get("ask"))
            source = [f"“{ux.flat(q)}”" for q in as_list(i.get("quote"))] + [f"（贴图）{ux.flat(q)}" for q in as_list(i.get("from_image"))]
            out += ["", f"### {i['id']} {i['title']}", "", f"- **方式**：{'，'.join(tags)}", f"- **前置**：{i['pre']}",
                    f"- **操作**：{' → '.join(as_list(i['steps']))}", "- **应看到**："] + [f"  - {e}" for e in as_list(i["expect"])]
            out += [f"- **UX 原文**：{'；'.join(source) or '无，按常理补充'}",
                    f"- **对照图**：{'、'.join(dict.fromkeys([*effects.get(board_id, []), *(pictures[board_id, s] for s in as_list(i['sections']))]))}",
                    f"- **绑定**：{ux.flat(i.get('bind') or '待补')}",
                    f"- **结论**：{i.get('result', '未验')}" + (f"。{ux.flat(i['note'])}" if i.get("note") else "")]
    return "\n".join(out) + "\n"


def run(args):
    key, _ = ux.parse_link(args.link)
    root, personal, global_config = workspace.paths(args.root, args.global_config)
    workspace.require_initialized(root)
    cache = global_config.parent / "figma-cache" / key
    if not (cache / "file.json").is_file():
        raise ux.UxError("还没拆稿，先运行 ux_split.py")
    data, _ = ux.load_file(key, cache.parent)
    boards, nodes = select_page(data, args.page)
    page = args.page.strip().upper()
    folder = personal / "figma" / key
    if args.action == "images":
        missing = [b for b in boards if not has_picture(cache, b, data)]
        if missing:
            export_images(key, missing, cache, data)
        return {"requested_figma": bool(missing), "images": {ux.names(b): str(picture_path(cache, i)) for i, b in boards.items()}}
    source = folder / f"验收-{page}.json"
    if not source.is_file():
        raise ux.UxError(f"没有 {source}，先按 ux-accept.md 写条目")
    try:
        doc = json.loads(source.read_text(encoding="utf-8-sig"))
    except ValueError as error:
        raise ux.UxError(f"{source.name} 不是合法 JSON：{error}") from None
    errors = check(doc, boards)
    if errors:
        return {"ok": False, "error": f"{len(errors)} 处没通过核对", "problems": errors}
    check_lock(doc["items"], folder / f"验收-{page}.lock.json", args.lock)
    import ux_retest  # 它间接用到本模块，放在开头会循环引用
    retest = ux_retest.check(folder, page, root)
    for item in doc["items"]:  # 只改文档里的显示，JSON 里的结论不动
        if item["id"] in retest["retest"]:
            why = "；".join(w for w, numbers in retest["why"].items() if item["id"] in numbers)
            item.update(result="未验", note=f"原来是“{item['result']}”，之后界面改了，要重验：{why}")
    baseless = [i["id"] for i in doc["items"] if standing(i) != i.get("result", "未验")]
    for item in doc["items"]:
        if item["id"] in baseless:
            item.update(result="没验到", note=f"写的是“服务端负责”，没写协议或代码位置：{ux.flat(item['note'])}")
    scope = doc.get("scope") or list(boards)
    shown = {i["board"] for i in doc["items"] if expanded(i)}  # 没有展开条目的画板不用裁图
    pictures = crop({b: boards[b] for b in boards if b in shown}, nodes, cache, folder / f"图-{page}", f"图-{page}", data)
    report = folder / f"验收-{page}.md"
    workspace.atomic_write(report, render(doc, data, key, page, boards, pictures,
                                             ux_effect.references(folder, page), ux_effect.state(folder, page)).encode("utf-8"))
    notes = retest["notes"] + ([f"这些“服务端负责”没写协议或代码位置，算没验到：{'、'.join(baseless)}"] if baseless else [])
    return {"report": str(report), "retest": retest["retest"], "notes": notes, "items": len(doc["items"]), "locked": (folder / f"验收-{page}.lock.json").is_file(),
            "results": dict(Counter(i.get("result", "未验") for i in doc["items"])),
            "effect": ux_effect.state(folder, page) or "已用 GUI 效果图", "not_in_scope": [ux.names(boards[b]) for b in boards if b not in scope]}


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="生成和汇总 UX 验收文档")
    sub = parser.add_subparsers(dest="action", required=True)
    for name, text in (("images", "导出画板图"), ("build", "核对条目并生成文档")):
        command = sub.add_parser(name, help=text)
        command.add_argument("--root", default=".")
        command.add_argument("--global-config", default=str(Path.home() / workspace.DIRECTORY / "config.json"))
        command.add_argument("--link", required=True)
        command.add_argument("--page", default="PC", help="稿子的页面名，如 PC、HT")
        if name == "build":
            command.add_argument("--lock", action="store_true", help="锁定预期；已锁定后要改预期，先征得用户同意")
    args = parser.parse_args(argv)
    try:
        result = {"ok": True, **run(args)}
    except (ux.UxError, workspace.WorkspaceError, OSError) as error:
        result = {"ok": False, "error": str(error)}
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
