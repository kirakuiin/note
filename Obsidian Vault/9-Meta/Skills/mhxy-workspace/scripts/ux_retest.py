#!/usr/bin/env python3
"""界面改了以后，哪些已经通过的验收条目要重验。只读 prefab，不开客户端，十秒左右。

条目第一次通过时，记下它那个画板对应的界面当时的功能设置（控件的增删、改名、层级、点击、显隐、状态），存在 验收界面-<页>.json；
之后代码用到的有变化，就列出这个画板的条目。只挪位置、换图不算，那些由样式比对管。ux_verify.py 和 ux_accept.py build 会自动查。

  ux_retest.py --root <项目> --link <链接> --page HT                      列出要重验的
  ux_retest.py ... --from <版本>       以前就验收过、没有记录的：拿界面工程的这个 SVN 版本当验收时的界面
  ux_retest.py ... --done HA01 HA03    这些已经在现在的界面上重验通过；重验没过的不用写，直接把条目结论改成“不通过”
退出码：0 没有要重验的；1 有，或没跑成。
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import re
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ux_prefab  # noqa: E402
import ux_split as ux  # noqa: E402
import ux_sync  # noqa: E402
import workspace  # noqa: E402

PASSED = ("通过", "通过（模拟数据）", "已修复")


def short(name):
    return re.sub(r"^M?\d*[^_]*_|_UI$", "", Path(name).stem)


def snapshot(data):
    """功能设置写成能存 JSON 的样子，只留不是 0 的。"""
    controls, states = ux_sync.working(data)
    return {"controls": {"/".join(w): {k: v for k, v in fields.items() if v} for w, fields in controls.items()},
            "states": [["/".join(w), state, parts] for (w, state), parts in states.items()]}


def restore(kept):
    def path(text):
        return tuple(text.split("/")) if text else ()
    return ({path(w): {k: fields.get(k, 0) for k in ux_sync.WORKING} for w, fields in kept["controls"].items()},
            {(path(w), state): parts for w, state, parts in kept["states"]})


def called(text):
    """组合-<页>.json 里界面可以写短名或文件名，统一成短名。"""
    return short(text) if re.match(r"M?\d", text) or text.endswith(".mhprefab") else text


def related(pairs, layout, references):
    """{画板: 用到的界面短名}：拼在窗口里的、界面里引用的子面板都算。"""
    result = {}
    for pair in pairs:
        name = pair.get("ui") or short(pair.get("prefab", ""))
        job = layout.get(name) or {}
        todo, own = [called(u) for u in (job.get("ui", name), *(m["ui"] for m in job.get("mount", [])))], result.setdefault(pair["board"], set())
        while todo:
            one = todo.pop()
            if one not in own:
                own.add(one)
                todo += references.get(one, ())
    return result


def changed(items, boards, record, now, codes, done=()):
    """对比并更新 record，返回 (要重验的 {条目: [原因]}, 代码没直接用到的改动, 通过以后才登记的界面)。

    record 是 {"items": {条目: {界面: 摘要}}, "kept": {摘要: 功能设置}}；now 是 {界面: 功能设置}；codes 是 {界面: [用到它的代码]}。
    """
    marks = {name: hashlib.sha256(json.dumps(one, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16] for name, one in now.items()}
    old, kept, again, notes, seen = record.get("items", {}), record.get("kept", {}), {}, [], {}
    fresh, late = {}, {}
    for item in items:
        number = item["id"]
        if item.get("result") not in PASSED:
            continue
        if number not in old or number in done:
            fresh[number] = {name: marks[name] for name in sorted(boards.get(item["board"], ())) if name in marks}
            continue
        more = {name: marks[name] for name in sorted(boards.get(item["board"], ())) if name in marks and name not in old[number]}
        fresh[number] = {**old[number], **more}  # 通过以后才登记的界面，从现在的样子开始跟踪
        for name in more:
            late.setdefault(name, []).append(number)
        for name, mark in old[number].items():
            if mark == marks.get(name):
                continue
            if (name, mark) not in seen:
                seen[name, mark] = ux_sync.differ(restore(kept[mark]), restore(now[name]), codes.get(name, [])) if name in now else (["整个界面没了"], [])
            used, other = seen[name, mark]
            again.setdefault(number, []).extend(f"{name}：{t}" for t in used)
            notes += [f"{name}：{t}" for t in other]
    record["items"] = fresh
    kept = {**kept, **{marks[name]: now[name] for name in now}}
    record["kept"] = {mark: kept[mark] for marks_ in fresh.values() for mark in marks_.values()}
    return {k: v for k, v in again.items() if v}, list(dict.fromkeys(notes)), late


def at_revision(folder, revision):
    files = sorted(folder.glob("*.mhprefab"))
    with ThreadPoolExecutor(8) as pool:
        done = list(pool.map(lambda f: ux_sync.svn("cat", "-r", str(revision), f"{f.name}@", cwd=folder), files))
    found = {short(f.name): snapshot(json.loads(d.stdout.decode("utf-8-sig"))) for f, d in zip(files, done) if not d.returncode}
    if not found:
        raise ux.UxError(f"取不到界面工程的版本 {revision}")
    return found


def check(folder, page, root, since=None, done=(), save=True):
    """folder 是工作区 figma/<稿子>/。还没验收、没登记界面的返回空结果。save=False 只查不记。"""
    def read(name):
        path = folder / f"{name}-{page}.json"
        return json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else {}
    items, config = read("验收").get("items") or [], read("样式")
    result = {"retest": {}, "why": {}, "notes": [], "first": False}
    if not config.get("dir") or not any(i.get("result") in PASSED for i in items):
        if since or done:
            raise ux.UxError(f"样式-{page}.json 没写 dir，或还没有通过的条目")
        return result
    if unknown := set(done) - {i["id"] for i in items if i.get("result") in PASSED}:
        raise ux.UxError(f"--done 只能写已通过的条目：{'、'.join(sorted(unknown))}")
    project = Path(config["dir"])
    files = {short(f.name): f for f in sorted(project.glob("*.mhprefab"))}
    if not files:
        raise ux.UxError(f"{project} 里没有界面")
    loaded = {name: ux_prefab.load(f)[0] for name, f in files.items()}
    boards = related(config.get("pairs") or [], read("组合"), {n: [short(r) for _, r in ux_prefab.references(d)] for n, d in loaded.items()})
    now, record = {n: snapshot(d) for n, d in loaded.items()}, read("验收界面")
    if since:
        record = {}
        changed(items, boards, record, at_revision(project, since), {})
    elif not record:
        result["first"] = True
        result["notes"].append("第一次记录：以现在的界面当验收时的界面。验收之后界面改过的，用 ux_retest.py --from <验收时的版本> 重新记")
    mounts = [(files[p].name, files[c].name) for job in read("组合").values() if (p := called(job.get("ui", ""))) in files
              for m in job.get("mount", []) if (c := called(m["ui"])) in files]
    codes = ux_prefab.users({files[n].name: d for n, d in loaded.items()}, ux_prefab.loaders(root, [f.name for f in files.values()]), mounts)
    codes = {n: codes.get(f.name, []) for n, f in files.items()}
    before = json.dumps(record, sort_keys=True)
    again, notes, late = changed(items, boards, record, now, codes, done)
    if save and (since or json.dumps(record, sort_keys=True) != before):
        workspace.atomic_write(folder / f"验收界面-{page}.json", json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    titles = {i["id"]: i["title"] for i in items}
    for number, why in again.items():
        result["retest"][number] = titles[number]
        for one in dict.fromkeys(why):
            result["why"].setdefault(one, []).append(number)
    result["notes"] += [f"代码没直接用到，没要求重验：{n}" for n in notes]
    result["notes"] += [f"{'、'.join(numbers)} 通过以后才登记 {name}，从现在的样子开始跟踪；登记之前改过的查不到" for name, numbers in late.items()]
    if loose := sorted({i["board"] for i in items if i.get("result") in PASSED} - {b for b, names in boards.items() if names & files.keys()}):
        result["notes"].append(f"这些画板在 样式-{page}.json 的 pairs 里没有对应界面，界面改了不会提醒重验：{'、'.join(loose)}")
    return result


def told(result):
    """给自查用的一句话；没有要重验的返回空列表。"""
    if not result["retest"]:
        return []
    return [f"界面改过，{len(result['retest'])} 条已通过的验收要重验：{'、'.join(result['retest'])}。"
            f"改动：{'；'.join(result['why'])}。重验通过后运行 ux_retest.py --done <条目>"]


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="界面改了以后，哪些验收条目要重验")
    parser.add_argument("--root", default=".")
    parser.add_argument("--global-config", default=str(Path.home() / workspace.DIRECTORY / "config.json"))
    parser.add_argument("--link", required=True)
    parser.add_argument("--page", default="PC")
    parser.add_argument("--from", dest="since", type=int, help="界面工程的 SVN 版本，当作验收时的界面")
    parser.add_argument("--done", nargs="+", default=[], help="已经在现在的界面上重验通过的条目")
    args = parser.parse_args(argv)
    try:
        key, _ = ux.parse_link(args.link)
        root, personal, _ = workspace.paths(args.root, args.global_config)
        workspace.require_initialized(root)
        result = check(personal / "figma" / key, args.page.strip().upper(), root, args.since, args.done)
        result = {"ok": not result["retest"], **result}
    except (ux.UxError, workspace.WorkspaceError, OSError, ValueError, KeyError) as error:
        result = {"ok": False, "error": str(error)}
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
