#!/usr/bin/env python3
"""自动启动并登录调试客户端，返回新设备的 devid（见 references/game-debugging.md「选择设备」）。

子命令：
  install    在管理员终端运行一次：把启动器复制到受保护目录，注册以最高权限运行的计划任务。可重复执行。
  uninstall  在管理员终端运行：删除计划任务和启动器。
  doctor     普通权限：检查部署和配置，列出缺什么、怎么补。
  launch     普通权限：确认客户端目录的类型（update.ini）与 --platform 一致；查本机在线设备占用的账号，
             选账号池中第一个空闲账号，触发计划任务启动客户端，
             等新设备登录上线后返回 devid。全机一次只启动一台，同时来的排队；账号都被占用时等别的测试释放。
  select     普通权限：为当前工作区确定指定类型（PC／互通）的测试设备。在线设备中选第一台类型相符、
             加载当前工作区源码、没有设备锁的；没有就 launch 一台。不需要用户确认。
  close      普通权限：关闭登记过的（本脚本启动的）客户端：--mine 为当前工作区、当前发起方的全部，
             或 --devid／--pid 指定一台。有设备锁的不关。
  reap       普通权限：空闲兜底，关闭登记中空闲超过阈值（client_idle_minutes，默认 30 分钟）且没有设备锁的
             客户端。select／launch 开始前自动运行一次。

launch 启动的客户端登记在 %LOCALAPPDATA%/mhxy-cli-testing/clients（client_registry.py）；未登记的客户端
（用户自己开的、别的工具开的）close／reap 一律不动。

客户端以管理员身份运行，agent 的普通权限进程直接启动会弹 UAC；计划任务由用户安装一次，之后
触发不再弹窗。账号密码只在用户级配置（workspace.py login-account 维护），不出现在输出和请求文件中。
"""
import argparse
import base64
import configparser
import contextlib
import ctypes
import hashlib
import json
import msvcrt
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import urllib.request
import uuid

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / "game-debugging"))
import workspace  # noqa: E402
import mcp_http  # noqa: E402
import client_registry as registry  # noqa: E402

TASK = "mhxy-client-launch"
TASK_SCRIPT = "client_launch_task.py"
INSTALL_DIR = Path(os.environ.get("ProgramData", r"C:\ProgramData")) / TASK
STATE_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / TASK
SERVER_LIST = "http://mhxy.update.inner.netease.com/serverlist/serverlist.txt"
MOCK_PREFIX = "模拟"
MOCK_FIELD = "刘强98服"  # 模拟服所在大区
MORE_SERVER = "more_server"  # 客户端按名字在内服服务器列表中查找
SERVER_INI = Path("common") / "server.ini"  # 客户端选服界面的大区和服务器，xlogin/serverlist.py 下载写入
EXE = "mhmain.exe"
PROBE_TIMEOUT = 20  # 秒；单次 MCP 调用
NO_DEVICE = "未找到任何在线设备"  # get_devices_by_ip 在本机没有设备时的报错文本
# 本机只有不允许调试连接的客户端（如用户自己玩的外服端：非内测服且未配置 allow_game_mcp=1）时的报错文本。
# 这些客户端测试用不了，也不占用内服测试账号，按没有可用设备处理，不挡住选设备和自动启动。
NO_USABLE_DEVICE = "均不满足初始化条件"
# 读设备当前登录的账号、加载的脚本位置（mainmenu 是登录流程必然加载的模块）和客户端类型
DEVICE_PROBE = ('(lambda s: {"account": getattr(s.modules.get("loginenter"), "Account", None), '
                '"source": getattr(s.modules.get("mainmenu"), "__file__", None), '
                '"platform": getattr(s.modules.get("C_app") or __import__("C_app"), "get_platform", lambda: None)()'
                '})(__import__("sys"))')
PLATFORMS = {"win32": "pc", "mobile": "ht"}  # C_app.get_platform() 的返回值 → --platform
PLATFORM_NAMES = {"pc": "PC", "ht": "互通"}
LOCKS = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / ".cache"))) / "mhxy-cli-testing/locks"
IDLE_MINUTES = 30  # client_idle_minutes 未配置时的空闲阈值
LAUNCH_WAIT = 1800  # 秒；排队等别的工作区启动完客户端的上限（一次启动最多约 5 分钟）
ACCOUNT_WAIT = 2400  # 秒；账号都被占用时等释放的上限，比默认空闲阈值长，崩溃会话留下的客户端能等到被兜底关掉
ACCOUNT_POLL = 20  # 秒；等账号时多久看一次
QUIT_WAIT = 30  # 秒；让客户端自己退出后等待进程结束
OWNER_ENV = "MHXY_CLIENT_OWNER"  # 发起方（如 popo-agent-service 的 issue:<工单号>）
# 在客户端进程内先核对进程号再退出：devid 可能在重启后被另一台客户端沿用
QUIT_CODE = ('(lambda o, a: (a.quit_game(1), "quit")[1] if o.getpid() == {pid} else "pid_mismatch")'
             '(__import__("os"), __import__("C_app"))')

# 失败码 → 怎么处理，随报错一起输出（advice）。都不要重试或换方式启动
RUN_DOCTOR = "运行 doctor，把其中的 fix 交给用户（install 和录入密码要用户在管理员终端或交互终端执行）"
ADVICE = {
    "launch_busy": "报告用户",
    "all_occupied": "报告各账号所在设备（occupied），请用户关掉一个或添加账号",
    "platform_mismatch": "报告用户；把目录同步回要求的版本要用户确认（目录里放了指向 xyq_ht 的 cloud_inner.json 再同步，"
                         "就会变成互通版）",
    "platform_unknown": "请用户检查该目录是否完整同步",
    "bad_workspace": "告诉用户，由用户决定怎么调整；_test/mhimage.wdf 不要自行移走或删除",
    "server_invalid": "向用户问具体编号，不要替用户编",
    "server_ambiguous": "把 candidates 给用户选",
    "server_not_found": "向用户问完整的服务器名",
    "need_accounts": RUN_DOCTOR, "task_failed": RUN_DOCTOR, "task_no_result": RUN_DOCTOR, "launcher_error": RUN_DOCTOR,
    "device_timeout": "按 diagnosis 处理；为空时看日志，查不出就报告用户。收集完日志再 close --pid，报告里写进程号和日志位置",
}
# 登录失败时日志里的特征 → (原因, 处理)
LOGIN_FAILURES = (
    (("CDlgError:服务器信息不正确",), "login_server 不是真实的服务器名", "问用户具体服务器名，重设 login_server"),
    (("S_LOGIN_ERROR 9", "CDlgError:版本号不匹配"), "客户端版本与服务器不符，且没打开跳过版本检查",
     "见 game-debugging.md「自动启动客户端」的跳过版本检查"),
    (("S_MOBILE_ERROR:105",), "未查清；可能是账号在该服务器上没有角色",
     "问用户该服务器上哪个账号有角色，或换用已能登录的服务器"),
)


class LaunchError(Exception):
    def __init__(self, message, code="error", **detail):
        super().__init__(message)
        self.code = code
        self.detail = detail


# ---------- 纯逻辑（单元测试覆盖） ----------

def normalize_account(account):
    """客户端登录时可能省略 @163.com，比较前统一补全并转小写。"""
    if not isinstance(account, str) or not account.strip():
        return None
    account = account.strip().lower()
    return account if "@" in account else account + "@163.com"


def choose_account(pool, occupied):
    """按账号池顺序返回第一个未被占用的账号；都被占用时返回 None。"""
    for item in pool:
        if normalize_account(item["account"]) not in occupied:
            return item["account"]
    return None


def loads_workspace(source, root):
    """设备加载的脚本（mainmenu.__file__）是否在项目根目录下；客户端返回的路径大小写和分隔符不统一。"""
    if not isinstance(source, str) or not source:
        return False
    prefix = Path(root).resolve().as_posix().lower().rstrip("/") + "/"
    return source.replace("\\", "/").lower().startswith(prefix)


def lock_file(devid):
    """codex_cli.py 的全机设备锁文件（与 codex_cli.acquire_lock 同一规则）。"""
    return LOCKS / (hashlib.sha256(devid.encode()).hexdigest() + ".json")


def locked(devid):
    """设备是否有 codex_cli.py 的全机设备锁（正在测试或待恢复）；已退出的 close 进程残留的锁不算。"""
    path = lock_file(devid)
    return path.exists() and not registry.stale_close_lock(path)


def hold_lock(entry):
    """关闭期间占用这台设备的设备锁，与 codex_cli 加锁互斥：返回锁文件；已有锁返回 None。

    锁内容记下本进程（见 client_registry.close_lock_body），本进程被杀后残留的锁可被回收。
    """
    path = lock_file(entry["devid"])
    path.parent.mkdir(parents=True, exist_ok=True)
    body = registry.close_lock_body(entry["devid"], entry["pid"])
    for _ in range(2):
        try:
            with path.open("x", encoding="utf-8") as handle:
                json.dump(body, handle, ensure_ascii=False)
            return path
        except FileExistsError:
            if not registry.reclaim_close_lock(path):
                return None
    return None


def resolve_owner(owner=None):
    """发起方：参数优先，其次环境变量 MHXY_CLIENT_OWNER；都没有为 None。"""
    owner = owner if owner is not None else os.environ.get(OWNER_ENV)
    return (owner.strip() or None) if isinstance(owner, str) else None


def idle_limit(config, override=None):
    """空闲阈值（分钟）：--idle-minutes 优先，其次配置 client_idle_minutes，默认 30。"""
    value = override if override is not None else (config or {}).get("client_idle_minutes")
    if value is None:
        return IDLE_MINUTES
    try:
        value = int(value)
    except (TypeError, ValueError):
        raise LaunchError(f"client_idle_minutes 必须是整数分钟：{value}", "bad_config") from None
    if value < 0:
        raise LaunchError(f"client_idle_minutes 不能为负：{value}", "bad_config")
    return value


def mine(entry, root, owner):
    """--mine：同一工作区、同一发起方（都为空也算相同）。"""
    return registry.same_root(entry.get("root"), str(root)) and (entry.get("owner") or None) == owner


def parse_server_ini(text):
    """解析客户端 common/server.ini，返回 {大区名: [服务器名, ...]}。

    大区行为“-<大区id> <x> <y> <大区名>”，服务器行以所属大区 id 开头：“<大区id> <x> <y> <服务器名> <ip> ...”。
    """
    fields, servers = {}, {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        if parts[0].startswith("-") and parts[0][1:].isdigit():
            fields[parts[0][1:]] = " ".join(parts[3:])
        elif parts[0].isdigit():
            servers.setdefault(parts[0], []).append(parts[3])
    areas = {}
    for field_id, field in fields.items():
        areas.setdefault(field, []).extend(servers.get(field_id, []))
    return areas


def resolve_field_server(name, areas):
    """按“大区名-服务器名”在 server.ini 的大区（areas）中精确匹配，返回所有候选 [(大区名, 服务器名), ...]。

    大区名本身可能含“-”，所以按已知大区名前缀切分；多个大区都能切出存在的服务器时有多个候选。
    """
    return sorted({(field, name[len(field) + 1:]) for field, servers in areas.items()
                   if name.startswith(field + "-") and name[len(field) + 1:] in servers})


def resolve_server(name, names, areas=None):
    """把用户说的服务器名解析成 (svrfield, svrname)。

    模拟服在大区 刘强98服；其他服务器先按内服服务器列表（names）精确匹配，再按客户端 server.ini 的
    “大区名-服务器名”（areas，见 parse_server_ini）精确匹配，都匹配不到再在 names 中做不区分大小写的
    子串匹配。只有唯一候选才采用。

    Raises:
        LaunchError: 找不到或有多个候选（detail 带 candidates）。
    """
    name = name.strip()
    if name.startswith(MOCK_PREFIX):
        # 模拟服必须带编号（如 模拟15）；“模拟服”是类别不是服务器名，登录时只会报“服务器信息不正确”。
        if not name[len(MOCK_PREFIX):].isdigit():
            raise LaunchError(f"“{name}”不是具体的模拟服名，请写成 模拟<编号>（如 模拟15）", "server_invalid")
        return MOCK_FIELD, name
    if name in names:
        return MORE_SERVER, name
    matches = resolve_field_server(name, areas or {})
    if len(matches) == 1:
        return matches[0]
    if matches:
        raise LaunchError(f"服务器名“{name}”在 server.ini 中有多个大区候选", "server_ambiguous",
                          candidates=[f"{field}/{server}" for field, server in matches])
    candidates = [item for item in names if name.lower() in item.lower()]
    if len(candidates) == 1:
        return MORE_SERVER, candidates[0]
    if candidates:
        raise LaunchError(f"服务器名“{name}”有多个候选，请指定完整名称", "server_ambiguous",
                          candidates=candidates[:20])
    raise LaunchError(f"内服服务器列表和客户端 server.ini 的“大区名-服务器名”中都找不到“{name}”", "server_not_found")


def workspace_dir(root):
    """客户端 workspace 是项目根（mhimage）的上一级，其中的 mhimage/、_test/ 优先于客户端目录。"""
    root = Path(root).resolve()
    if root.name.lower() != "mhimage":
        raise LaunchError(f"项目根目录应名为 mhimage，才能把上一级作为 workspace：{root}", "bad_workspace")
    if (root.parent / "_test" / "mhimage.wdf").exists():
        raise LaunchError(f"{root.parent / '_test' / 'mhimage.wdf'} 存在，会让客户端不加载脚本源码", "bad_workspace")
    return root.parent.as_posix()


def client_platform(client_dir):
    """按客户端目录 update.ini 的 [Setting] 判断类型：Platform = HT 为 ht，Arch = X64／X86 为 pc。

    类型由目录当前同步的版本决定，与 xy1.ini、分辨率无关。读不到或判断不了返回 None。只读，不修改 ini。
    """
    try:
        raw = (Path(client_dir) / "update.ini").read_bytes()
    except OSError:
        return None
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    try:
        parser.read_string(raw.decode("gbk", errors="replace"))  # 其他段可能有 GBK 中文
    except configparser.Error:
        return None
    if not parser.has_section("Setting"):
        return None
    setting = parser["Setting"]
    if setting.get("Platform", "").strip().upper() == "HT":
        return "ht"
    if setting.get("Arch", "").strip().upper() in ("X64", "X86"):
        return "pc"
    return None


def diagnose_login(client, pid):
    """登录超时后查原因：日志里的已知报错，以及 xy1.ini 是否勾选了“新登录启动”。只读。"""
    found = []
    try:
        log = (Path(client) / "Log" / f"log_{pid}.txt").read_bytes()
    except OSError:
        log = b""
    for marks, reason, fix in LOGIN_FAILURES:
        hits = [mark for mark in marks if mark.encode("utf-8") in log or mark.encode("gbk") in log]
        if hits:
            found.append({"found": hits, "reason": reason, "fix": fix})
    try:
        ini = (Path(client) / "xy1.ini").read_bytes().decode("gbk", errors="replace")
    except OSError:
        ini = ""
    section = None
    for line in ini.splitlines():
        line = line.strip()
        if line.startswith("["):
            section = line.lower()
        key, _, value = line.partition("=")
        if section == "[setting]" and key.strip().lower() == "loginseq" and value.strip() != "2":
            found.append({"found": [line], "reason": "客户端勾选了“新登录启动”，自动登录只走老登录流程",
                          "fix": "请用户在登录界面取消勾选"})
    return found


def check_client_platform(client, platform):
    """客户端目录的类型必须与要求的 platform 一致，否则抛 LaunchError。"""
    detected = client_platform(client)
    if detected is None:
        raise LaunchError(f"无法从 {Path(client) / 'update.ini'} 的 [Setting] 判断客户端类型"
                          "（PC 有 Arch = X64／X86，互通有 Platform = HT）", "platform_unknown", client_dir=str(client))
    if detected != platform:
        raise LaunchError(f"{client} 当前是{PLATFORM_NAMES[detected]}客户端，与要求的 {platform} 不符：报告用户，"
                          "不要改 ini 硬切", "platform_mismatch", client_dir=str(client), expected=platform,
                          detected=detected)
    return detected


def task_arguments(script, config, allowed):
    """计划任务的参数：启动器、请求文件、用户级配置和允许启动的客户端目录。"""
    parts = ["-X", "utf8", str(script), "--request", str(STATE_DIR / "request.json"), "--config", str(config)]
    for item in allowed:
        parts += ["--allow", str(item)]
    return subprocess.list2cmdline(parts)


# ---------- 外部交互 ----------

def mcp(name, arguments, timeout=PROBE_TIMEOUT):
    """调用 mh-game-mcp 工具，返回解析后的业务载荷。"""
    try:
        return mcp_http.call(name, arguments, timeout=timeout)
    except mcp_http.McpError as error:
        raise LaunchError(str(error), "mcp_error") from None


def list_devices():
    try:
        value = mcp("get_devices_by_ip", {"ip": ""})
    except LaunchError as error:
        # 没有在线设备、或在线的都不允许调试连接时，工具报错而不是返回空列表
        if NO_DEVICE in str(error) or NO_USABLE_DEVICE in str(error):
            return []
        raise
    devices = value.get("result", value) if isinstance(value, dict) else value
    if not isinstance(devices, list):
        raise LaunchError(f"设备列表无法识别：{value}", "mcp_error")
    return [item for item in devices if isinstance(item, dict) and item.get("devid")]


def device_info(devid):
    """读取设备当前登录的账号（未登录为 None）、加载的脚本路径和类型（pc／ht，无法识别为 None）。

    读取失败抛 LaunchError。
    """
    value = mcp("execute_code", {"devid": devid, "code": DEVICE_PROBE, "need_loginfo": False})
    value = value.get("result", value) if isinstance(value, dict) and "ret" not in value else value
    if not isinstance(value, dict) or value.get("error") or not isinstance(value.get("ret"), dict):
        raise LaunchError(f"读取 {devid} 的状态失败：{value}", "mcp_error")
    ret = value["ret"]
    return {"account": normalize_account(ret.get("account")), "source": ret.get("source"),
            "platform": PLATFORMS.get(ret.get("platform"))}


def device_account(devid):
    return device_info(devid)["account"]


def scan_accounts():
    """返回 (设备列表, {账号: devid}, [无法读取账号的 devid])。"""
    devices, occupied, unknown = list_devices(), {}, []
    for device in devices:
        try:
            account = device_account(device["devid"])
        except (LaunchError, OSError) as error:
            unknown.append({"devid": device["devid"], "name": device.get("name"), "reason": str(error)[:200]})
            continue
        if account:
            occupied[account] = device["devid"]
    return devices, occupied, unknown


def server_areas(config, platform="pc"):
    """读取客户端目录下的 common/server.ini（GB18030），优先 platform 对应的目录；都读不到返回 {}。"""
    keys = [f"{platform}_client_dir"] + [f"{item}_client_dir" for item in PLATFORM_NAMES if item != platform]
    for key in keys:
        if not config.get(key):
            continue
        try:
            raw = (Path(config[key]) / SERVER_INI).read_bytes()
        except OSError:
            continue
        areas = parse_server_ini(raw.decode("gb18030", errors="replace"))
        if areas:
            return areas
    return {}


# 未配置 login_server 时按分支给的默认服务器：外测（test_ 周期分支）对应模拟15，trunk 对应模拟14。
# 用户说明的服务器（--server）和工作区配置 login_server 都优先于这里。
DEFAULT_SERVER_TEST = "模拟15"
DEFAULT_SERVER_TRUNK = "模拟14"


def default_server(root):
    """按工作副本分支返回默认服务器名；svn 不可用或不是 trunk、外测分支时返回 None。"""
    branch = workspace.svn_branch(root)
    if not branch:
        return None
    if branch["kind"] == "trunk":
        return DEFAULT_SERVER_TRUNK
    if branch["kind"] == "周期分支" and branch["name"].startswith("test_"):
        return DEFAULT_SERVER_TEST
    return None


def resolve_server_name(root, config, server=None):
    """返回 (服务器名, 来源)：--server > 工作区配置 login_server > 分支默认；都没有时为 (None, None)。"""
    if server:
        return server, "cli"
    if config.get("login_server"):
        return config["login_server"], "config"
    default = default_server(root)
    if default:
        return default, "branch_default"
    return None, None


def lookup_server(name, config, platform="pc"):
    """解析服务器名；模拟服不访问内服服务器列表和 server.ini。"""
    if name.strip().startswith(MOCK_PREFIX):
        return resolve_server(name, [])
    return resolve_server(name, server_names(), server_areas(config, platform))


def server_names():
    with urllib.request.urlopen(SERVER_LIST, timeout=15) as response:
        data = json.loads(response.read())
    return [item["cluster_name"] for item in data if isinstance(item, dict) and item.get("cluster_name")]


def powershell(script):
    """以 -EncodedCommand 运行 PowerShell，避免中文路径和引号转义问题。"""
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    completed = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                "-EncodedCommand", encoded], capture_output=True, timeout=60)
    decode = workspace.decode_output
    return completed.returncode, decode(completed.stdout).strip(), decode(completed.stderr).strip()


def ps_quote(value):
    return "'" + str(value).replace("'", "''") + "'"


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def query_task():
    """返回计划任务的 {execute, arguments, run_level, user}；不存在时返回 None。"""
    code, out, _ = powershell(
        f"$t = Get-ScheduledTask -TaskName {ps_quote(TASK)} -ErrorAction SilentlyContinue; "
        "if ($t) { [pscustomobject]@{execute=$t.Actions[0].Execute; arguments=$t.Actions[0].Arguments; "
        "run_level=[string]$t.Principal.RunLevel; user=$t.Principal.UserId} | ConvertTo-Json -Compress }")
    if code or not out:
        return None
    try:
        return json.loads(out)
    except ValueError:
        return None


def python_for_task():
    """计划任务用无控制台窗口的 pythonw.exe（与当前解释器同目录），没有时退回当前解释器。"""
    current = Path(sys.executable)
    windowless = current.with_name("pythonw.exe")
    return windowless if windowless.is_file() else current


def client_dirs(config):
    return [Path(config[key]) for key in ("pc_client_dir", "ht_client_dir")
            if config.get(key) and Path(config[key]).is_dir()]


# ---------- 子命令 ----------

def install(global_config, user=None):
    """全机安装一次，与工作区无关：只按用户级配置登记允许启动的客户端目录。"""
    if not is_admin():
        raise LaunchError("install 需要在管理员 PowerShell 中运行", "need_admin")
    path = workspace.absolute(global_config)
    raw = workspace.read_bytes(path)
    if raw is None:
        raise LaunchError(f"找不到用户级配置：{path}", "need_config")
    allowed = client_dirs(workspace.parse_json(raw, path))
    if not allowed:
        raise LaunchError("用户级配置里没有可用的 pc_client_dir／ht_client_dir", "need_config")
    workspace.no_links(INSTALL_DIR)
    INSTALL_DIR.mkdir(parents=True, exist_ok=True)
    target = INSTALL_DIR / TASK_SCRIPT
    shutil.copyfile(SCRIPTS / TASK_SCRIPT, target)
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    user = user or f"{os.environ.get('USERDOMAIN', '')}\\{os.environ.get('USERNAME', '')}".lstrip("\\")
    arguments = task_arguments(target, workspace.absolute(global_config), allowed)
    code, _, err = powershell(
        f"$a = New-ScheduledTaskAction -Execute {ps_quote(python_for_task())} -Argument {ps_quote(arguments)} "
        f"-WorkingDirectory {ps_quote(INSTALL_DIR)}; "
        f"$p = New-ScheduledTaskPrincipal -UserId {ps_quote(user)} -LogonType Interactive -RunLevel Highest; "
        "$s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries "
        "-ExecutionTimeLimit (New-TimeSpan -Minutes 5) -MultipleInstances IgnoreNew; "
        f"Register-ScheduledTask -TaskName {ps_quote(TASK)} -Action $a -Principal $p -Settings $s -Force | Out-Null")
    if code:
        raise LaunchError(f"注册计划任务失败：{err}", "install_failed")
    return {"action": "install", "task": TASK, "user": user, "launcher": str(target),
            "allowed_client_dirs": [str(item) for item in allowed],
            "note": "客户端目录或用户级配置路径变化、skill 更新启动器后，重新运行 install"}


def uninstall():
    if not is_admin():
        raise LaunchError("uninstall 需要在管理员 PowerShell 中运行", "need_admin")
    code, _, err = powershell(f"Unregister-ScheduledTask -TaskName {ps_quote(TASK)} -Confirm:$false "
                              "-ErrorAction SilentlyContinue")
    target = INSTALL_DIR / TASK_SCRIPT
    if target.exists():
        target.unlink()
    return {"action": "uninstall", "task": TASK, "removed_launcher": str(target), "warning": err or None}


def doctor(root, global_config, platform="pc"):
    """逐项检查部署和配置；problems 每条给出缺什么和怎么补。"""
    problems, info = [], {}
    fix_install = f'在管理员 PowerShell 运行（全机一次）：python "{SCRIPTS / "client_launch.py"}" install'
    task = query_task()
    if task is None:
        problems.append({"item": "计划任务", "problem": f"未找到 {TASK}", "fix": fix_install})
    else:
        info["task"] = task
        if task.get("run_level") not in ("Highest", "1"):
            problems.append({"item": "计划任务", "problem": "不是以最高权限运行", "fix": fix_install})
        installed = INSTALL_DIR / TASK_SCRIPT
        if not installed.is_file() or sha256(installed) != sha256(SCRIPTS / TASK_SCRIPT):
            problems.append({"item": "启动器", "problem": "未安装或与 skill 中的版本不一致", "fix": fix_install})
    try:
        config = workspace.load_config(root, global_config)
    except workspace.WorkspaceError as error:
        problems.append({"item": "配置", "problem": str(error), "fix": "按 workspace-management.md 修复配置"})
        return {"ok": False, "problems": problems, **info}
    if not config.get("login_accounts"):
        problems.append({"item": "账号池", "problem": "login_accounts 未配置",
                         "fix": f'在交互终端运行：python "{SCRIPTS / "workspace.py"}" login-account '
                                '--account <游戏账号> --apply'})
    else:
        info["login_accounts"] = [item["account"] for item in config["login_accounts"]]
    client = config.get(f"{platform}_client_dir")
    if not client or not (Path(client) / EXE).is_file():
        problems.append({"item": "客户端目录", "problem": f"{platform}_client_dir 未配置或缺少 {EXE}",
                         "fix": "用 workspace.py config --set-global 配置客户端目录"})
    elif not (Path(client) / "mhxy.key").is_file():
        problems.append({"item": "开发者模式", "problem": f"{client} 缺少 mhxy.key，客户端不会加载脚本源码",
                         "fix": "从 http://alubaserver.eros.nie.netease.com/static/mhxy.key 下载放到客户端根目录"})
    elif task and str(Path(client)).lower() not in task.get("arguments", "").lower():
        problems.append({"item": "计划任务", "problem": f"{client} 不在安装时登记的客户端目录中", "fix": fix_install})
    info["clients"] = {}
    for expected in PLATFORM_NAMES:
        key = f"{expected}_client_dir"
        if not config.get(key) or not Path(config[key]).is_dir():
            continue
        detected = client_platform(config[key])
        info["clients"][key] = {"path": config[key], "detected": detected}
        if detected is None:
            problems.append({"item": "客户端类型", "problem": f"{key}（{config[key]}）的 update.ini 无法判断类型",
                             "fix": "检查该目录是否完整同步过客户端"})
        elif detected != expected:
            problems.append({"item": "客户端类型",
                             "problem": f"{key}（{config[key]}）当前是{PLATFORM_NAMES[detected]}客户端",
                             "fix": f"由用户决定：把目录同步回{PLATFORM_NAMES[expected]}版，或把 {key} 改到正确的目录"})
    try:
        info["workspace"] = workspace_dir(root)
    except LaunchError as error:
        problems.append({"item": "workspace", "problem": str(error), "fix": "按问题描述调整目录"})
    server, info["server_source"] = resolve_server_name(root, config)
    if not server:
        problems.append({"item": "服务器", "problem": "当前工作区未配置 login_server，且分支不是 trunk 或外测分支，没有默认服务器",
                         "fix": f'python "{SCRIPTS / "workspace.py"}" config --root "<项目>" '
                                '--set-local "login_server=<服务器名>" --apply'})
    else:
        try:
            info["server"] = lookup_server(server, config, platform)
        except (LaunchError, OSError, ValueError) as error:
            problems.append({"item": "服务器", "problem": str(error), "fix": "改用完整的服务器名"})
    return {"ok": not problems, "problems": problems, **info}


def wait_result(request_id, timeout=30):
    path = STATE_DIR / "result.json"
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            result = json.loads(path.read_text(encoding="utf-8"))
            if result.get("id") == request_id:
                return result
        except (OSError, ValueError):
            pass
        time.sleep(1)
    raise LaunchError("计划任务没有返回结果：确认已运行 install，任务未被禁用", "task_no_result")


@contextlib.contextmanager
def exclusive(name, wait):
    """全机互斥：持有 STATE_DIR/<name>.lock 的系统文件锁，进程退出或被杀时系统自动释放。"""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with open(STATE_DIR / f"{name}.lock", "a+b") as handle:
        deadline = time.time() + wait
        while True:
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.time() >= deadline:
                    raise LaunchError(f"等了 {wait} 秒，别的会话仍在启动或关闭客户端", "launch_busy") from None
                time.sleep(1)
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def run_task(request):
    """把请求交给计划任务并等结果。请求和结果各只有一个文件，所以启动和关闭要排队。"""
    with exclusive("request", 120):
        temporary = STATE_DIR / "request.json.tmp"
        temporary.write_text(json.dumps(request, ensure_ascii=False), encoding="utf-8")
        os.replace(temporary, STATE_DIR / "request.json")
        completed = subprocess.run(["schtasks", "/run", "/tn", TASK], capture_output=True, timeout=30)
        if completed.returncode:
            (STATE_DIR / "request.json").unlink(missing_ok=True)
            raise LaunchError(f"触发计划任务失败：{workspace.decode_output(completed.stderr).strip()}；"
                              "运行 doctor 检查部署", "task_failed")
        return wait_result(request["id"])


def registered_accounts():
    """登记中还在运行的客户端用的账号：正在登录、读不出账号的客户端也算占用。"""
    return {normalize_account(entry["account"]): entry.get("devid") or f"pid:{entry['pid']}"
            for entry in registry.entries() if entry.get("account") and registry.alive(entry)}


def register_launch(plan, root, owner):
    """登记刚启动的客户端；进程已经退出（读不到创建时间）时不登记，返回 None。"""
    if not plan.get("pid"):
        return None
    info = registry.process_info(plan["pid"])
    if not info:
        return None
    return registry.register(plan["pid"], info["created"], platform=plan["platform"], account=plan["account"],
                             client_dir=plan["client_dir"], root=str(Path(root).resolve()), owner=owner)


def launch(root, global_config, platform="pc", server=None, timeout=240, dry_run=False, owner=None,
           account_wait=ACCOUNT_WAIT):
    """启动并登录一台客户端。

    从选账号到登录完成全机串行，避免两个会话选中同一个账号；账号都被占用时放开锁，等别的测试释放。
    """
    config = workspace.load_config(root, global_config)
    client = config.get(f"{platform}_client_dir")
    if not client or not (Path(client) / EXE).is_file():
        raise LaunchError(f"{platform}_client_dir 未配置或缺少 {EXE}", "need_config")
    check_client_platform(client, platform)
    work = workspace_dir(root)
    server, server_source = resolve_server_name(root, config, server)
    if not server:
        raise LaunchError("当前工作区未配置服务器，且分支不是 trunk 或外测分支，没有默认服务器：问用户这个分支用哪个"
                          "服务器，用 workspace.py config --root <项目> --set-local \"login_server=<名字>\" --apply "
                          "保存后重试", "need_server")
    svrfield, svrname = lookup_server(server, config, platform)
    pool = config.get("login_accounts")
    if not pool:
        raise LaunchError("账号池为空：请用户在交互终端运行 workspace.py login-account 添加账号", "need_accounts")
    base = {"client_dir": client, "platform": platform, "workspace": work, "svrfield": svrfield, "svrname": svrname,
            "server_source": server_source}

    def pick():
        devices, occupied, unknown = scan_accounts()
        occupied = {**registered_accounts(), **occupied}
        return devices, {**base, "occupied": occupied, "unknown_devices": unknown,
                         "account": choose_account(pool, occupied)}

    deadline = time.time() + (0 if dry_run else account_wait)
    while True:
        with contextlib.nullcontext() if dry_run else exclusive("launch", LAUNCH_WAIT):
            devices, plan = pick()
            if plan["account"] is not None:
                if dry_run:
                    return {"action": "launch", "dry_run": True, **plan}
                return start_client(plan, devices, root, owner, timeout)
        if time.time() >= deadline:
            raise LaunchError("账号池中的账号都已被本机客户端占用"
                              + ("" if dry_run else f"，等了 {account_wait // 60} 分钟仍没有空出来"),
                              "all_occupied", **plan)
        time.sleep(ACCOUNT_POLL)
        auto_reap(root, global_config, False)


def start_client(plan, devices, root, owner, timeout):
    """按 plan 启动客户端，等它以指定账号登录、并确认加载的是 root 的源码。调用方持有启动锁。"""
    client, account = plan["client_dir"], plan["account"]
    result = run_task({"id": uuid.uuid4().hex, "client_dir": str(Path(client)), "workspace": plan["workspace"],
                       "account": account, "svrfield": plan["svrfield"], "svrname": plan["svrname"], "roleidx": 0})
    if result.get("error"):
        raise LaunchError(f"启动器报错：{result['error']}", "launcher_error")
    plan["pid"] = result.get("pid")
    entry = register_launch(plan, root, owner)
    plan["registered"] = bool(entry)
    before = {device["devid"] for device in devices}
    target = normalize_account(account)
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(5)
        try:
            for device in list_devices():
                if device["devid"] in before:
                    continue
                try:
                    info = device_info(device["devid"])
                    if info["account"] == target and loads_workspace(info["source"], root):
                        if entry:
                            registry.update(entry, devid=device["devid"], last_used=time.time())
                        return {"action": "launch", "devid": device["devid"], "name": device.get("name"), **plan}
                except (LaunchError, OSError):
                    continue  # 客户端仍在初始化
        except (LaunchError, OSError):
            continue
    raise LaunchError(f"{timeout} 秒内没有等到账号 {account} 登录、且加载当前工作区源码的新设备：检查客户端是否停在登录界面或报错，"
                      f"日志见 {client}/Log/ 中进程号 {plan['pid']} 对应的文件；收集完日志后用 close --pid "
                      f"{plan['pid']} 关闭", "device_timeout",
                      diagnosis=diagnose_login(client, plan["pid"]), **plan)


def select(root, global_config, platform="pc", timeout=240, dry_run=False, server=None, owner=None):
    """为当前工作区确定 platform 类型的测试设备，不需要用户确认。

    在线设备按列表顺序，取第一台类型相符、加载当前工作区源码、没有设备锁的；没有就自动启动一台
    （dry_run 时只返回启动计划，how 为 would_launch）。其余设备和跳过原因放在 skipped 里，供交付时说明。
    """
    skipped = []
    for device in list_devices():
        devid = device["devid"]
        if locked(devid):
            skipped.append({"devid": devid, "reason": "有设备锁（其他测试正在使用或待恢复）"})
            continue
        try:
            info = device_info(devid)
        except (LaunchError, OSError) as error:
            skipped.append({"devid": devid, "reason": f"无法读取状态：{str(error)[:120]}"})
            continue
        if info["platform"] is None:
            skipped.append({"devid": devid, "reason": "无法识别客户端类型（C_app.get_platform() 返回值未知）"})
        elif info["platform"] != platform:
            skipped.append({"devid": devid, "reason": f"是{PLATFORM_NAMES[info['platform']]}客户端，需要 {platform}"})
        elif not info["account"]:
            skipped.append({"devid": devid, "reason": "未登录"})
        elif not loads_workspace(info["source"], root):
            skipped.append({"devid": devid, "reason": f"加载的不是当前工作区源码：{info['source']}"})
        else:
            registry.touch(devid)  # 自己启动的客户端被选中复用，空闲时间从现在算
            return {"action": "select", "how": "online", "devid": devid, "name": device.get("name"),
                    "platform": platform, "account": info["account"], "skipped": skipped}
    result = launch(root, global_config, platform, server=server, timeout=timeout, dry_run=dry_run, owner=owner)
    return {**result, "action": "select", "how": "would_launch" if dry_run else "launched", "skipped": skipped}


def describe(entry, outcome, **extra):
    return {"devid": entry.get("devid"), "pid": entry["pid"], "account": entry.get("account"),
            "platform": entry.get("platform"), "root": entry.get("root"), "owner": entry.get("owner"),
            "outcome": outcome, **extra}


def wait_exit(entry, seconds):
    deadline = time.time() + seconds
    while True:
        if not registry.alive(entry):
            return True
        if time.time() >= deadline:
            return False
        time.sleep(1)


def quit_by_mcp(entry):
    """让客户端自己退出；返回说明（调用可能因进程退出而报错，不作判断依据）。"""
    try:
        value = mcp("execute_code", {"devid": entry["devid"], "code": QUIT_CODE.format(pid=int(entry["pid"])),
                                     "need_loginfo": False}, timeout=15)
    except (LaunchError, OSError) as error:
        return str(error)[:200]
    return str(value)[:200]


def close_by_task(entry):
    """由计划任务（管理员权限）结束进程；返回启动器的结果。"""
    result = run_task({"id": uuid.uuid4().hex, "action": "close", "pid": int(entry["pid"]),
                       "created": int(entry["created"])})
    if result.get("error"):
        hint = "；启动器版本过旧，请在管理员 PowerShell 重新运行 install" if "启动请求字段无效" in result["error"] else ""
        raise LaunchError(f"启动器报错：{result['error']}{hint}", "launcher_error")
    return result


def idle_minutes(entry, now):
    return round((now - float(entry.get("last_used") or entry.get("started_at") or 0)) / 60, 1)


def close_entry(entry, dry_run=False, limit=None):
    """按 spec 的顺序处理一台登记的客户端，返回结果条目；进程状态查不清（OSError）时为 failed，保留登记。

    有 devid 时整个关闭过程占用该设备的设备锁：别的会话此时加锁会失败，不会在关闭中途开始测试。
    limit（reap 的空闲阈值，分钟）不为 None 时，拿到锁后按最新登记重新判断空闲，刚被使用过的不关。
    """
    try:
        return _close_entry(entry, dry_run, limit)
    except OSError as error:
        return describe(entry, "failed", error=str(error))


def _close_entry(entry, dry_run, limit):
    if not registry.alive(entry):
        if not dry_run:
            registry.remove(entry)
        return describe(entry, "gone")
    if dry_run:
        return describe(entry, "locked" if entry.get("devid") and locked(entry["devid"]) else "would_close")
    held = hold_lock(entry) if entry.get("devid") else None
    if entry.get("devid") and held is None:
        registry.update(entry, last_used=time.time())
        return describe(entry, "locked")
    try:
        fresh = registry.read(entry)
        if fresh is None:  # 别的会话已经关掉并删了登记
            return describe(entry, "gone")
        if limit is not None and idle_minutes(fresh, time.time()) < limit:
            return describe(fresh, "kept", idle_minutes=idle_minutes(fresh, time.time()))
        return terminate(fresh)
    finally:
        if held:
            held.unlink(missing_ok=True)


def terminate(entry):
    """先让客户端自己退出，不行再由计划任务结束进程；核对退出后删除登记。"""
    notes = []
    if entry.get("devid"):
        notes.append("mcp: " + quit_by_mcp(entry))
        if wait_exit(entry, QUIT_WAIT):
            registry.remove(entry)
            return describe(entry, "closed", method="mcp")
    try:
        close_by_task(entry)
    except (LaunchError, OSError, subprocess.SubprocessError) as error:
        return describe(entry, "failed", error="；".join(notes + [str(error)]))
    if wait_exit(entry, 10):
        registry.remove(entry)
        return describe(entry, "closed", method="task")
    return describe(entry, "failed", error="；".join(notes + ["计划任务报告已结束，但进程仍在"]))


def close(root, owner=None, devid=None, pid=None, dry_run=False):
    """关闭登记过的客户端：--mine（当前工作区、当前发起方）或 --devid／--pid 指定一台。"""
    root = Path(root).resolve()
    if devid:
        targets = [item for item in registry.entries() if item.get("devid") == devid]
    elif pid:
        targets = [item for item in registry.entries() if item["pid"] == int(pid)]
    else:
        targets = [item for item in registry.entries() if mine(item, root, owner)]
    results = [close_entry(item, dry_run) for item in targets]
    return {"action": "close", "dry_run": dry_run, "results": results,
            "ok": not any(item["outcome"] == "failed" for item in results)}


def reap(limit, dry_run=False, now=None):
    """空闲兜底：全部登记中，空闲超过 limit 分钟、没有设备锁的关闭；进程已不在的删除登记。"""
    now = now or time.time()
    results = []
    for entry in registry.entries():
        idle = idle_minutes(entry, now)
        try:
            quiet = registry.alive(entry) and not (entry.get("devid") and locked(entry["devid"])) and idle < limit
        except OSError as error:
            results.append(describe(entry, "failed", error=str(error), idle_minutes=idle))
            continue
        if quiet:
            results.append(describe(entry, "kept", idle_minutes=idle))
            continue
        results.append({"idle_minutes": idle, **close_entry(entry, dry_run, limit)})
    return {"action": "reap", "dry_run": dry_run, "idle_limit_minutes": limit, "results": results,
            "ok": not any(item["outcome"] == "failed" for item in results)}


def auto_reap(root, global_config, dry_run):
    """select／launch 前的兜底；出错只记在结果里，不影响选设备。"""
    try:
        config = workspace.load_config(root, global_config)
        result = reap(idle_limit(config), dry_run)
    except (LaunchError, workspace.WorkspaceError, OSError, ValueError, subprocess.SubprocessError) as error:
        return {"action": "reap", "error": str(error)}
    result["results"] = [item for item in result["results"] if item["outcome"] != "kept"]
    return result


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("install", "uninstall", "doctor", "launch", "select", "close", "reap"))
    parser.add_argument("--root", default=os.getcwd())
    parser.add_argument("--global-config", default=str(Path.home() / workspace.DIRECTORY / "config.json"))
    parser.add_argument("--platform", choices=("pc", "ht"), default="pc")
    parser.add_argument("--server", help="launch／select：本次启动使用的服务器名（模拟<编号>、内服服务器列表名或 大区名-服务器名），"
                        "省略时用工作区配置 login_server")
    parser.add_argument("--timeout", type=int, default=240, help="launch：等待设备上线的秒数")
    parser.add_argument("--dry-run", action="store_true",
                        help="launch／select：只检查并给出将选用的设备或启动计划，不启动客户端")
    parser.add_argument("--user", help="install：计划任务的运行用户，默认当前用户")
    parser.add_argument("--owner", help=f"launch／select／close：发起方，省略时取环境变量 {OWNER_ENV}")
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--mine", action="store_true", help="close：当前工作区、当前发起方登记的全部客户端")
    target.add_argument("--devid", help="close：登记中这个 devid 的客户端")
    target.add_argument("--pid", type=int, help="close：登记中这个进程号的客户端（如 device_timeout 的）")
    parser.add_argument("--idle-minutes", type=int, help="reap：本次的空闲阈值（分钟），默认读 client_idle_minutes")
    args = parser.parse_args()
    owner = resolve_owner(args.owner)
    reaped = None
    try:
        if args.action in ("select", "launch"):
            reaped = auto_reap(args.root, args.global_config, args.dry_run)
        if args.action == "install":
            result = install(args.global_config, args.user)
        elif args.action == "uninstall":
            result = uninstall()
        elif args.action == "select":
            result = select(args.root, args.global_config, args.platform, args.timeout, args.dry_run, args.server,
                            owner)
        elif args.action == "close":
            if not (args.mine or args.devid or args.pid):
                raise LaunchError("close 需要 --mine、--devid 或 --pid 之一", "bad_arguments")
            result = close(args.root, owner, args.devid, args.pid, args.dry_run)
        elif args.action == "reap":
            config = workspace.load_config(args.root, args.global_config)
            result = reap(idle_limit(config, args.idle_minutes), args.dry_run)
        elif args.action == "doctor":
            result = doctor(args.root, args.global_config, args.platform)
        else:
            result = launch(args.root, args.global_config, args.platform, args.server, args.timeout, args.dry_run,
                            owner)
        if reaped is not None:
            result["reap"] = reaped
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get("ok", True) else 1
    except LaunchError as error:
        output = {"error": str(error), "code": error.code, **error.detail}
        if error.code in ADVICE:
            output["advice"] = ADVICE[error.code]
        if reaped is not None:
            output["reap"] = reaped
        print(json.dumps(output, ensure_ascii=False, indent=2))
        return 1
    except (workspace.WorkspaceError, OSError, ValueError, subprocess.SubprocessError) as error:
        print(json.dumps({"error": str(error), "code": "error"}, ensure_ascii=False, indent=2))
        return 1


if __name__ == "__main__":
    sys.exit(main())
