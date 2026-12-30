#!/usr/bin/env python3
"""界面工程提交、关联 SVN 前后的检查。提交本身不在这里做。

    ux_sync.py prepare --root <项目> --dir <界面工程> [--apply]   提交前：该提交哪些文件，关联配置要改什么；--apply 只写配置文件
    ux_sync.py check   --root <项目> --dir <界面工程>             同步后：服务器上项目的 _test 和工程逐个对比
    ux_sync.py update  --root <项目> --dir <界面工程> [--from <版本>]  拉取别人改的界面，对比前后会影响功能的地方：控件的增删、改名、
                                                                 换层级、点击、显隐、状态；代码用到的算问题。给 --from 时不拉取，只和那个版本比

关联靠工程里的 sync_config_for_uistaff.json：_test_svn 填项目 _test 的地址；active_sync_project 为 true 时，提交后系统整个
工程同步一次，做完改回 false；is_auto 为 true 时以后每次提交自动同步。工程自带的图有的不会跟着同步（2026-12-28 实测，没过去的
都和 PC 同名图内容相同），界面引用了、服务器上没有的都写进 custom_sync_tcps。
退出码：0 没有问题；1 有问题或没跑成。
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from xml.etree import ElementTree

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ux_code  # noqa: E402
import ux_editor  # noqa: E402
import ux_prefab  # noqa: E402
import ux_split as ux  # noqa: E402
import workspace  # noqa: E402

CONFIG = "sync_config_for_uistaff.json"
LOCAL = ("autoimage", "png2tcp", "workspace_temp_not_commit.json")  # 编辑器在本机留下的，不提交
DEFAULT = {"_test_svn": [], "active_sync_mhprefab": [], "active_sync_project": False, "active_sync_user": "", "custom_sync_blueprints": [],
           "custom_sync_pngs": [], "custom_sync_tcps": [], "is_auto": True, "is_filter_trunk_res": True, "is_sync_all": True,
           "is_sync_mhprefab_res": True, "is_sync_remove": True, "not_sync_content": [], "notify_popos": [], "py_svn": []}


def svn(*args, cwd=None, timeout=60):
    return subprocess.run(["svn", *args, "--non-interactive"], cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, check=False)


def svn_ok(*args, **options):
    done = svn(*args, **options)
    if done.returncode:
        raise ux.UxError(f"svn {args[0]} 失败：{done.stderr.decode('gbk', 'replace').strip()[:300]}")
    return done.stdout


def test_url(root):
    """项目 _test 的地址，按本机工作副本的写法。"""
    return svn_ok("info", "--show-item", "url", str(root.parent / "_test")).decode().strip()


def config_url(url):
    """关联配置里统一写 svn://，其他部分不变。"""
    return re.sub(r"^https?://", "svn://", url)


def art_root(folder):
    """工程自带图的目录：互通端 _test_ht，PC _test_pc。"""
    return folder / ("_test_ht" if folder.name.startswith("M") else "_test_pc")


def pictures(folder):
    """工程自带的图，分成界面引用的和没引用的，都是 {相对 _test 的路径: 文件}。"""
    root, names = art_root(folder), set()
    for prefab in folder.glob("*.mhprefab"):
        text = json.dumps(json.loads(prefab.read_text(encoding="utf-8-sig")), ensure_ascii=False)
        names.update(n.replace("\\", "/").removeprefix("wzife/").lower() for n in re.findall(r'"([^"]+\.tcp)"', text))
    used, unused = {}, {}
    for path in sorted(root.rglob("*.tcp")):
        name = path.relative_to(root).as_posix()
        (used if name.split("/", 1)[1].lower() in names else unused)[name] = path
    return used, unused


def on_server(url, paths):
    """服务器上这些文件的内容 {路径: 字节}，没有的是 None；查不成就抛出，不当成没有。"""
    def one(path):
        for wait in (1, 3, 0):  # 同时连接太多会被服务器拒绝，等一下再试
            done = svn("cat", f"{url}/{path}@", timeout=40)
            if not done.returncode:
                return done.stdout
            error = done.stderr.decode("gbk", "replace")
            if "E170013" not in error:
                break
            time.sleep(wait)
        if re.search(r"E160013|E195012|W160013|E200009", error) and "E170013" not in error:
            return None
        raise ux.UxError(f"读不到服务器上的 {path}：{error.strip()[:200]}")

    with ThreadPoolExecutor(4) as pool:
        return dict(zip(paths, pool.map(one, paths)))


def changes(folder):
    """工程里要提交的文件、服务器上比本地新的文件。工程目录还没进 SVN 时列出全部文件。"""
    def skip(name):
        return name.split("/")[0] in LOCAL

    everything = sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())
    done = svn("status", "-u", "--xml", ".", cwd=folder)
    text = done.stdout.decode("utf-8", "replace")
    entries = [e for e in ElementTree.fromstring(text).iter("entry")] if "</status>" in text else []
    top = next((e for e in entries if e.get("path") == "."), None)
    if done.returncode or b"W155010" in done.stderr or b"W155007" in done.stderr or top is not None and top.find("wc-status").get("item") == "unversioned":
        if not re.search(rb"W15500[70]|W155010", done.stderr) and top is None:
            raise ux.UxError(f"查不了工程的 SVN 状态：{done.stderr.decode('gbk', 'replace').strip()[:300]}")
        return {n: "新增" for n in everything if not skip(n)}, []
    todo, newer = {}, []
    for entry in entries:
        name, state = entry.get("path").replace("\\", "/"), entry.find("wc-status").get("item")
        if name == "." or skip(name):
            continue
        if entry.find("repos-status") is not None:
            newer.append(name)
        if state in ("unversioned", "added"):
            todo.update({n: "新增" for n in everything if n == name or n.startswith(name + "/")})
        elif state not in ("normal", "none", "external", "ignored"):
            todo[name] = {"modified": "修改", "deleted": "删除", "missing": "本地没了，SVN 里还有", "conflicted": "冲突"}.get(state, state)
    return todo, newer


def settings(folder, url, missing, who, notify):
    """关联配置应有的样子；已有的其他设置都保留。"""
    path = folder / CONFIG
    old = json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else {}
    new = {**DEFAULT, **old}
    linked = url in new["_test_svn"]
    if not linked:
        new["_test_svn"] = [*new["_test_svn"], url]
    listed = new["custom_sync_tcps"]
    extra = [p for p in (f"{art_root(folder).name}/{n}" for n in missing) if not any(p == x or p.startswith(x.rstrip("/") + "/") for x in listed)]
    new["custom_sync_tcps"] = [*listed, *extra]
    new["is_auto"] = True
    if notify and not new["notify_popos"]:
        new["notify_popos"] = [notify]
    if not linked or extra:
        new.update(active_sync_project=True, active_sync_user=who)
    return new, {k: v for k, v in new.items() if old.get(k) != v}


def prepare(folder, url, who, notify, apply, root=None):
    missing = [n for n, data in on_server(url, list(pictures(folder)[0])).items() if data is None]
    link = config_url(url)
    new, changed = settings(folder, link, missing, who, notify)
    problems, notes = [], ux_prefab.linshi_left(sorted(folder.glob("*.mhprefab")), root)
    todo, newer = changes(folder)
    if newer:
        problems.append(f"服务器上有更新，先 svn update 工程目录再继续：{'、'.join(newer)}")
    problems += [f"{n}：{s}，先处理" for n, s in todo.items() if s in ("冲突", "本地没了，SVN 里还有")]
    others = [u for u in new["_test_svn"] if u != link]
    if others:
        problems.append(f"还关联着别的分支，会一起同步过去，确认要不要留：{'、'.join(others)}")
    if not new["notify_popos"]:
        notes.append("没写同步结果通知谁，用 --notify <邮箱> 补上")
    try:
        problems += [f"编辑器里有没保存的改动：{d['path']}" for d in ux_editor.in_folder(ux_editor.documents(), folder) if d.get("is_modified")]
    except (ux.UxError, ValueError) as error:
        notes.append(f"没查编辑器里有没有没保存的改动：{error}")
    if changed and apply and not problems:
        workspace.atomic_write(folder / CONFIG, json.dumps(new, ensure_ascii=False, indent=4).encode("utf-8"))
        todo.setdefault(CONFIG, "修改")
    return {"ok": not problems, "problems": problems, "notes": notes, "config_changes": changed,
            "config_written": bool(changed and apply and not problems), "commit": todo}


def check(folder, url):
    prefabs = {f"{'ui_ht' if folder.name.startswith('M') else 'ui'}/{p.name}": p for p in sorted(folder.glob("*.mhprefab"))}
    if not prefabs:
        raise ux.UxError(f"{folder} 里没有界面")
    used, unused = pictures(folder)
    wanted = {**prefabs, **used}
    server = on_server(url, list(wanted))

    def plain(data, name):
        return data.replace(b"\r\n", b"\n") if name.endswith(".mhprefab") else data

    problems = [f"{n}：没同步过去" if server[n] is None else f"{n}：和工程里的不一样" for n, p in wanted.items()
                if server[n] is None or plain(server[n], n) != plain(p.read_bytes(), n)]
    todo, newer = changes(folder)
    notes = [f"本地工程不是最新，“不一样”可能是这个原因，svn update 工程目录后重查：{'、'.join(newer)}"] if newer else []
    notes += [f"工程里还有 {len(todo)} 个文件没提交：{'、'.join(todo)}"] if todo else []
    if unused:
        notes.append(f"工程自带但界面没引用的图，没查有没有同步；代码要用的自己写进 custom_sync_tcps：{'、'.join(unused)}")
    if any(n.endswith(".tcp：没同步过去") for n in problems):
        notes.append("缺图：prepare --apply 会把它们写进 custom_sync_tcps 并要求再同步一次，提交后等同步完重查")
    return {"ok": not problems, "prefabs": len(prefabs), "pictures": len(wanted) - len(prefabs), "problems": problems, "notes": notes}


# 改了会影响功能的字段：不填和 0 是一回事
WORKING = {"Msg": "点击", "Hided": "隐藏", "RectClickEnable": "整块可点", "RectClickArea": "可点范围", "UIName": "引用的子面板", "CloseBtn": "关闭按钮"}


def working(data):
    """界面里会影响功能的东西：({控件路径: {字段: 值}}, {(控件路径, 状态名): {控件: 是否隐藏}})。路径用代码里的名字。"""
    found, states = {}, {}

    def visit(control, where):
        found[where] = {k: control.get(k) or 0 for k in WORKING}
        for state, parts in (control.get("Status3") or {}).items():
            states[where, state] = {n: v["Hided"] for n, v in parts.items() if isinstance(v, dict) and "Hided" in v}
        for key in control.get("ObjList") or []:
            child = control.get(f"{key}Map")
            if isinstance(child, dict):
                visit(child, where + (ux_code.PREFIX.get(child.get("Type"), "?") + str(child.get("Name")),))
    visit(data["mhxy_data"]["MainMap"], ())
    return found, states


def compare(old, new, codes):
    """两版界面之间影响功能的差异：(代码用到的, 代码没直接用到的)。"""
    return differ(working(old), working(new), codes)


def differ(old, new, codes):
    """同 compare，参数是 working() 的结果。"""
    (a, x), (b, y) = old, new
    problems, notes = [], []

    def used(name):
        return bool(name) and any(re.search(rf"(?<!\w){re.escape(name)}(?!\w)", c) for c in codes)

    def tell(name, text, sure=False):
        (problems if sure or used(name) else notes).append(text)

    def by_state(where):  # 显隐由外层的状态决定的，按各状态的结果比，不看默认值
        return any(where[:len(w)] == w and any(coded(n) == where[len(w):] for n in parts) for (w, s), parts in x.items() if s == "base" and (w, s) in y)

    def hidden(parts, controls, where, name):  # 状态里没写显隐的，看控件自己的
        return bool(parts.get(name, controls.get(where + coded(name), {}).get("Hided")))

    def coded(name):  # 状态里的写法 "Panel|A->Image|B" 换成代码里的名字
        return tuple(ux_code.PREFIX.get(p.partition("|")[0], "?") + p.partition("|")[2] for p in name.split("->"))

    def show(where):
        return ".".join(where) or "最外层"
    gone, come = [w for w in a if w not in b], [w for w in b if w not in a]
    for where in gone:
        if where[:-1] in a and where[:-1] not in b and any(w[-1] == where[-1] for w in come):
            continue  # 跟着上层一起挪的，报上层就够
        moved = next((w for w in come if w[-1] == where[-1]), None)
        tell(where[-1], f"{show(where)} " + (f"挪到了 {show(moved)}" if moved else "没了（删除或改名）"))
    for where in b:
        before = a.get(where) or next((a[w] for w in gone if where and w[-1] == where[-1]), None)
        for field, word in WORKING.items() if before else ():
            if before[field] != b[where][field] and not (field == "Hided" and by_state(where)):
                tell(where[-1] if where else "", f"{show(where)} 的{word}（{field}）从 {before[field]} 变成 {b[where][field]}", sure=not where)  # 最外层没有名字，改了都算
    for (where, state), parts in x.items():
        if where not in b:
            continue
        if (where, state) not in y:
            tell(state, f"{show(where)} 的状态 {state} 没了")
            continue
        now = {**y.get((where, "base"), {}), **y[where, state]}
        was = {**x.get((where, "base"), {}), **parts}
        for name in {**was, **now}:
            before, after = hidden(was, a, where, name), hidden(now, b, where, name)
            if before != after:
                # 默认状态只在代码不切这组状态时才看得到
                still = state == "base" and used(coded(name)[-1]) and not any(used(s) for w, s in y if w == where and s != "base")
                tell("" if state == "base" else state, f"{show(where)} 的状态 {state} 里，{name} 从{'隐藏' if before else '显示'}变成{'隐藏' if after else '显示'}", still)
    return problems, notes


def pull(folder):
    """拉取工程。编辑器里有没保存的改动时不拉：之后一保存就把别人的改动盖掉。"""
    def take():
        done = svn_ok("update", "--accept", "postpone", cwd=folder, timeout=300).decode("gbk", "replace")
        if bad := re.findall(r"(?m)^(?=.{0,3}C)[ A-Z]{4} (.+?)\r?$", done):
            raise ux.UxError(f"拉取后有冲突，先处理再继续：{'、'.join(bad)}")
    opened = ux_editor.in_folder(ux_editor.documents(), folder)
    if unsaved := [Path(d["path"]).name for d in opened if d.get("is_modified")]:
        raise ux.UxError(f"编辑器里有没保存的改动，没拉取，先保存或放弃：{'、'.join(unsaved)}")
    if not opened:
        return take()
    with ux_editor.Session(clean=True) as session:  # 编辑器会弹“文件被外部更改”，不应答就卡住
        take()
        if stuck := ux_editor.reloaded(session, 15)["blocked"]:
            raise ux.UxError(f"已经拉取，但编辑器的弹窗关不掉：{stuck}")


def update(folder, root, since=None):
    prefabs, taken = sorted(folder.glob("*.mhprefab")), []
    if since:
        with ThreadPoolExecutor(8) as pool:
            done = pool.map(lambda p: svn("cat", "-r", since, f"{p.name}@", cwd=folder), prefabs)
        before = {p.name: d.stdout for p, d in zip(prefabs, done) if not d.returncode}
        if not before:
            raise ux.UxError(f"取不到版本 {since} 的界面")
    else:
        todo, taken = changes(folder)
        if both := [n for n in taken if n in todo]:
            raise ux.UxError(f"这些文件本地也改了，没拉取，先提交或说明以谁为准：{'、'.join(both)}")
        before = {p.name: p.read_bytes() for p in prefabs}
        if taken:
            pull(folder)
    problems, notes = [], []
    datas = {p.name: ux_prefab.load(p)[0] for p in sorted(folder.glob("*.mhprefab"))}
    for name, data in before.items():  # 引用关系按拉取前后的都算
        if name not in datas:
            datas[name] = json.loads(data.decode("utf-8-sig"))
    codes = ux_prefab.users(datas, ux_prefab.loaders(root, datas))
    for name, data in before.items():
        path = folder / name
        if not path.is_file():
            problems.append(f"{name}：整个界面没了")
            continue
        now = path.read_bytes()
        if now.replace(b"\r\n", b"\n") == data.replace(b"\r\n", b"\n"):
            continue
        used, other = compare(json.loads(data.decode("utf-8-sig")), datas[name], codes.get(name, []))
        problems += [f"{name}：{t}" for t in used]
        notes += [f"{name}：{t}" for t in other]
    return {"ok": not problems, "updated": taken, "problems": problems, "notes": notes}


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="界面工程提交、关联 SVN 前后的检查")
    parser.add_argument("action", choices=("prepare", "check", "update"))
    parser.add_argument("--from", dest="since", type=int, help="update 时不拉取，只和这个版本比")
    parser.add_argument("--root", default=".")
    parser.add_argument("--dir", required=True, help="界面工程目录（*.nxgui）")
    parser.add_argument("--notify", help="同步结果通知谁（公司邮箱）；配置里已有就不改")
    parser.add_argument("--apply", action="store_true", help="prepare 时把关联配置写进工程；不提交")
    args = parser.parse_args(argv)
    try:
        folder = Path(args.dir).resolve()
        if folder.suffix != ".nxgui" or not folder.is_dir():
            raise ux.UxError(f"{folder} 不是界面工程目录")
        root = Path(args.root).resolve()
        if args.action == "update":
            result = update(folder, root, args.since and str(args.since))
        else:
            url = test_url(root)
            who = f"{os.environ.get('COMPUTERNAME', '')}:{os.environ.get('USERNAME', '')}"
            result = prepare(folder, url, who, args.notify, args.apply, root) if args.action == "prepare" else check(folder, url)
    except (ux.UxError, OSError, ValueError, ElementTree.ParseError, subprocess.SubprocessError) as error:
        result = {"ok": False, "error": str(error)}
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
