#!/usr/bin/env python3
"""GUI 效果图（资源目录下 xgt/ 里的 png）：登记成界面的参考图，核对新增界面是不是都有效果图。

GUI 没给路径之前按稿子做；给了以后新界面的最终样子以效果图为准，操作和规则仍看稿子。
  python ux_effect.py --root <项目> --link <链接> --page PC|HT [--art <GUI 给的路径> ...]

--art 可以是 SVN 地址（只更新这一个目录）或本机目录，给到资源目录或 xgt 目录都行；登记过的不用再写。
图按文件名对界面标题，结果写在 <项目>/.mhxy-workspace/figma/<文件 key>/效果图-<页>.json：
  {"art": [路径], "map": {"图名.png": ["画板 id"]}, "extra": {"图名.png": "不对应新增界面的原因"}, "without": {"画板 id": "没有效果图的原因"}}
对不上的列在 problems，要告诉用户；对应关系自己看图写进 map，extra 和 without 由用户定，不自己写。
图拷到 图-<页>/效果图/，验收文档和样式报告重新生成时会用上；需求文档要自己换成效果图，漏了 ux_need.py 会报。
退出码：0 都对上了；1 有对不上的或失败。
"""
import argparse
import json
from pathlib import Path
import re
import shutil
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ux_split as ux  # noqa: E402
import workspace  # noqa: E402

FOLDER = "xgt"
KEYS = ("map", "extra", "without")


def settings(folder, page):
    path = Path(folder) / f"效果图-{page}.json"
    try:
        found = json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else {}
    except ValueError as error:
        raise ux.UxError(f"{path.name} 不是合法 JSON：{error}") from None
    if not all(isinstance(found.get(k, {}), dict) for k in KEYS):
        raise ux.UxError(f"{path.name} 的 {'、'.join(KEYS)} 要写成对象，格式见 ux_effect.py 开头")
    if not all(v for k in KEYS for v in found.get(k, {}).values()):
        raise ux.UxError(f"{path.name} 的 map 要写画板 id，extra、without 要写原因")
    return found


def pictures(places):
    """资源目录下所有 xgt/ 里的图：{图名: 路径}；不同目录里重名的带上目录名。"""
    files = []
    for place in map(Path, places):
        tops = [place] if place.name.lower() == FOLDER else sorted(p for p in place.rglob("*") if p.is_dir() and p.name.lower() == FOLDER)
        files += [f for top in tops for f in sorted(top.rglob("*")) if f.suffix.lower() in (".png", ".jpg", ".jpeg")]
    files = list(dict.fromkeys(files))
    names = [f.name.lower() for f in files]
    return {f.name if names.count(f.name.lower()) == 1 else f"{f.parent.parent.name}-{f.name}": f for f in files}


def new_boards(boards, pc=None):
    """自己拼的界面，GUI 应该给效果图；HT 只写与 PC 一致的，看 PC 同一个界面。"""
    found = []
    for ident, board in boards.items():
        way = ux.start(board)
        if way == ux.SAME and pc:
            way = ux.start(max(pc.values(), key=lambda b: ux.match_score(b, board)))
        if way == ux.BUILD:
            found.append(ident)
    return found


def plain(text):
    return re.sub(r"[\W_\d]", "", text).lower()


def match(names, boards):
    """按文件名对界面标题：图名包含标题里的一段，或反过来。对上好几个的不猜。"""
    found = {}
    for name in names:
        word, hits = plain(Path(name).stem), {}
        for ident, board in boards.items():
            for title in (s["title"] for s in board["screens"]):
                for part in filter(None, map(plain, [title, *re.split(r"[-—－]", title)])):
                    if len(word) >= 2 and len(part) >= 2 and (part in word or word in part):
                        hits[ident] = max(hits.get(ident, 0), min(len(part), len(word)))
        best = [i for i, n in hits.items() if n == max(hits.values())]
        if len(best) == 1:
            found[name] = best
    return found


def compare(names, boards, new, config):
    """返回 ({图: [画板]}, 对不上的说明)。"""
    linked = {n: [b] if isinstance(b, str) else list(b) for n, b in (config.get("map") or {}).items()}
    extra, without = config.get("extra") or {}, config.get("without") or {}
    problems = [f"登记的效果图不见了：{n}" for n in [*linked, *extra] if n not in names]
    problems += [f"{n} 对应的画板不存在：{b}" for n, bs in linked.items() for b in bs if b not in boards]
    linked = {n: [b for b in bs if b in boards] for n, bs in linked.items() if n in names}
    linked.update(match([n for n in names if n not in linked and n not in extra], boards))
    have = {b for bs in linked.values() for b in bs}
    lack = [b for b in new if b not in have and b not in without]
    odd = [n for n in names if n not in extra and not set(linked.get(n, [])) & set(new) and n not in (config.get("map") or {})]
    if lack or odd:
        problems.insert(0, f"新增界面 {len(new)} 个，效果图 {len(names)} 张，对不上，要告诉用户")
    problems += [f"新增界面没有效果图：{ux.names(boards[b])}（{b}）" for b in lack]
    problems += [f"效果图不对应新增界面：{n}" + (f"（按名字像“{ux.names(boards[linked[n][0]])}”，不是新增）" if linked.get(n) else "") for n in odd]
    return linked, problems


def references(folder, page):
    """登记过的效果图：{画板 id: [相对稿子目录的图片路径]}。"""
    config = settings(folder, page)
    found = {}
    for name, boards in (config.get("linked") or {}).items():
        path = f"图-{page}/效果图/{name}"
        if (Path(folder) / path).is_file():
            for board in boards:
                found.setdefault(board, []).append(path)
    return found


def state(folder, page):
    """给其他脚本的一句提示：还没给效果图，或有对不上的。"""
    config = settings(folder, page)
    if not config.get("art"):
        return "还没有 GUI 效果图，样子先按稿子；拿到资源路径后跑 ux_effect.py"
    return "；".join(config.get("problems") or [])


def run(args):
    import ux_accept
    import ux_prefab
    key, _ = ux.parse_link(args.link)
    root, personal, global_config = workspace.paths(args.root, args.global_config)
    workspace.require_initialized(root)
    cache = global_config.parent / "figma-cache"
    if not (cache / key / "file.json").is_file():
        raise ux.UxError("还没拆稿，先运行 ux_split.py")
    data, _ = ux.load_file(key, cache, {})
    boards = ux_accept.select_page(data, args.page)[0]
    pc = ux_accept.select_page(data, "PC")[0] if args.page == "HT" else None
    folder = personal / "figma" / key
    config = settings(folder, args.page)
    art = args.art or config.get("art") or []
    if not art:
        raise ux.UxError("还没登记效果图路径，加 --art <GUI 给的 SVN 地址或本机目录>")
    places = [Path(a) if Path(a).is_dir() else ux_prefab.art(a)[0] for a in art]
    files = pictures(places)
    if not files:
        raise ux.UxError(f"{'、'.join(map(str, places))} 下面没有 {FOLDER}/ 或里面没有图；问用户路径对不对")
    new = new_boards(boards, pc)
    linked, problems = compare(list(files), boards, new, config)
    target = folder / f"图-{args.page}" / "效果图"
    target.mkdir(parents=True, exist_ok=True)
    for old in target.iterdir():  # 这个目录只放本脚本拷来的图
        if old.is_file() and old.name not in files:
            old.unlink()
    changed = []
    for name, path in files.items():
        copy = target / name
        if not copy.is_file() or copy.read_bytes() != path.read_bytes():
            changed.append(name)
            shutil.copyfile(path, copy)
    config = {"art": list(art), **{k: config.get(k) or {} for k in KEYS}, "linked": linked, "problems": problems}
    workspace.atomic_write(folder / f"效果图-{args.page}.json", json.dumps(config, ensure_ascii=False, indent=1).encode("utf-8"))
    return {"ok": not problems, "new_boards": [ux.names(boards[b]) for b in new], "pictures": len(files),
            "linked": {n: [ux.names(boards[b]) for b in bs] for n, bs in linked.items()}, "changed": changed,
            "problems": problems, "folder": str(target),
            "next": "需求文档里这些界面的配图换成效果图，再跑 ux_need.py、ux_accept.py build、ux_style.py"}


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="登记 GUI 效果图并核对数量")
    parser.add_argument("--root", default=".")
    parser.add_argument("--global-config", default=str(Path.home() / workspace.DIRECTORY / "config.json"))
    parser.add_argument("--link", required=True)
    parser.add_argument("--page", default="PC", type=lambda v: v.strip().upper(), choices=("PC", "HT"))
    parser.add_argument("--art", nargs="+", help="GUI 给的 SVN 地址或本机目录")
    args = parser.parse_args(argv)
    try:
        result = run(args)
    except (ux.UxError, workspace.WorkspaceError, OSError) as error:
        result = {"ok": False, "error": str(error)}
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
