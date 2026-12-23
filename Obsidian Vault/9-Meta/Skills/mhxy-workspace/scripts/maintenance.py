#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""核对维护单的目标版本日期与周期分支日期，防止把下周的内容提交到本周分支。

svn_commit.py 在预览和提交前调用；规则见 references/svn-commit.md「核对工单版本与分支」。
"""
from pathlib import Path
import re
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import corp_login  # noqa: E402
import pm_issues  # noqa: E402
import pm_update  # noqa: E402
import workspace  # noqa: E402

CONFIG = Path.home() / ".mhxy-workspace/config.json"
QUERY_TIMEOUT = 15  # 单次请求的超时秒数；查询失败只警告，不让提交长时间等待。
VERSION_DATE = re.compile(r"^\s*(\d{4})-(\d{1,2})-(\d{1,2})\s*维护内容\s*$")
MESSAGE_ISSUE = re.compile(r"^finish #([0-9]+)\s")
FOLLOW_TEST = re.compile(r"^finish #[0-9]+\s+#跟测\s")  # 首个单号是策划单，不代表本次提交的维护周。
UNDATED_TYPES = ("shiwan",)  # 试玩不跟着维护周走，与 svn_update.py 的 NO_ADVANCE_TYPES 一致。


class VersionMismatch(ValueError):
    """工单的维护日期和周期分支日期不一致。"""


def query_target_version(issue_id):
    """登录易协作读取工单的目标版本名；没有目标版本时返回 None。"""
    username, password = corp_login.load_credentials(CONFIG)
    client = pm_issues.Client(QUERY_TIMEOUT)
    client.login(username, password)
    version = pm_update.load_issue(client, int(issue_id)).get("fixed_version")
    return version.get("name") if isinstance(version, dict) else None


def check(url, message, allow_mismatch=False):
    """核对提交说明里的工单版本与分支日期。

    Args:
        url: 工作副本的仓库 URL。
        message: 完整提交说明。
        allow_mismatch: 用户已确认要提交到这个分支时为真，不一致只警告。

    Returns:
        (目标版本名, 警告)。不需要核对或一致时警告为 None；不是周期分支等情况不联网，返回 (None, None)。

    Raises:
        VersionMismatch: 日期不一致且没有放行。
    """
    branch = workspace.PERIODIC_BRANCH.search(url)
    issue = MESSAGE_ISSUE.match(message)
    if not branch or branch[1] in UNDATED_TYPES or not issue or FOLLOW_TEST.match(message):
        return None, None
    try:
        version = query_target_version(issue[1])
    except (corp_login.LoginError, workspace.WorkspaceError) as error:
        return None, f"没能核对 #{issue[1]} 的目标版本，请人工确认分支是否正确：{error}"
    except (AttributeError, KeyError, TypeError, ValueError, OSError):
        return None, f"没能核对 #{issue[1]} 的目标版本，请人工确认分支是否正确：接口数据异常"
    match = VERSION_DATE.match(version or "")
    if not match:
        return version, None
    wanted, actual = (tuple(int(part) for part in parts) for parts in (match.groups(), branch.groups()[1:]))
    if wanted == actual:
        return version, None
    name = "_".join(branch.groups())
    text = f"#{issue[1]} 的目标版本是“{version.strip()}”，当前分支是 {name}，日期不一致"
    if allow_mismatch:
        return version, text + "；已按 --allow-version-mismatch 放行"
    raise VersionMismatch(text + "，可能提交错分支。先切到对应日期的分支；"
                          "确实要提交到当前分支时，由用户确认后加 --allow-version-mismatch")
