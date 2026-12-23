#!/usr/bin/env python3
"""资源工作副本 <项目>/../_test 里的 prefab 小改动：路径写法、范围和对照底稿。

改动清单里资源文件写成 ../_test/<ui|ui_ht>/….mhprefab（相对项目根目录），只认这两个目录下的 prefab。
unattended.py、report.py、svn_commit.py 共用；规则见 references/unattended.md「prefab 小改动」。
"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import branch  # noqa: E402

PREFIX = "../_test/"
PREFAB = re.compile(r"(?:ui|ui_ht)/(?:[^/]+/)*[^/]+\.mhprefab")
KIND = "资源目录"
BASE_URL = branch.PERIODIC_RES_ROOT + "/branches/xyq_all_res"  # 全服资源：_test 里没有的 prefab 从这里取最新版
_PERIODIC = "|".join(sorted(name for name in branch.PERIODIC_RESOURCES.values() if name))
RESOURCE_URL = re.compile(rf"/xyq-res/xyq/(?:{_PERIODIC})/?$|/share/patch/branchs/\d{{4}}_dev/[^/]+/_test/?$")


def is_prefab(relative):
    """relative 相对 _test。"""
    return bool(PREFAB.fullmatch(relative)) and ".." not in relative.split("/")


def split(paths):
    """(代码路径, 资源路径)；资源路径去掉 ../_test/ 前缀。不合范围的资源路径抛 ValueError。"""
    code, resource = [], []
    for value in paths:
        path = str(value).replace("\\", "/")
        if not path.startswith(PREFIX):
            code.append(path)
        elif is_prefab(path[len(PREFIX):]):
            resource.append(path[len(PREFIX):])
        else:
            raise ValueError(f"资源只支持 {PREFIX}ui/ 和 {PREFIX}ui_ht/ 下的 .mhprefab：{value}")
    return code, resource


def working_copy(root):
    """项目对应的资源工作副本目录；不是独立工作副本时返回 None。"""
    path = Path(root).resolve().parent / "_test"
    return path if (path / ".svn").is_dir() else None
