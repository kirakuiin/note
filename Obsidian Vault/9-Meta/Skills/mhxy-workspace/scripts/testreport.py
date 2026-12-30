#!/usr/bin/env python3
"""提测（提交测试）：在 newtestreport 提测系统上准备并保存客户端提测单。

流程说明见 references/test-request.md。两个子命令：
  prepare  登录并“刷新”单号，列出带出的信息和该总单已有的提测记录（只读）。
  save     组装提测单；默认只预览，加 --apply 才保存，成功后输出提测单链接。

登录使用用户级配置中的 CORP 账号（eros 统一登录），会话只在内存中。
退出码：0 成功；1 失败。
"""
import argparse
from datetime import date, timedelta
import json
from pathlib import Path
import re
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import corp_login  # noqa: E402
from corp_login import LoginError  # noqa: E402
import eros_auth  # noqa: E402

SITE = "https://newtestreport.eros.nie.netease.com"
CHECKLIST = "https://checklist.eros.nie.netease.com/dashboard/checklist/10590"  # 客户端提测 checklist，固定值。
SERVER_PLACEHOLDER = "由服务端填写"  # 服务端负责的必填覆盖率字段为空时填写的原因（页面要求“无链接请填写原因”）。
# 提测单中由服务端负责、客户端更新已有提测单时必须保留原值的字段。
SERVER_FIELDS = ("testPort", "axName", "axCrossServer", "coverPath", "MOScoverPath", "selfTest",
                 "htEngineVer", "at_content", "pro_content")
JSON_LIST_FIELDS = ("svrCoder", "cliCoder", "dutyDesign", "dutyQA")
UI_CONFIRM_BIT = 1 << 5  # selfTest 中“UI验收确认通知”选“通知人员”的标志位；其余位是双方的自测情况，保持原值。
HT_TEST_DELAY = timedelta(days=7)  # 互通版提测时间默认为填写当天之后一周（用户 2026-12-30 定）。
# “测试需特别注意”允许的排版标签；其他标签多半是生成内容时混入的残留，保存前必须清掉。
# 与 references/test-request.md「流程」第 3 步列出的标签一致，修改时两处同步。
ATTENTION_TAGS = {"p", "br", "ul", "ol", "li", "strong", "b", "em", "i", "span", "font"}
# “测试需特别注意”由服务端和客户端共用：这一行之前是服务端的内容，之后是客户端的内容。
CLIENT_MARK = "以下为客户端补充"
CLIENT_HEADING = f"<p><strong>{CLIENT_MARK}</strong></p>"
CLIENT_HEADING_RE = re.compile(rf"<p\b[^>]*>(?:(?!</?p\b).)*?{CLIENT_MARK}(?:(?!</?p\b).)*</p>", re.S | re.I)


class TestReportError(LoginError):
    """可直接显示的提测错误；不包含密码、Cookie 或服务器原始响应。"""


class Client:
    """已登录的提测系统会话；只提供本流程用到的接口。"""

    def __init__(self, opener, timeout=30):
        self.opener = opener  # eros_auth.login 返回的 opener，Cookie 只在内存中。
        self.timeout = timeout

    def _read(self, path, params=None, data=None):
        url = SITE + path + ("?" + urlencode(params) if params else "")
        headers = {"Content-Type": "application/x-www-form-urlencoded"} if data is not None else {}
        try:
            with self.opener.open(Request(url, data=data, headers=headers), timeout=self.timeout) as response:
                if "/auth/login" in response.url:
                    raise TestReportError("提测系统会话失效，请重试")
                return response.read().decode("utf-8", "replace")
        except HTTPError as error:
            raise TestReportError(f"提测系统返回 HTTP {error.code}") from None
        except (URLError, OSError):
            raise TestReportError("提测系统网络请求失败") from None

    def redmine_info(self, issue_id):
        """“刷新”：返回单号的易协作信息（含 root_id 总单号、程序、策划、QA、覆盖率）。"""
        try:
            return json.loads(self._read("/testreport/redmine_info", {"id": issue_id}))
        except ValueError:
            raise TestReportError("刷新结果不是 JSON，接口可能已变化") from None

    def my_requests(self):
        """解析“我的提测”列表，返回 [{"redmineId", "testRequestID"}]（同一行取第一个提测 ID）。"""
        html = self._read("/testreport/listMyTestRequest")
        rows = []
        for row in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S):
            issue = re.search(r"/issues/(\d+)", row)
            request = re.search(r"testRequestID=(\d+)", row)
            if issue and request:
                rows.append({"redmineId": issue[1], "testRequestID": request[1]})
        return rows

    def get_request(self, request_id):
        """读取已有提测单的全部字段。"""
        try:
            value = json.loads(self._read("/testreport/getTestRequest", {"testRequestID": request_id}))
            value = json.loads(value) if isinstance(value, str) else value
        except ValueError:
            raise TestReportError("提测单数据不是 JSON，接口可能已变化") from None
        if not isinstance(value, dict):
            raise TestReportError(f"读不到提测单 {request_id}，ID 可能有误或接口已变化")
        return value

    def ui_people(self):
        """读取表单页可选的 UI／GUI 人员：{"UI": {账号: 姓名}, "GUI": {账号: 姓名}}。"""
        html, people = self._read("/testreport/testRequest"), {}
        for role, control in (("UI", "selected_uis"), ("GUI", "selected_guis")):
            block = re.search(rf"""<select[^>]*id=["']{control}["'][^>]*>(.*?)</select>""", html, re.S)
            options = re.findall(r"""<option[^>]*value=["']([^"']+)["'][^>]*>([^<]*)""", block[1]) if block else []
            if not options:
                raise TestReportError(f"读不到可选的 {role} 人员，提测页面可能已变化")
            # 显示名带拼音首字母，如“W翁泽华”。
            people[role] = {account: re.sub(r"^[A-Z](?=[^\x00-\x7f])", "", name.strip()) for account, name in options}
        return people

    def save(self, fields):
        """保存提测单，返回提测单 ID。"""
        request_id = self._read("/testreport/saveTestRequest", data=urlencode(fields).encode()).strip().strip('"')
        if not re.fullmatch(r"\d+", request_id):
            raise TestReportError("保存结果异常，未返回提测单 ID")
        return request_id


def preview_link(request_id):
    return f"{SITE}/testreport/preViewTestRequest?testRequestID={request_id}"


def refreshed_fields(info):
    """把“刷新”结果映射为提测单字段，与网页 onRefreshRedmine 的映射一致。"""
    fields = {"sysName": info.get("subject") or "", "svrCoder": info.get("svrCoder") or [],
              "cliCoder": info.get("cliCoder") or [], "dutyDesign": [info["cehua"]] if info.get("cehua") else [],
              "dutyQA": info.get("qa") or [], "coverPath": info.get("cover") or "", "MOScoverPath": "", "CLIcoverPath": ""}
    pycover = info.get("pycover") or {}
    if pycover.get("url"):
        fields["MOScoverPath" if pycover.get("tag") == "mhxy" else "CLIcoverPath"] = pycover["url"]
    return fields


def match_people(people, names):
    """按姓名、账号或邮箱在页面名单中找人。

    Returns:
        ({"UI": [账号], "GUI": [账号]}, 没找到的, 同名多账号的说明)。
    """
    found, missing, ambiguous = {role: [] for role in people}, [], []
    for name in names:
        account = name.strip().split("@")[0].lower()
        hits = [(role, key) for role, options in people.items() for key, label in options.items()
                if key.lower() == account or label == name.strip()]
        if not hits:
            missing.append(name)
        elif len({key for _, key in hits}) > 1:
            ambiguous.append(f"{name}（{'、'.join(dict.fromkeys(key for _, key in hits))}）")
        else:
            for role, key in hits:
                if key not in found[role]:
                    found[role].append(key)
    return found, missing, ambiguous


def ui_confirm_fields(existing, people=None, no_confirm=False, ht_date=None, template=None, patch=""):
    """组装“UI验收确认通知”的字段；没指定时沿用已有提测单。

    Args:
        existing: 已有提测单的字段，新建时为 None。
        people: match_people 找到的人员；None 表示没有指定。
        no_confirm: 用户确认无需 UI 验收。
        ht_date: 互通版提测时间；为空时沿用原值，没有原值时为 HT_TEST_DELAY 之后。
        template: UI 验收指令模板；为空时沿用原值，没有原值时用打包模板名。
        patch: 打包模板名。

    Returns:
        (字段, 是否已确定)。未确定时按“无需UI确认”预览，但不能保存。
    """
    base = existing or {}
    ui, gui = ((people["UI"], people["GUI"]) if people else ([], []) if no_confirm
               else (base.get("dutyUI") or [], base.get("dutyGUI") or []))
    notify = bool(ui or gui)
    flags = int(base.get("selfTest") or 0) & ~UI_CONFIRM_BIT
    return {
        "dutyUI": json.dumps(ui, ensure_ascii=False), "dutyGUI": json.dumps(gui, ensure_ascii=False),
        "htTestDate": (ht_date or base.get("htTestDate") or (date.today() + HT_TEST_DELAY).isoformat()) if notify else "",
        "uiTemplate": (template or base.get("uiTemplate") or patch) if notify else "",
        "selfTest": str(flags | UI_CONFIRM_BIT if notify else flags),
    }, notify or no_confirm


def merge_attention(current, attention, replace=False):
    """把客户端内容追加到“测试需特别注意”，保留服务端已写的内容。

    客户端内容放在 CLIENT_HEADING 之后，再次保存时只替换这一行之后的部分，不会重复追加。

    Args:
        current: 提测单现有内容。
        attention: 客户端内容；为空时原样保留现有内容。
        replace: True 时不保留现有内容（用户确认全部是客户端旧内容时才用）。

    Returns:
        (合并后的内容, 被替换掉的旧内容)；没有替换时后者为空。

    Raises:
        TestReportError: 客户端内容的中间带有分隔行，说明混入了服务端内容。
    """
    current, attention = (current or "").strip(), attention.strip()
    if not attention:
        return current, ""
    heading = CLIENT_HEADING_RE.search(attention)
    if heading:
        if heading.start():
            raise TestReportError(f"“测试需特别注意”文件只写客户端内容，不要包含“{CLIENT_MARK}”之前的服务端内容")
        attention = attention[heading.end():].strip()
    old = CLIENT_HEADING_RE.search(current)
    if replace:
        server, replaced = "", current
    elif old:
        server, replaced = current[:old.start()].strip(), current[old.end():].strip()
    else:
        server, replaced = current, ""
    return "\n".join(part for part in (server, CLIENT_HEADING, attention) if part), replaced


def build_fields(redmine_id, info, existing, patch, cli_cover, attention, replace_attention=False):
    """组装保存参数。

    新建时以“刷新”结果为基础；更新已有提测单时以原记录为基础，保留 SERVER_FIELDS
    （服务端负责的内容），只覆盖客户端负责的字段。

    Args:
        redmine_id: 总单号。
        info: redmine_info 返回值。
        existing: 已有提测单的字段，新建时为 None。
        patch: Sunshine 打包模板名，同时作为 Patch 地址和 PC 资源地址。
        cli_cover: 客户端覆盖率地址；为空时沿用刷新或原记录中的值。
        attention: “测试需特别注意”中客户端部分的 HTML，追加方式见 merge_attention；为空时沿用原记录。
        replace_attention: 不保留“测试需特别注意”的现有内容。

    Raises:
        TestReportError: 必填项缺失（与网页保存前的检查一致）。
    """
    base = dict(existing or {})
    for key, value in refreshed_fields(info).items():
        if not existing or (key not in SERVER_FIELDS and not base.get(key)):
            base[key] = value
    fields = {
        "testRequestID": str((existing or {}).get("_id") or ""), "redmineId": str(redmine_id),
        "sysName": base.get("sysName", ""), "testRequestName": base.get("sysName", ""), "uidocPath": base.get("uidocPath") or "无",
        **{key: json.dumps(base.get(key) or [], ensure_ascii=False) for key in JSON_LIST_FIELDS},
        "testPort": base.get("testPort", ""), "axName": base.get("axName", ""),
        "axCrossServer": str(base.get("axCrossServer") or "0"),
        "patch": patch or base.get("patch", ""), "pcSrc": patch or base.get("pcSrc", ""),
        "selfTest": str(base.get("selfTest") or "0"), "CliCheckListPath": CHECKLIST,
        "htEngineVer": base.get("htEngineVer", ""),
        "coverPath": base.get("coverPath") or SERVER_PLACEHOLDER, "MOScoverPath": base.get("MOScoverPath") or SERVER_PLACEHOLDER,
        "CLIcoverPath": cli_cover or base.get("CLIcoverPath", ""),
        "cli_checked": "on" if str(base.get("cli_checked")).lower() in ("on", "true") else "",
        "attition": merge_attention(base.get("attition"), attention or "", replace_attention)[0],
        "at_content": base.get("at_content", ""), "pro_content": base.get("pro_content", ""),
    }
    missing = [label for label, ok in (
        ("单号必须是纯数字", re.fullmatch(r"\d+", fields["redmineId"])), ("系统名", fields["sysName"]),
        ("服务端或客户端程序", base.get("svrCoder") or base.get("cliCoder")), ("策划", base.get("dutyDesign")),
        ("QA", base.get("dutyQA")), ("Patch 模板", fields["patch"]),
        ("客户端覆盖率地址（没有链接时填写原因）", fields["CLIcoverPath"]), ("测试需特别注意", fields["attition"])) if not ok]
    if missing:
        raise TestReportError("缺少：" + "、".join(missing))
    return fields


def attention_issues(html):
    """检查“测试需特别注意”的 HTML，返回问题列表（空列表表示可以保存）。

    只允许 ATTENTION_TAGS 中的标签；残留的 Markdown 标记（``` 或 **）、模板占位符和
    HTML 注释也视为问题。只做检查，不自动修改内容。
    """
    issues = []
    for tag in sorted({name.lower() for name in re.findall(r"</?\s*([A-Za-z][\w:-]*)", html)} - ATTENTION_TAGS):
        issues.append(f"不允许的标签 <{tag}>")
    for marker, label in (("```", "Markdown 代码块标记"), ("**", "Markdown 粗体标记"),
                          ("{{", "模板占位符"), ("<!--", "HTML 注释")):
        if marker in html:
            issues.append(f"残留的{label} {marker}")
    return issues


def existing_request(client, request_id, redmine_id):
    """读取要更新的提测单，并核对它确实是该总单下的这张单；不符时报错，不退回新建。"""
    record = client.get_request(request_id)
    if str(record.get("_id") or "") != request_id or str(record.get("redmineId") or "") != redmine_id:
        raise TestReportError(f"提测单 {request_id} 不存在或不属于总单 {redmine_id}，未保存")
    return record


def read_text(path):
    """读取用户提供的 UTF-8 文本文件（允许 BOM）。"""
    try:
        return path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        raise TestReportError(f"{path} 不是 UTF-8 编码，请用 UTF-8 保存后重试") from None


def connect(config):
    username, password = corp_login.load_credentials(config)
    try:
        return Client(eros_auth.login(SITE, username, password))
    finally:
        password = None


def prepare(client, issue_id):
    """刷新单号并找出其总单和已有提测记录（只读）。"""
    info = client.redmine_info(issue_id)
    root = str(info.get("root_id") or issue_id)
    if root != str(issue_id):
        info = client.redmine_info(root)
    existing = []
    for row in client.my_requests():
        if row["redmineId"] == root and row["testRequestID"] not in {e["testRequestID"] for e in existing}:
            record = client.get_request(row["testRequestID"])
            existing.append({"testRequestID": row["testRequestID"], "link": preview_link(row["testRequestID"]),
                             "patch": record.get("patch", ""), "CLIcoverPath": record.get("CLIcoverPath", ""),
                             "sendTime": record.get("sendTime", "")})
    candidates = {"UI": {}, "GUI": {}, "unmatched": []}
    if info.get("ui"):  # 总单下各设计单的负责人；不在页面名单里的（如 UX）只列出来。
        people = client.ui_people()
        found, missing, _ = match_people(people, info["ui"])
        candidates = {**{role: {key: people[role][key] for key in keys} for role, keys in found.items()}, "unmatched": missing}
    return {"input_issue": str(issue_id), "redmineId": root, "ui_candidates": candidates, "refreshed": refreshed_fields(info),
            "output_type": info.get("output_type", ""), "version": info.get("version", ""), "existing": existing}


def linshi_gate(root, folders, issue=None):
    """界面里还有没有临时图：(问题, 说明)。"""
    import ux_linshi
    import ux_ready
    try:
        return ux_linshi.gate(root, folders, ux_ready.elsewhere(root, issue))
    except ux_linshi.ux.UxError as error:
        raise TestReportError(str(error)) from None


def ui_gate(root, folders, issue=None):
    """界面的提测前检查：(问题, 说明)。"""
    import ux_ready
    return ux_ready.gate(root, folders, issue)


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("prepare", "save"))
    parser.add_argument("--issue-id", help="prepare：任意相关单号（程序单、总单等）")
    parser.add_argument("--redmine-id", help="save：总单号（prepare 输出的 redmineId）")
    parser.add_argument("--test-request-id", help="save：更新已有提测单；省略则新建")
    parser.add_argument("--patch", help="save：Sunshine 打包模板名，同时用于 Patch 地址和 PC 资源地址")
    parser.add_argument("--cli-cover", help="save：客户端覆盖率地址（coverage_query.py 输出的 url）")
    parser.add_argument("--attention-file", type=Path, help="save：“测试需特别注意”中客户端部分的 HTML 文件（UTF-8），追加在服务端内容之后")
    parser.add_argument("--replace-attention", action="store_true", help="save：不保留“测试需特别注意”的现有内容，整段替换")
    parser.add_argument("--apply", action="store_true", help="save：确认后实际保存")
    parser.add_argument("--root", type=Path, help="save：项目目录，用来查界面的临时图、同步、重验和验收结论；有问题就不能保存")
    parser.add_argument("--ui", nargs="*", default=[], help="save：没在 样式-<页>.json 登记过的界面工程目录")
    parser.add_argument("--ui-person", action="append", default=[], help="save：要通知验收的 UI／GUI 人员，姓名、账号或邮箱，可重复")
    parser.add_argument("--no-ui-confirm", action="store_true", help="save：用户确认无需 UI 验收")
    parser.add_argument("--ht-test-date", help="save：互通版提测时间 YYYY-MM-DD；默认一周后")
    parser.add_argument("--ui-template", help="save：UI 验收指令模板；默认用打包模板名")
    parser.add_argument("--global-config", "--config", dest="config", type=Path, default=Path.home() / ".mhxy-workspace/config.json")
    args = parser.parse_args(argv)
    try:
        # 先检查参数和本地文件，再登录。
        if args.action == "prepare":
            if not args.issue_id or not re.fullmatch(r"\d+", args.issue_id):
                raise TestReportError("prepare 需要 --issue-id（纯数字单号）")
        else:
            if not args.redmine_id or not re.fullmatch(r"\d+", args.redmine_id):
                raise TestReportError("save 需要 --redmine-id（纯数字总单号）")
            if args.test_request_id is not None and not re.fullmatch(r"\d+", args.test_request_id):
                raise TestReportError("--test-request-id 必须是纯数字")
            if args.ui_person and args.no_ui_confirm:
                raise TestReportError("--ui-person 和 --no-ui-confirm 只能选一个")
            if args.ht_test_date:
                try:
                    args.ht_test_date = date.fromisoformat(args.ht_test_date).isoformat()
                except ValueError:
                    raise TestReportError("--ht-test-date 要写成 YYYY-MM-DD") from None
            attention = read_text(args.attention_file).strip() if args.attention_file else ""
            if not args.root or not args.root.is_dir():
                raise TestReportError("save 需要 --root（项目目录），用来检查界面")
            pending, linshi_notes = linshi_gate(args.root, args.ui, args.redmine_id)
            unready, ui_notes = ui_gate(args.root, args.ui, args.redmine_id)
        client = connect(args.config)
        if args.action == "prepare":
            result = prepare(client, args.issue_id)
        else:
            existing = existing_request(client, args.test_request_id, args.redmine_id) if args.test_request_id else None
            fields = build_fields(args.redmine_id, client.redmine_info(args.redmine_id), existing,
                                  args.patch, args.cli_cover, attention, args.replace_attention)
            if args.test_request_id:
                fields["testRequestID"] = args.test_request_id
            people = None
            if args.ui_person:
                people, missing, ambiguous = match_people(client.ui_people(), args.ui_person)
                if missing or ambiguous:
                    raise TestReportError("UI／GUI 人员对不上，未保存：" + "；".join(
                        [f"名单里没有 {name}" for name in missing] + [f"{name} 有多个账号，请指定账号" for name in ambiguous]))
            ui_fields, ui_decided = ui_confirm_fields(existing, people, args.no_ui_confirm, args.ht_test_date,
                                                      args.ui_template, fields["patch"])
            fields.update(ui_fields)
            issues = attention_issues(attention)  # 只检查客户端内容；服务端内容原样保留。
            replaced = merge_attention((existing or {}).get("attition"), attention, args.replace_attention)[1]
            result = {"applied": args.apply, "mode": "更新" if args.test_request_id else "新建", "fields": fields,
                      "attention_issues": issues, "attention_replaced": replaced,
                      "ui_confirm_decided": ui_decided, "linshi": pending, "ui": unready, "notes": linshi_notes + ui_notes}
            if args.apply and not ui_decided:
                raise TestReportError("还没确定要不要 UI 验收，未保存：先问用户，再传 --ui-person 或 --no-ui-confirm")
            if args.apply and pending:
                raise TestReportError("界面还有 linshi 临时图，未保存：" + "；".join(pending))
            if args.apply and unready:
                raise TestReportError("界面还没到能提测的状态，未保存：" + "；".join(unready))
            if args.apply and issues:
                raise TestReportError("“测试需特别注意”内容有问题，未保存：" + "；".join(issues))
            if args.apply:
                request_id = client.save(fields)
                result.update(testRequestID=request_id, link=preview_link(request_id))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (LoginError, OSError) as error:
        print(json.dumps({"error": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 1
    except (AttributeError, KeyError, TypeError):
        print(json.dumps({"error": "提测系统返回的数据结构已变化，未保存"}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
