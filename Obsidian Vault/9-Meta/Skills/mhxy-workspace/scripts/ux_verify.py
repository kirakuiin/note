#!/usr/bin/env python3
"""做完界面后的一次性自查：结构检查、逐个加载截图、和稿子比对，汇总成一份结论。约一分半钟。

读工作区 figma/<稿子>/ 下的 样式-<页>.json（工程目录 dir、对应关系、已有结论）和 组合-<页>.json；截图放 图-<页>/预览。
样式-<页>.json 的 known 写已知还缺的图：{"图名": "原因"}，不再算问题，但会一直列出来。
退出码：0 没有要处理的；1 有问题，或有一步没跑成。
"""
import argparse
import json
from pathlib import Path
import re
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ux_prefab  # noqa: E402
import ux_preview  # noqa: E402
import ux_split as ux  # noqa: E402
import ux_style  # noqa: E402
import workspace  # noqa: E402


def uncompared(folder, config, layout):
    """工程里没和稿子比过的界面：没写在 pairs 里，也没拼进或嵌进比过的窗口。"""
    files = {re.sub(r"^M?\d*[^_]*_|_UI$", "", f.stem): f for f in sorted(Path(folder).glob("*.mhprefab"))}
    todo, seen = [], set()
    for pair in config.get("pairs") or []:
        name = pair.get("ui") or re.sub(r"^M?\d*[^_]*_|_UI$", "", Path(pair.get("prefab", "")).stem)
        one = layout.get(name) or {"ui": name}
        todo += [one.get("ui", name), *(m["ui"] for m in one.get("mount", []))]
    while todo:
        name = todo.pop()
        if name in files and name not in seen:
            seen.add(name)
            todo += [re.sub(r"^M?\d*[^_]*_|_UI$", "", Path(n).stem) for _, n in ux_prefab.references(ux_prefab.load(files[name])[0])]
    return [n for n in files if n not in seen]


def summary(checked, preview, styled, known, missed=()):
    """三步的结果合成一份：problems 要处理，known 是已知还缺的，waiting 等别人定，uncompared 没和稿子比过。"""
    problems, waiting = list(checked["problems"]), {}
    if preview.get("error"):
        problems.append(f"预览没跑成：{preview['error']}")
    for name, shot in preview.get("shots", {}).items():
        problems += [f"{name} 加载报错：{e}" for e in shot["errors"]]
        if shot["waiting"] and not shot["errors"]:
            problems.append(f"{name} 没等到加载完成，截图可能不全")
        for image in shot["missing"]:
            if image in known:
                waiting[image] = known[image]
            else:
                problems.append(f"{name} 缺图：{image}")
    if styled["open"]:
        problems.append(f"和稿子有 {styled['open']} 条差异没处理，见 {styled['report']}")
    return {"ok": not problems, "files": checked["files"], "shots": len(preview.get("shots", {})), "problems": problems, "known": waiting,
            "waiting": styled.get("waiting", []), "uncompared": list(missed),
            "notes": checked["notes"] + styled["warnings"], "report": styled["report"]}


def run(args):
    key, _ = ux.parse_link(args.link)
    root, personal, _ = workspace.paths(args.root, args.global_config)
    page = args.page.strip().upper()
    folder = personal / "figma" / key

    def read(name):
        path = folder / f"{name}-{page}.json"
        return json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else {}
    config = read("样式")
    if not config.get("dir"):
        raise ux.UxError(f"样式-{page}.json 里要写 dir（界面工程目录）")
    checked = ux_prefab.check(config["dir"], root=root)
    tests = [str(root.parent / "_test")]
    jobs, outside = ux_preview.plan(config["dir"], read("组合"), (), tests)
    packs = [str(ux_preview.PACK)] if ux_preview.PACK.is_dir() else []
    preview = ux_preview.shots(config["dir"], folder / f"图-{page}" / "预览", jobs, tests + packs, args.seconds, outside)
    return summary(checked, preview, ux_style.run(args), config.get("known") or {},
                   uncompared(config["dir"], config, read("组合")))


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="界面自查：检查、截图、比对稿子")
    parser.add_argument("--root", default=".")
    parser.add_argument("--global-config", default=str(Path.home() / workspace.DIRECTORY / "config.json"))
    parser.add_argument("--link", required=True)
    parser.add_argument("--page", default="HT")
    parser.add_argument("--seconds", type=int, default=300, help="截图最多等多久")
    try:
        result = run(parser.parse_args(argv))
    except (ux.UxError, workspace.WorkspaceError, OSError, ValueError, KeyError) as error:
        result = {"ok": False, "error": str(error)}
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
