#!/usr/bin/env python3
"""做完界面后的一次性自查：结构检查、代码用到的控件、逐个加载截图、和稿子比对，汇总成一份结论。约一分半钟。

读工作区 figma/<稿子>/ 下的 样式-<页>.json（工程目录 dir、对应关系、已有结论）和 组合-<页>.json；截图放 图-<页>/预览。
每个子界面、页签（界面@页签）、代码切的状态（界面#控件）都要比过：能自动比的写进 样式-<页>.json 的 pairs；只能看图比的、稿子没画的，
看过以后在 looked 写 {"名字": "结论和依据"}，名字照 uncompared 里的抄；看出问题就写“要改：……”，改好之前不算通过。没着落的算没通过。suggest 是脚本猜的对应画板。
验收通过以后界面又改了会影响功能的地方，对应条目要重验（见 ux_retest.py）。
样式-<页>.json 的 known 写已知还缺的图：{"图名": "原因"}，不再算问题，但会一直列出来。
HT 页的 code 写 {"pc": PC 工程目录, "files": [界面代码，相对项目], "known": {"类名 控件名": "原因"}}，查代码用到的控件互通端有没有。
最后出验收报告（acceptance，说明见 ux_report.py）：changed 是样子和上次确认过的不同的控件，moved 是和稿子错开几像素的，都要看一眼，但不算没通过。
退出码：0 没有要处理的；1 有问题，或有一步没跑成。
"""
import argparse
import json
from pathlib import Path
import re
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ux_accept  # noqa: E402
import ux_code  # noqa: E402
import ux_prefab  # noqa: E402
import ux_preview  # noqa: E402
import ux_report  # noqa: E402
import ux_retest  # noqa: E402
import ux_split as ux  # noqa: E402
import ux_style  # noqa: E402
import workspace  # noqa: E402


short = ux_retest.short


def coverage(folder, config, layout, done):
    """每个界面、页签、状态和稿子比过没有。done 是 ux_style 报的每组对照：{"pair", "board", "data", "shown"}。

    返回 (没比的名字, looked 里没用到的名字)。名字：界面；界面@页签；界面#控件（那组状态）；界面·画板（写了对应关系却没数据可比的）。
    """
    looked = config.get("looked") or {}
    if bad := [k for k, v in looked.items() if not str(v or "").strip()]:
        raise ux.UxError(f"looked 要写结论：{'、'.join(bad)}")
    mains = {short(f.name): ux_prefab.load(f)[0] for f in sorted(Path(folder).glob("*.mhprefab"))}
    seen, tabs, status, wanted = set(), set(), {}, []
    for one in done:
        pair = one["pair"]
        name = pair.get("ui") or short(pair.get("prefab", ""))
        job = layout.get(name) or {}
        label = f"{pair.get('as') or name}·{re.split('[-—、]', one['board'])[-1]}"
        if not one["data"]:
            wanted.append(label)
        ui, todo = job.get("ui", name), [job.get("ui", name), *(m["ui"] for m in job.get("mount", []))]
        if ui in mains:
            main = mains[ui]["mhxy_data"]["MainMap"]
            for group in ux_preview.pages(main):
                closed = {*job.get("hide", []), *(p for p in group if one["shown"] in group and p != one["shown"]), *(p for p in ux_preview.closed(main, group) if p not in job.get("show", []))}
                tabs |= {(ui, p) for p in group if p not in closed}
        while todo:
            inner = todo.pop()
            status.setdefault(inner, set()).update(pair.get("status", ()))
            if inner in mains and inner not in seen:
                seen.add(inner)
                todo += [short(n) for _, n in ux_prefab.references(mains[inner])]
    for name, data in mains.items():
        main = data["mhxy_data"]["MainMap"]
        if name not in seen:
            wanted.append(name)
        wanted += [f"{name}@{p}" for group in ux_preview.pages(main) for p in group if (name, p) not in tabs]
        wanted += [f"{name}#{one['name']}" for one in ux_preview.states(main) if set(one["names"]) - status.get(name, set())]
    wanted = list(dict.fromkeys(wanted))
    return [w for w in wanted if w not in looked], [k for k in looked if k not in wanted]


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
    if missed:
        problems.append(f"{len(missed)} 个子页面没和稿子比过：{'、'.join(missed)}；稿子画了的写进 pairs，看图比过的、稿子没画的，把结论写进 looked")
    if styled["open"]:
        problems.append(f"和稿子有 {styled['open']} 条差异没处理，见 {styled['report']}")
    return {"ok": not problems, "files": checked["files"], "shots": len(preview.get("shots", {})), "problems": problems, "known": waiting,
            "waiting": styled.get("waiting", []), "uncompared": list(missed),
            "notes": checked["notes"] + styled["warnings"], "report": styled["report"]}


def code_check(config, root, page):
    """代码用到的控件互通端有没有：返回 (要处理的, 已知的, 说明)。"""
    code = config.get("code") or {}
    if page != "HT":
        return [], {}, []
    if not code.get("files"):
        return [], {}, ["没查代码用到的控件：PC 的界面代码写好后，在 样式-HT.json 加 code（格式见 ux_verify.py 开头）"]
    problems, known = [], {}
    for text in ux_code.check(code["pc"], config["dir"], [root / f for f in code["files"]])["problems"]:
        why = next((v for k, v in (code.get("known") or {}).items() if k and all(re.search(rf"(?<![\w.]){re.escape(w)}(?![\w])", text) for w in k.split())), None)
        if why:
            known[text] = why
        else:
            problems.append(text)
    return problems, known, []


def first_draft(args, key, folder, page, layout):
    """第一次自查时自动写出 样式-<页>.json 初稿，返回 (配置, 没找到画板的界面)。"""
    data, _ = ux.load_file(key, Path(args.global_config).parent / "figma-cache", {})
    boards, nodes = ux_accept.select_page(data, page)
    pairs, missing = ux_style.guess(args.dir, boards, nodes, (data.get("components") or {}, data.get("componentSets") or {}), layout)
    config = {"dir": str(args.dir), "pairs": pairs, "decisions": {}}
    workspace.atomic_write(folder / f"样式-{page}.json", json.dumps(config, ensure_ascii=False, indent=1).encode("utf-8"))
    return config, missing


def suggest(args, key, config, page, layout, missed):
    """没比过的界面和页签，去稿子里找最像的画板：[{"ui", "board", ...}]，核对后抄进 pairs。"""
    if not any("#" not in m and "·" not in m for m in missed):
        return []
    data, _ = ux.load_file(key, Path(args.global_config).parent / "figma-cache", {})
    boards, nodes = ux_accept.select_page(data, page)
    extra = {}
    for name in missed:
        ui, _, tab = name.partition("@")
        if tab:
            main = ux_prefab.load(next(f for f in Path(config["dir"]).glob("*.mhprefab") if short(f.name) == ui))[0]["mhxy_data"]["MainMap"]
            group = next(g for g in ux_preview.pages(main) if tab in g)
            extra[name] = {"ui": ui, "hide": [p for p in group if p != tab], "show": [tab]}
        elif "·" not in name and "#" not in name:
            extra[name] = {"ui": ui}
    found, _ = ux_style.guess(config["dir"], boards, nodes, (data.get("components") or {}, data.get("componentSets") or {}), {**layout, **extra}, list(extra))
    return [{**p, "layout": extra[p["ui"]], "name": ux.names(boards[p["board"]])} for p in found]


def run(args):
    key, _ = ux.parse_link(args.link)
    root, personal, global_config = workspace.paths(args.root, args.global_config)
    workspace.require_initialized(root)
    if not (global_config.parent / "figma-cache" / key / "file.json").is_file():
        raise ux.UxError("还没拆稿，先运行 ux_split.py")
    page = args.page.strip().upper()
    folder = personal / "figma" / key

    def read(name):
        path = folder / f"{name}-{page}.json"
        return json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else {}
    config, drafted = read("样式"), None
    if not config:
        if not args.dir:
            raise ux.UxError(f"还没有 样式-{page}.json：加 --dir <界面工程目录>，会自动写出对应关系的初稿")
        config, missing = first_draft(args, key, folder, page, read("组合"))
        drafted = {"pairs": [f"{p['ui']} → {p['board']}" for p in config["pairs"]], "missing": missing}
        if not config["pairs"]:
            raise ux.UxError(f"一个界面都没自动对上，自己在 样式-{page}.json 的 pairs 里写，格式见 ux-accept.md")
    if not config.get("dir"):
        raise ux.UxError(f"样式-{page}.json 里要写 dir（界面工程目录）")
    if not ux_prefab.grids(root, page):
        raise ux.UxError(f"{root} 里没有九宫表 share/ui_data/infovstylegrid_share.py，尺寸检查会大量误报；--root 要指向完整的项目")
    checked = ux_prefab.check(config["dir"], root=root)
    missing_controls, settled, note = code_check(config, root, page)
    checked = {**checked, "problems": checked["problems"] + missing_controls, "notes": checked["notes"] + note}
    tests = [str(root.parent / "_test")]
    jobs, outside = ux_preview.plan(config["dir"], read("组合"), (), tests)
    split = ux_preview.each_page(config["dir"], jobs, ux_preview.stacked)  # 叠在一起的页签各截一张
    for name in {j["name"] for j in jobs} - {j["name"] for j in split}:
        for kind in ("预览", "基准"):
            (folder / f"图-{page}" / kind / f"{name}.png").unlink(missing_ok=True)
    jobs = split
    packs = [str(ux_preview.PACK)] if ux_preview.PACK.is_dir() else []
    preview = ux_preview.shots(config["dir"], folder / f"图-{page}" / "预览", jobs, tests + packs, args.seconds, outside)
    styled = ux_style.run(args)
    missed, unused = coverage(config["dir"], config, read("组合"), styled["pairs"])
    result = summary(checked, preview, styled, config.get("known") or {}, missed)
    if wrong := [f"{k}（{v[3:].strip()}）" for k, v in (config.get("looked") or {}).items() if v.startswith("要改：")]:
        result["problems"].append(f"看图发现 {len(wrong)} 处要改：{'；'.join(wrong)}；改完把 looked 里的“要改：”换成新结论")
        result["ok"] = False
    result["notes"] += [f"looked 里没用到，可以删：{'、'.join(unused)}"] if unused else []
    if not missed:  # 每个子页面都有着落了，不再重复提醒
        result["notes"] = [t for t in result["notes"] if not re.search("这些页签没和稿子比过|没有稿子数据可比|没找到对得上的窗口", t)]
    retest = ux_retest.check(folder, page, root)
    result["problems"] += ux_retest.told(retest)
    result["ok"] = not result["problems"]
    result["notes"] += retest["notes"]
    result["suggest"] = suggest(args, key, config, page, read("组合"), missed)
    result["known"].update(settled)
    try:
        compared = ux_report.run(folder, page, uncompared=result["uncompared"])
        result.update(acceptance=compared["report"], changed=compared["changed"], moved=compared["moved"])
        result["notes"] += compared["not_compared"]
    except (ux.UxError, ImportError, OSError, ValueError) as error:  # 报告出不来不影响自查结论
        result["notes"].append(f"没出成验收报告：{error}")
    if drafted:  # 猜的对应关系没人看过，不能直接算通过
        result = {**result, "ok": False, "drafted": drafted}
        result["problems"].insert(0, f"样式-{page}.json 是自动写的初稿：核对 drafted 里的对应关系，missing 里稿子画了的补上，再跑一次")
    return result


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="界面自查：检查、截图、比对稿子")
    parser.add_argument("--root", default=".")
    parser.add_argument("--global-config", default=str(Path.home() / workspace.DIRECTORY / "config.json"))
    parser.add_argument("--link", required=True)
    parser.add_argument("--page", default="HT")
    parser.add_argument("--dir", help="界面工程目录；只在第一次、还没有 样式-<页>.json 时用")
    parser.add_argument("--seconds", type=int, default=300, help="截图最多等多久")
    try:
        result = run(parser.parse_args(argv))
    except (ux.UxError, workspace.WorkspaceError, OSError, ValueError, KeyError) as error:
        result = {"ok": False, "error": str(error)}
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
