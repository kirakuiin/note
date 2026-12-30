"""提测前统一检查界面：提交并同步了没有、本地 _test 新不新、有没有要重验的、验收有没有没过的。由 testreport.py save 调用。"""
import json
from pathlib import Path
import subprocess
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ux_accept as accept  # noqa: E402
import ux_retest  # noqa: E402
import ux_split as ux  # noqa: E402
import ux_sync  # noqa: E402
import workspace  # noqa: E402

BLOCK = ("不通过", "未验")
TELL = ("没验到", "待确认")


def pages(root, issue=None):
    """登记过的页：(要查的, 别的需求的)，每项 (稿子目录, 页, 工程目录, 总单号)。没写 issue 的都要查。"""
    mine, others = [], []
    for path in sorted((Path(root) / workspace.DIRECTORY / "figma").glob("*/样式-*.json")):
        try:
            config = json.loads(path.read_text(encoding="utf-8-sig"))
            folder = config.get("dir")
        except (OSError, ValueError, AttributeError):
            raise ux.UxError(f"{path} 读不出来") from None
        if folder:
            own = str(config.get("issue") or "")
            (others if issue and own and own != str(issue) else mine).append((path.parent, path.stem.removeprefix("样式-"), Path(folder), own))
    return mine, others


def elsewhere(root, issue):
    """只属于别的需求的界面工程。"""
    mine, others = pages(root, issue)
    return {p[2] for p in others} - {p[2] for p in mine}


def stale(folder, local):
    """本地 _test 里没有、或和工程不一样的文件。"""
    ui = "ui_ht" if folder.name.startswith("M") else "ui"
    wanted = {**{f"{ui}/{p.name}": p for p in sorted(folder.glob("*.mhprefab"))}, **ux_sync.pictures(folder)[0]}

    def same(name, one):
        if not (local / name).is_file():
            return False
        a, b = (local / name).read_bytes(), one.read_bytes()
        return a == b or name.endswith(".mhprefab") and a.replace(b"\r\n", b"\n") == b.replace(b"\r\n", b"\n")
    return [n for n, p in wanted.items() if not same(n, p)]


def short(names):
    return "、".join(names[:5]) + (f" 等 {len(names)} 个" if len(names) > 5 else "")


def accepted(folder, page):
    """验收表：(问题, 说明)。"""
    path = folder / f"验收-{page}.json"
    if not path.is_file():
        return [], [f"{page} 页没有验收表，没查验收结论"]
    results = {}
    for item in json.loads(path.read_text(encoding="utf-8-sig")).get("items") or []:
        results.setdefault(accept.standing(item), []).append(item["id"])

    def said(kinds):
        return [f"{page} 验收{k}：{'、'.join(results[k])}" for k in kinds if k in results]
    return said(BLOCK), said(TELL)


def gate(root, folders=(), issue=None):
    """返回 (问题, 说明)；有问题就不能提测。查不了的也算问题。issue 是这次提测的总单号。"""
    root, problems, notes = Path(root).resolve(), [], []
    listed, others = pages(root, issue)
    notes += [f"{page} 页属于总单 {own}，这次没查（{folder.name}）" for _, page, folder, own in others]

    def attempt(what, run):
        try:
            return run()
        except (ux.UxError, OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
            problems.append(f"{what}没查成：{error}")
    for folder in dict.fromkeys([*map(Path, folders), *(p[2] for p in listed)]):
        if not folder.is_dir():
            problems.append(f"界面工程目录不存在：{folder}")
            continue
        if got := attempt(f"{folder.name} 的同步", lambda f=folder: ux_sync.check(f, ux_sync.test_url(root))):
            if got["problems"]:
                problems.append(f"{folder.name} 没同步到 _test：{short(got['problems'])}")
            problems += [f"{folder.name}：{n}" for n in got["notes"] if "没提交" in n]
        if old := attempt(f"{folder.name} 的本地 _test", lambda f=folder: stale(f, root.parent / "_test")):
            problems.append(f"本地 _test 和 {folder.name} 不一样，更新后再进游戏看一遍：{short(old)}")
    for folder, page, *_ in listed:
        if got := attempt(f"{page} 的重验", lambda f=folder, p=page: ux_retest.check(f, p, root, save=False)):
            problems += [f"{page} {t}" for t in ux_retest.told(got)]
            if got["first"]:
                problems.append(f"{page} 没有验收时的界面记录，不知道验收后改没改过：运行 ux_retest.py --page {page} --from <验收时的工程版本>")
            else:
                notes += [f"{page} {n}" for n in got["notes"]]
        if got := attempt(f"{page} 的验收表", lambda f=folder, p=page: accepted(f, p)):
            problems, notes = problems + got[0], notes + got[1]
    return problems, notes
