#!/usr/bin/env python3
"""真机测还没提交的互通端界面：把工程里的界面和图拷进 _test，测完只删自己拷的。

    ux_testfiles.py put    --root <项目> --owner <会话或模块名> --dir <互通端工程> [--only 界面名 ...]
    ux_testfiles.py clean  --root <项目> --owner <同一个名字>
    ux_testfiles.py status --root <项目>

拷哪些、谁在用记在工作区 ux-test-files.json。几个会话共用同一个文件时，最后一个用完的才删。
原来就有的（包括手动拷的，列在 already）不覆盖也不删；拷进去后被别人改过的、已经进 SVN 的，清理时留着并说明。
"""
import argparse
import hashlib
import html
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ux_prefab  # noqa: E402
import ux_split as ux  # noqa: E402
import workspace  # noqa: E402

RECORD = "ux-test-files.json"


class Lock:
    """记录文件同时只让一个会话改；占用超过一分钟的当作上次没正常退出。"""

    def __init__(self, path, wait=20):
        self.path, self.wait = Path(f"{path}.lock"), wait

    def __enter__(self):
        end = time.monotonic() + self.wait
        while True:
            try:
                os.close(os.open(self.path, os.O_CREAT | os.O_EXCL))
                return self
            except (FileExistsError, PermissionError):
                try:
                    if time.time() - self.path.stat().st_mtime > 60:
                        self.path.unlink(missing_ok=True)
                        continue
                except OSError:
                    pass
                if time.monotonic() > end:
                    raise ux.UxError(f"别的会话正在拷入或清理，稍后再试（{self.path}）") from None
                time.sleep(0.2)

    def __exit__(self, *_):
        self.path.unlink(missing_ok=True)


def digest(data):
    return hashlib.md5(data).hexdigest()


def wanted(folder, only):
    """要拷的文件：{相对 _test 的路径: 来源}。界面连同引用的子面板，加上工程里自带的图。"""
    files = {p.stem: p for p in folder.glob("*.mhprefab")}
    if not files or not folder.name.startswith("M"):
        raise ux.UxError(f"{folder} 不是互通端界面工程")
    todo, chosen = [], {}
    for name in only or files:
        match = [s for s in files if name in (s, f"{s}.mhprefab") or s.endswith(f"_{name}_UI")]
        if len(match) != 1:
            raise ux.UxError(f"工程里没有界面 {name}" if not match else f"{name} 对应不止一个：{'、'.join(match)}")
        todo += match
    while todo:
        stem = todo.pop()
        if stem not in chosen:
            chosen[stem] = files[stem]
            todo += [Path(n).stem for _, n in ux_prefab.references(ux_prefab.load(files[stem])[0]) if Path(n).stem in files]
    result = {f"ui_ht/{p.name}": p for p in chosen.values()}
    art = folder / "_test_ht"
    result.update({p.relative_to(art).as_posix(): p for p in sorted(art.rglob("*")) if p.is_file()})
    return result


def versioned(test, names):
    """这些文件里已经进 SVN 的；不在库里的 svn 只给警告，不影响其他的。"""
    found = set()
    for start in range(0, len(names), 100):
        done = subprocess.run(["svn", "info", "--non-interactive", "--xml", *(f"{n}@" for n in names[start:start + 100])],
                              cwd=test, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60, check=False)
        found.update(html.unescape(p).replace("\\", "/") for p in re.findall(r'\spath="([^"]+)"', done.stdout.decode("utf-8", "replace")))
    return found


def put(test, record, owner, files):
    copied, kept, shared, already = [], [], [], []
    for name, source in files.items():
        target, data, old = test / name, source.read_bytes(), record["files"].get(name)
        if target.exists():
            now = digest(target.read_bytes())
            if not old or now != old["md5"]:
                if now != digest(data):
                    kept.append(f"{name}：原来就有或被改过，内容和工程不同，没覆盖")
                elif old:
                    old.update(md5=now, owners=sorted({*old["owners"], owner}))
                else:
                    already.append(name)
                continue
            if now != digest(data):
                workspace.atomic_write(target, data)
                copied.append(name)
            elif owner not in old["owners"]:
                shared.append(name)
        else:
            above = target.parent
            while not above.exists():
                record["folders"].append(above.relative_to(test).as_posix())
                above = above.parent
            target.parent.mkdir(parents=True, exist_ok=True)
            workspace.atomic_write(target, data)
            copied.append(name)
        record["files"][name] = {"md5": digest(data), "owners": sorted({*(old["owners"] if old else []), owner})}
    return {"copied": copied, "shared": shared, "already": already, "kept": kept}


def clean(test, record, owner):
    mine = [n for n, one in record["files"].items() if owner in one["owners"]]
    last = [n for n in mine if record["files"][n]["owners"] == [owner]]
    committed = versioned(test, [n for n in last if (test / n).is_file()])
    removed, kept = [], []
    for name in mine:
        one, target = record["files"][name], test / name
        if name not in last:
            one["owners"].remove(owner)
            continue
        if name in committed:
            kept.append(f"{name}：已经进 SVN，没删")
        elif target.is_file() and digest(target.read_bytes()) != one["md5"]:
            kept.append(f"{name}：拷进去后被改过，没删，自己看一下")
        else:
            target.unlink(missing_ok=True)
            removed.append(name)
        del record["files"][name]
    for name in sorted(set(record["folders"]), key=len, reverse=True):
        folder = test / name
        if folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()
        if not folder.exists():
            record["folders"] = [f for f in record["folders"] if f != name]
    return {"removed": removed, "kept": kept, "still_used": len(mine) - len(last)}


def run(args):
    root, personal, _ = workspace.paths(args.root, args.global_config)
    workspace.require_initialized(root)
    test, path = root.parent / "_test", personal / RECORD
    if not test.is_dir():
        raise ux.UxError(f"没有 {test}")
    with Lock(path):
        record = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"files": {}, "folders": []}
        if args.action == "status":
            owners = {}
            for name, one in record["files"].items():
                for owner in one["owners"]:
                    owners.setdefault(owner, []).append(name)
            return {"ok": True, "owners": owners}
        files = wanted(Path(args.dir), args.only) if args.action == "put" else None
        try:
            result = put(test, record, args.owner, files) if files else clean(test, record, args.owner)
        finally:  # 中途失败也记下已经拷的，之后能清掉
            workspace.atomic_write(path, json.dumps(record, ensure_ascii=False, indent=1).encode("utf-8"))
    return {"ok": not result["kept"], **result}


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="真机测试用的互通端界面：拷入 _test、测完清理")
    parser.add_argument("action", choices=("put", "clean", "status"))
    parser.add_argument("--root", default=".")
    parser.add_argument("--global-config", default=str(Path.home() / workspace.DIRECTORY / "config.json"))
    parser.add_argument("--owner", help="谁在用，put 和 clean 写同一个")
    parser.add_argument("--dir", help="互通端工程目录")
    parser.add_argument("--only", nargs="*", default=[], help="只拷这些界面（引用的子面板自动带上），不写就全拷")
    args = parser.parse_args(argv)
    if args.action != "status" and not args.owner or args.action == "put" and not args.dir:
        parser.error("put 要 --owner 和 --dir，clean 要 --owner")
    try:
        result = run(args)
    except (ux.UxError, workspace.WorkspaceError, OSError, ValueError, subprocess.SubprocessError) as error:
        result = {"ok": False, "error": str(error)}
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
