#!/usr/bin/env python3
"""把整份 UX 交互稿（Figma）拆成界面清单、复用来源和 PC／HT 对照。

流程说明见 references/ux-doc.md。一个链接处理整份文件，只请求 Figma 一次并缓存到本机，
拆分全部在本地完成。只认公司的交互文档模板：`文档布局` 下的 `Comp_*` 画板，标题旁有
`工程标注`／`视觉标注`。认不出的内容写进 warnings，不静默丢弃。

token 只在内存中使用：先取环境变量 FIGMA_TOKEN，没有就用技能库里 figma-link-reader 的共享 token。
退出码：0 成功；1 失败。
"""
import argparse
from difflib import SequenceMatcher
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, urlopen

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import workspace  # noqa: E402

LAYOUT = "文档布局"  # 正式稿的画板容器；初稿不在里面
SKIP_ROLES = {"GUI", "VX"}  # 不给程序看的职能标签
KNOWN_ROLES = SKIP_ROLES | {"程序", "策划", "UX", "QA", "UIP"}
TITLE_SIZE, NOTE_SIZE = 50, 24  # 模板字号：标题 52，说明 25～28，界面示意里的字更小
LEFT_WIDTH = 1050  # 画板左栏（界面图和标题）的宽度，右栏是说明
MIN_PICTURE = 60  # 小于这个尺寸的贴图是图标，不会带规则文字
SAME_ROW = 80  # 标注和标题算同一行的最大高度差
MAX_BYTES = 300 << 20
MOCKUP = re.compile(r"^(DesignInstance|设计底图|Component )")
SAME_AS_PC = re.compile(r"与\s*pc[^，。]{0,6}(一致|相同)", re.I)
SOURCE = re.compile(r"复用|微调|参考|沿用|对比现有")
REUSED = re.compile(r"(?<![不非])复用")
WINDOW = re.compile(r"界面|弹窗|窗口|面板|工程")  # “复用现有炼妖流程”只说逻辑，不是拷贝界面
COPY, ADAPT, SAME, BUILD = "拷贝现有界面", "照现有界面改", "看 PC 的判定", "自己拼"


class UxError(Exception):
    """可直接显示的错误；不包含 token 或服务器原始响应。"""


# ---------- 取稿 ----------

def parse_link(link):
    """返回 (file_key, node_id 或 None)。"""
    url = urlparse(link)
    host = (url.hostname or "").lower()
    match = re.match(r"/(?:design|file)/([A-Za-z0-9]+)(?:/branch/([A-Za-z0-9]+))?", url.path)
    if not match or not (host == "figma.com" or host.endswith(".figma.com")):
        raise UxError("不是 Figma 设计稿链接，应形如 https://www.figma.com/design/<文件>/...")
    node = parse_qs(url.query).get("node-id", [None])[0]
    return match[2] or match[1], node.replace("-", ":") if node else None


def load_token(config):
    token = os.environ.get("FIGMA_TOKEN")
    if token:
        return token
    for library in workspace.skill_libraries(config):
        script = library / "figma-link-reader" / "scripts" / "figma_reader.py"
        if not script.is_file():
            continue
        try:
            spec = importlib.util.spec_from_file_location("figma_reader", script)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            token = module.get_token()
        except Exception as error:  # 只报类型：原始信息可能带配置内容
            raise UxError(f"figma-link-reader 取 token 失败（{type(error).__name__}）") from None
        if token:
            return token
    raise UxError("没有 Figma token：设置环境变量 FIGMA_TOKEN，或在 skill_libraries 里配置含 figma-link-reader 的技能库")


READ = {}  # {界面文件: 读进来时的内容}；写回之前比对，中间被别人改过就不写


def fetch(key, token):
    """请求一次整份文件，失败即停：Figma 对请求次数有限额，不自动重试。"""
    request = Request(f"https://api.figma.com/v1/files/{key}")
    request.add_unredirected_header("X-Figma-Token", token)
    try:
        with urlopen(request, timeout=100) as response:
            data = response.read(MAX_BYTES + 1)
    except HTTPError as error:
        hint = {403: "没有权限或 token 失效", 404: "文件不存在或没有权限", 429: "请求次数超限，稍后再试"}
        raise UxError(f"Figma 返回 HTTP {error.code}：{hint.get(error.code, '取稿失败')}") from None
    except (URLError, OSError):
        raise UxError("Figma 网络请求失败") from None
    if len(data) > MAX_BYTES:
        raise UxError("稿子超过 300MB，没有保存")
    return data


def load_file(key, cache, config, refresh=False):
    """返回 (稿子数据, 本次是否请求了 Figma)。"""
    path = cache / key / "file.json"
    fetched = refresh or not path.is_file()
    data = fetch(key, load_token(config)) if fetched else path.read_bytes()
    try:
        value = json.loads(data)
        value["document"]["children"]
    except (ValueError, KeyError, TypeError):
        raise UxError("稿子数据不完整" + ("" if fetched else "，用 --refresh 重新取")) from None
    if fetched:
        path.parent.mkdir(parents=True, exist_ok=True)
        workspace.atomic_write(path, data)
    return value, fetched


# ---------- 拆界面 ----------

def visible(node):
    if node.get("visible", True):
        yield node
        for child in node.get("children", []):
            yield from visible(child)


def texts_of(node):
    return [n["characters"].strip() for n in visible(node) if n["type"] == "TEXT"]


def position(node):
    box = node.get("absoluteBoundingBox") or {}
    return box.get("x") or 0, box.get("y") or 0


def collect(node, parent, found, in_mockup=False):
    """收集一个画板里可见的标注和文字；GUI、VX 的内容记进 skipped。"""
    if not node.get("visible", True):
        return
    children = node.get("children", [])
    roles = [r for c in children if c["name"] == "职能分类" for r in texts_of(c)]
    found["roles"].update(roles)
    if roles and all(r.upper() in SKIP_ROLES for r in roles):
        found["skipped"] += [t for t in texts_of(node) if t and t not in roles]
        return
    if node["name"] == "职能分类":
        return
    if node["type"] == "INSTANCE" and node["name"] in ("工程标注", "视觉标注"):
        values = [p["value"] for p in node.get("componentProperties", {}).values() if p.get("type") == "VARIANT"]
        value = values[0] if values else "".join(texts_of(node)[:1])
        kind = node["name"][:2]
        found["tags"].append({"kind": kind, "value": value.removeprefix(kind) or "?",
                              "row": parent["id"], "y": position(node)[1]})
        return
    in_mockup = in_mockup or bool(MOCKUP.match(node["name"]))
    if not in_mockup and any(f.get("type") == "IMAGE" and f.get("visible", True) for f in node.get("fills") or []):
        box = node.get("absoluteBoundingBox") or {}
        if (box.get("width") or 0) >= MIN_PICTURE and (box.get("height") or 0) >= MIN_PICTURE:
            found["pictures"].append(node["id"])
    if node["type"] == "TEXT" and node["characters"].strip():
        text = node["characters"].strip()
        if re.match(r"@\s*(GUI|VX)\b", text, re.I):
            found["skipped"].append(text)
            return
        x, y = position(node)
        size = (node.get("style") or {}).get("fontSize", 0)
        found["texts"].append({"id": node["id"], "text": text, "size": size, "x": x, "y": y, "mockup": in_mockup})
    for child in children:
        collect(child, node, found, in_mockup)


def parse_board(board, layout, warnings):
    """一个 `Comp_*` 画板可以有多个界面；说明文字常常共用，所以放在画板上，不硬分给某个界面。"""
    found = {"tags": [], "texts": [], "skipped": [], "roles": set(), "pictures": []}
    collect(board, layout, found)
    where = f"画板 {board['id']}"
    for role in sorted(r for r in found["roles"] if r.upper() not in KNOWN_ROLES):
        warnings.append(f"{where} 有没见过的职能标签“{role}”，内容已保留，先问用户要不要看")
    # 编号图钉是单独的数字，不算说明
    notes = [t for t in found["texts"]
             if not t["mockup"] and t["size"] >= NOTE_SIZE and not re.fullmatch(r"\d{1,2}", t["text"])]
    used = {t["id"] for t in notes}
    rows = {}
    for tag in found["tags"]:
        rows.setdefault(tag["row"], {"y": tag["y"]})[tag["kind"]] = tag["value"]
    screens, titles = [], set()
    for row in sorted(rows.values(), key=lambda r: r["y"]):
        near = [t for t in notes if t["size"] >= TITLE_SIZE and t["x"] < position(board)[0] + LEFT_WIDTH
                and abs(t["y"] - row["y"]) < SAME_ROW]
        label = f"{row.get('工程', '?')}／{row.get('视觉', '?')}"
        if len(near) != 1:
            warnings.append(f"{where} 有一组标注（{label}）旁边" + ("没有界面标题" if not near else "有多个标题，对不上"))
            continue
        titles.add(near[0]["id"])
        screens.append({"title": near[0]["text"], "engineering": row.get("工程", "?"), "visual": row.get("视觉", "?")})
        if "?" in label:
            warnings.append(f"{where} 的“{near[0]['text']}”缺少工程或视觉标注")
    if not screens:
        warnings.append(f"{where} 没有认出界面标题和标注，要人工看稿")
        screens.append({"title": board["name"], "engineering": "?", "visual": "?"})
    sections = []
    for t in sorted((t for t in notes if t["id"] not in titles), key=lambda t: (t["y"], t["x"])):
        if t["size"] >= TITLE_SIZE:
            sections.append({"title": t["text"], "lines": []})
        else:
            if not sections:
                sections.append({"title": "", "lines": []})
            sections[-1]["lines"].append(t["text"])
    return {"id": board["id"], "screens": screens, "sections": sections, "skipped": found["skipped"],
            "pictures": found["pictures"],  # 说明区的贴图，里面可能有规则表，脚本读不出文字
            # 界面示意里的字和小字：是界面显示的内容，不是规则；留在数据里备查
            "ui_texts": [t["text"] for t in found["texts"] if t["id"] not in used]}


def parse_file(data):
    """返回 ({页面名: [画板]}, warnings)。"""
    pages, warnings = {}, []
    for page in data["document"]["children"]:
        for layout in page.get("children", []):
            if layout["name"] != LAYOUT or not layout.get("visible", True):
                continue
            boards = pages.setdefault(page["name"], [])
            for child in layout.get("children", []):
                if not child.get("visible", True):
                    continue
                if child["name"].startswith("Comp_"):
                    boards.append(parse_board(child, layout, warnings))
                elif not child["name"].endswith("交互文档模板"):  # 标题、说明、结尾的固定模板
                    warnings.append(f"{page['name']} 页的“{child['name']}”（{child['id']}）不是 Comp_ 画板，没有拆")
    if not any(pages.values()):
        raise UxError(f"没找到“{LAYOUT}”下的 Comp_ 画板，这份稿子没按交互文档模板画，不能用脚本拆")
    return pages, warnings


# ---------- PC 与 HT 对照 ----------

def normalize(text):
    return re.sub(r"[\s，。、；：,.;:]", "", text).lower()


def similar(a, b):
    return SequenceMatcher(None, a, b).ratio()


def names(board):
    return "、".join(s["title"] for s in board["screens"])


def lines(board):
    return [t for s in board["sections"] for t in s["lines"]]


def match_score(a, b):
    """标题相同 3 分，一方是另一方加后缀（“甲”和“甲-乙”）2 分，否则按相似度。"""
    best = 0
    for p in (s["title"] for s in a["screens"]):
        for q in (s["title"] for s in b["screens"]):
            related = p.startswith(q + "-") or q.startswith(p + "-")
            best = max(best, 3 if p == q else 2 if related else similar(p, q))
    return best


def compare(pc, ht):
    """逐画板对照。inherited 是 HT 没重写的 PC 说明，是否真的沿用要再判断。"""
    pairs = sorted(((match_score(a, b), i, j) for i, a in enumerate(pc) for j, b in enumerate(ht)),
                   key=lambda p: (-p[0], p[1], p[2]))
    mate, used = {}, set()
    for score, i, j in pairs:
        if score >= 0.6 and i not in used and j not in mate:
            mate[j] = (i, score)
            used.add(i)
    result = []
    for j, board in enumerate(ht):
        if j not in mate:
            result.append({"ht": names(board), "pc": None, "added": lines(board)})
            continue
        i, score = mate[j]
        old, new = lines(pc[i]), lines(board)
        old_keys, new_keys = {normalize(t) for t in old}, {normalize(t) for t in new}
        refs = [t for t in new if SAME_AS_PC.search(t)]
        left = [t for t in old if normalize(t) not in new_keys]
        added = [t for t in new if normalize(t) not in old_keys and t not in refs]
        same, changed = len(old) - len(left), []
        for ratio, a, b in sorted(((similar(normalize(a), normalize(b)), a, b) for a in left for b in added),
                                  reverse=True):
            if ratio >= 0.5 and a in left and b in added:
                changed.append({"pc": a, "ht": b})
                left.remove(a)
                added.remove(b)
        result.append({"ht": names(board), "pc": names(pc[i]), "title_guess": score < 2, "same_as_pc": refs,
                       "same": same, "changed": changed, "added": added, "inherited": left})
    return result, [names(b) for i, b in enumerate(pc) if i not in used]


# ---------- 输出 ----------

def flat(text):
    return re.sub(r"\s*\n\s*", " / ", text).replace("|", "\\|")


def labelled(board):
    """标签写了复用。标签只作参考，从哪里起步看 start。"""
    return any("复用" in s["engineering"] or "复用" in s["visual"] for s in board["screens"])


def sources(board):
    return [t for t in lines(board) if SOURCE.search(t)]


def start(board):
    """从哪里起步，只看说明文字：写了复用哪个界面才直接拷贝工程；工程、视觉标签不作准。"""
    found = sources(board)
    if any(REUSED.search(t) and WINDOW.search(t) for t in found):
        return COPY
    if any(WINDOW.search(t) or "对比现有" in t for t in found):
        return ADAPT
    return SAME if any(SAME_AS_PC.search(t) for t in lines(board)) else BUILD


def render(data, key, pages, warnings, diff, only_pc):
    out = [f"# {data.get('name', key)}", "",
           "由 `ux_split.py` 生成，重跑会覆盖；结论写到别的文件。",
           f"稿子版本 {data.get('version', '?')}，修改时间 {data.get('lastModified', '?')}。", "",
           "## 界面清单", "", "| 页面 | 界面 | 起步方式 | 说明里提到的现有界面 | 工程标签 | 视觉标签 |", "| --- | --- | --- | --- | --- | --- |"]
    for page, boards in pages.items():
        for board in boards:
            link = f"https://www.figma.com/design/{key}/?node-id={board['id'].replace(':', '-')}"
            unique = lambda field: "/".join(dict.fromkeys(s[field] for s in board["screens"]))
            title = "<br>".join(flat(s["title"]) for s in board["screens"])
            source = "<br>".join(map(flat, sources(board))) or ("-（标签写了复用，说明没写）" if labelled(board) else "-")
            out.append(f"| {page} | [{title}]({link}) | {start(board)} | {source} | {unique('engineering')} | {unique('visual')} |")
    pictured = [f"- {page}：{names(b)}，{len(b['pictures'])} 张" for page, bs in pages.items() for b in bs if b["pictures"]]
    if pictured:
        out += ["", "## 要看图的画板", "", "说明区有贴图，里面可能有规则表或提示文字，脚本读不出来：", ""] + pictured
    if warnings:
        out += ["", "## 脚本没处理好的地方", ""] + [f"- {w}" for w in warnings]
    if diff:
        out += ["", "## PC 与 HT 对照", "", "“改了”按文字相似度配对，只供核对，以原文为准。"]
        for item in diff:
            if item["pc"] is None:
                out += ["", f"### {item['ht']}（只有 HT）", ""] + [f"- {flat(t)}" for t in item["added"]]
                continue
            rename = "" if item["pc"] == item["ht"] else f"（PC：{item['pc']}" + ("，按名字猜的）" if item["title_guess"] else "）")
            refs = "；".join(map(flat, item["same_as_pc"]))
            out += ["", f"### {item['ht']}{rename}", "",
                    f"- HT 原文：{refs or '**没写与 PC 一致**'}；两端相同 {item['same']} 条"]
            if item["changed"]:
                out += ["- 改了："] + [f"  - PC：{flat(c['pc'])}<br>HT：{flat(c['ht'])}" for c in item["changed"]]
            if item["added"]:
                out += ["- HT 新写："] + [f"  - {flat(t)}" for t in item["added"]]
            if item["inherited"]:
                head = "暂按沿用 PC，要逐条判断：" if refs else "**PC 有、HT 没提，要问：**"
                out += [f"- {head}"] + [f"  - {flat(t)}" for t in item["inherited"]]
        if only_pc:
            out += ["", "### 只有 PC 有的界面", ""] + [f"- {t}" for t in only_pc]
    out += ["", "## 说明原文"]
    for page, boards in pages.items():
        for board in boards:
            out += ["", f"### {page}：{names(board)}", ""]
            for section in board["sections"]:
                if section["title"]:
                    out.append(f"- **{flat(section['title'])}**")
                out += [f"  - {flat(t)}" for t in section["lines"]]
    skipped = [t for boards in pages.values() for b in boards for t in b["skipped"]]
    if skipped:
        out += ["", "## 已剔除（GUI、VX）", ""] + [f"- {flat(t)}" for t in skipped]
    return "\n".join(out) + "\n"


def run(root_arg, global_arg, link, refresh=False):
    key, node = parse_link(link)
    root, personal, global_config = workspace.paths(root_arg, global_arg)
    workspace.require_initialized(root)
    config = workspace.load_config(root_arg, global_arg)
    data, fetched = load_file(key, global_config.parent / "figma-cache", config, refresh)
    pages, warnings = parse_file(data)
    by_name = {name.strip().upper(): boards for name, boards in pages.items()}
    pc, ht = by_name.get("PC", []), by_name.get("HT", [])
    diff, only_pc = compare(pc, ht) if pc and ht else ([], [])
    if not (pc and ht):
        warnings.append(f"没有同时找到 PC、HT 两页（有：{'、'.join(pages)}），没做双端对照")
    focus = None
    if node:  # 链接指向某个界面时告诉调用方，仍处理整份
        for layout in (l for p in data["document"]["children"] for l in p.get("children", []) if l["name"] == LAYOUT):
            for child in layout.get("children", []):
                if any(n["id"] == node for n in visible(child)):
                    focus = next((names(b) for bs in pages.values() for b in bs if b["id"] == child["id"]), None)
    folder = personal / "figma" / key
    folder.mkdir(parents=True, exist_ok=True)
    report, raw = folder / "稿子拆分.md", folder / "稿子拆分.json"
    workspace.atomic_write(report, render(data, key, pages, warnings, diff, only_pc).encode("utf-8"))
    workspace.atomic_write(raw, json.dumps({"pages": pages, "compare": diff, "only_pc": only_pc, "warnings": warnings},
                                           ensure_ascii=False, indent=1).encode("utf-8"))
    return {"name": data.get("name"), "last_modified": data.get("lastModified"), "requested_figma": fetched,
            "report": str(report), "data": str(raw), "link_points_to": focus,
            "boards": {name: len(boards) for name, boards in pages.items()},
            "start": {f"{name}：{names(b)}": start(b) for name, bs in pages.items() for b in bs},
            "label_only": [f"{name}：{names(b)}" for name, bs in pages.items() for b in bs if labelled(b) and not sources(b)],
            "look_at_pictures": [f"{name}：{names(b)}" for name, bs in pages.items() for b in bs if b["pictures"]],
            "to_judge": sum(len(d.get("inherited", [])) for d in diff), "warnings": warnings}


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="拆整份 UX 交互稿：界面清单、复用来源、PC／HT 对照")
    parser.add_argument("--root", default=".")
    parser.add_argument("--global-config", default=str(Path.home() / workspace.DIRECTORY / "config.json"))
    parser.add_argument("--link", required=True, help="Figma 链接；带不带 node-id 都处理整份文件")
    parser.add_argument("--refresh", action="store_true", help="稿子更新后重新取（占一次 Figma 请求额度）")
    args = parser.parse_args(argv)
    try:
        result = run(args.root, args.global_config, args.link, args.refresh)
    except (UxError, workspace.WorkspaceError, OSError) as error:
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False))
        return 1
    print(json.dumps({"ok": True, **result}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
