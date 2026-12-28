#!/usr/bin/env python3
"""核对需求文档和交互稿：说明有没有漏、引用是不是原文、条目编号对不对，HT 文档引用的 PC 条目后来有没有改。只读。

文档写法见 references/ux-doc.md「需求文档」。先用 ux_split.py 拆稿（本脚本只读它的缓存，不请求 Figma）。
  python ux_need.py --root <项目> --link <链接> --docs <文档目录> --page PC|HT
退出码：0 没有问题；1 有问题或失败。
"""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ux_accept as accept  # noqa: E402
import ux_effect  # noqa: E402
import ux_split as ux  # noqa: E402
import workspace  # noqa: E402

ITEM = re.compile(r"^[A-Z]{1,3}\d+(?:-\d+)?$")
REFERENCE = re.compile(r"(?<![A-Za-z0-9])([A-Z]{1,2}\d+(?:-\d+)?)(?![A-Za-z0-9])")
QUOTE = re.compile(r"「([^」]+)」")
OTHER_SOURCE = re.compile(r"〔")  # 〔策划案〕这类标记：引文来自稿子以外，不和稿子比
MIN_PART = 4  # 引文按省略号断开后，短于这个字数的片段多是按钮名，不比
OPEN = re.compile(r"待确认|待定|未定")


def squeeze(text):
    """只留文字和数字：空白、标点、加粗和换行标记的差异不算。"""
    return re.sub(r"[\W_]", "", re.sub(r"<br\s*/?>", "", text)).lower()


def documents(folder, page):
    """HT 文档以 HT 开头，其余是 PC；README 是索引，不算。"""
    files = sorted(p for p in Path(folder).glob("*.md") if p.stem.upper() != "README")
    return [p for p in files if p.stem.upper().startswith("HT") == (page == "HT")]


def cells(line):
    return [c.strip() for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]


def items(files):
    """返回 {编号: (文件名, 单元格列表)} 和同一份文档里重复的编号。条目是第一格为编号的表格行。"""
    found, repeated = {}, []
    for path in files:
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            row = cells(line) if line.lstrip().startswith("|") else []
            if len(row) > 1 and ITEM.match(row[0]):
                if found.get(row[0], ("",))[0] == path.name:
                    repeated.append(row[0])
                found[row[0]] = (path.name, row)
    return found, repeated


def snapshot(files):
    """每个条目的内容指纹；确认 HT 需求时存下来，以后比出 PC 改了哪些。"""
    return {i: hashlib.sha256(squeeze("|".join(row[1:])).encode()).hexdigest()[:16] for i, (_, row) in items(files)[0].items()}


def parts(quote):
    return [p for p in (squeeze(p) for p in re.split(r"…+|\.{3,}|/", quote)) if len(p) >= MIN_PART]


def coverage(boards, files, skip):
    """稿子说明里，文档既没整句写进去、也没引用其中一段的；只有冒号结尾的小标题不算。"""
    texts = [p.read_text(encoding="utf-8-sig") for p in files]
    whole = squeeze("".join(texts))
    quoted = [part for text in texts for q in QUOTE.findall(text) for part in parts(q)]
    skipped = {squeeze(t) for t in skip}
    missing = []
    for board in boards.values():
        for line in ux.lines(board):
            plain = squeeze(line)
            if plain and not re.fullmatch(r"[^\n]{1,12}[：:]", line.strip()) and plain not in whole and plain not in skipped and not any(q in plain for q in quoted):
                missing.append(f"{ux.names(board)}：{ux.flat(line)[:80]}")
    return missing


def misquoted(boards, files):
    """标成稿子原文、稿子里却找不到的引文。"""
    corpus = squeeze("\n".join(t for b in boards.values() for t in
                               [*ux.lines(b), *b["ui_texts"], *(s["title"] for s in b["screens"] + b["sections"])]))
    wrong = []
    for path in files:
        for number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
            if not re.match(r"\s*(\||-|\d+\.)", line) or OTHER_SOURCE.search(line) or "图" in line or "](" in line or ".mhprefab" in line:  # 贴图里的字拆不出来；带链接、文件名的是在引用别处
                continue
            wrong += [f"{path.name}:{number} {q[:50]}" for q in QUOTE.findall(line) if any(p not in corpus for p in parts(q))]
    return wrong


def references(ht, pc):
    """返回 {HT 条目: [引用的 PC 条目]} 和引用错的。"""
    units = {re.match(r"[A-Z]+\d*", i)[0] for i in pc}
    used, wrong = {}, []
    for ident, (name, row) in ht.items():
        found = REFERENCE.findall(row[1])
        used[ident] = [r for r in found if r in pc]
        wrong += [f"{name} {ident} 引用的 PC 条目 {r} 不存在" for r in found if r not in pc and r not in units]
    return used, wrong


def outdated(ht, pc_files, saved):
    """HT 确认之后 PC 又改了的条目：HT 写过差异的要复核，没写的自动跟着变但界面和代码可能要改。"""
    now = snapshot(pc_files)
    changed = sorted(i for i in now.keys() | saved.keys() if now.get(i) != saved.get(i))
    used, _ = references(ht, now | saved)
    review = {h: sorted(set(r) & set(changed)) for h, r in used.items() if set(r) & set(changed)}
    return {"review": review, "follow": [i for i in changed if not any(i in r for r in review.values())]}


def check(boards, docs, page, skip=(), saved=None):
    """skip 是不用写进文档的原文；saved 是 HT 上次确认时的 PC 条目指纹，给了就报 PC 之后的改动。"""
    files = documents(docs, page)
    if not files:
        raise ux.UxError(f"{docs} 里没有 {page} 的需求文档")
    found, repeated = items(files)
    problems = [f"条目编号重复：{i}" for i in sorted(set(repeated))]
    if not found:
        problems.append("没有带编号的条目，格式见 ux-doc.md「需求文档」")
    problems += [f"稿子说明没写进文档：{t}" for t in coverage(boards, files, skip)]
    problems += [f"「」里不是稿子原文：{t}" for t in misquoted(boards, files)]
    result = {"files": [p.name for p in files], "items": len(found)}
    if page == "HT":
        pc_files = documents(docs, "PC")
        problems += references(found, items(pc_files)[0])[1]
        if saved and any((changed := outdated(found, pc_files, saved)).values()):
            result["pc_changed"] = changed
    result["open_questions"] = [f"{p.name}:{n}" for p in files for n, line in
                                enumerate(p.read_text(encoding="utf-8-sig").splitlines(), 1) if OPEN.search(line) and not line.startswith("#")]
    return {**result, "ok": not problems, "problems": problems, "counts": dict(Counter(p.split("：")[0] for p in problems))}


def without_effect(docs, page, folder):
    """登记过、需求文档却没引用的效果图：界面样子以它为准，配图要换。"""
    text = "".join(p.read_text(encoding="utf-8-sig") for p in documents(docs, page))
    names = dict.fromkeys(Path(p).name for paths in ux_effect.references(folder, page).values() for p in paths)
    return [f"需求文档没引用效果图：{n}" for n in names if not re.search(r"\]\([^)\n]*" + re.escape(n), text)]


def load_boards(root_arg, global_arg, link, page):
    """返回 (稿子 key, 存稿子结果的目录, 这一页的画板, HT 里和 PC 一字不差、不用再写的说明)；只读缓存。"""
    key, _ = ux.parse_link(link)
    root, personal, global_config = workspace.paths(root_arg, global_arg)
    workspace.require_initialized(root)
    cache = global_config.parent / "figma-cache"
    if not (cache / key / "file.json").is_file():
        raise ux.UxError("还没拆稿，先运行 ux_split.py")
    data = ux.load_file(key, cache, {})[0]
    same = [t for b in accept.select_page(data, "PC")[0].values() for t in ux.lines(b)] if page == "HT" else []
    return key, personal / "figma" / key, accept.select_page(data, page)[0], same


def read_notes(folder, page):
    """`需求-<页>.json`：skip 是不用写进需求的 {"原文": "原因"}，pc_items 由 --confirm 写。"""
    path = folder / f"需求-{page}.json"
    try:
        notes = json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else {}
    except ValueError as error:
        raise ux.UxError(f"{path.name} 不是合法 JSON：{error}") from None
    if not all((notes.get("skip") or {}).values()):
        raise ux.UxError(f"{path.name} 的 skip 要写原因")
    return notes


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="核对需求文档和交互稿")
    parser.add_argument("--root", default=".")
    parser.add_argument("--global-config", default=str(Path.home() / workspace.DIRECTORY / "config.json"))
    parser.add_argument("--link", required=True)
    parser.add_argument("--docs", required=True, help="需求文档目录")
    parser.add_argument("--page", default="PC", choices=("PC", "HT"))
    parser.add_argument("--confirm", action="store_true", help="用户确认了 HT 需求：记下现在的 PC 条目，以后 PC 改了能指出要复核哪些")
    args = parser.parse_args(argv)
    try:
        _, folder, boards, same = load_boards(args.root, args.global_config, args.link, args.page)
        notes = read_notes(folder, args.page)
        result = check(boards, args.docs, args.page, [*(notes.get("skip") or {}), *same], notes.get("pc_items"))
        if lost := without_effect(args.docs, args.page, folder):
            result.update(ok=False, problems=result["problems"] + lost)
        if note := ux_effect.state(folder, args.page):
            result["effect"] = note
        if args.confirm and args.page == "HT" and result["ok"]:
            notes["pc_items"] = snapshot(documents(args.docs, "PC"))
            workspace.atomic_write(folder / "需求-HT.json", json.dumps(notes, ensure_ascii=False, indent=1).encode("utf-8"))
            result.pop("pc_changed", None)
    except (ux.UxError, workspace.WorkspaceError, OSError) as error:
        result = {"ok": False, "error": str(error)}
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
