"""提测脚本与 eros 登录的隔离测试；不访问网络。"""
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import eros_auth  # noqa: E402
import testreport as t  # noqa: E402

INFO = {"_id": 838745, "root_id": 838743, "subject": "【外测】战斗指挥", "svrCoder": [], "cliCoder": ["dev@corp.netease.com"],
        "cehua": "plan@corp.netease.com", "qa": ["qa@corp.netease.com"], "output_type": "部分服务器外测"}
EXISTING = {"_id": "1790135449544", "redmineId": "838743", "sysName": "旧名", "svrCoder": ["svr@corp.netease.com"],
            "cliCoder": ["dev@corp.netease.com"], "dutyDesign": ["plan@corp.netease.com"], "dutyQA": ["qa@corp.netease.com"],
            "testPort": "刘斯明-dev", "axCrossServer": "0", "patch": "旧模板", "pcSrc": "旧模板", "selfTest": "16",
            "coverPath": "服务端链接", "MOScoverPath": "无", "CLIcoverPath": "https://cov/old", "cli_checked": "false",
            "attition": "<p>旧重点</p>", "at_content": "指令", "pro_content": "概率", "htEngineVer": ""}


class TestReportTests(unittest.TestCase):
    def test_refresh_mapping_matches_web_page(self):
        fields = t.refreshed_fields({**INFO, "cover": "c", "pycover": {"url": "https://cli", "tag": "client"}})
        self.assertEqual((fields["dutyDesign"], fields["coverPath"], fields["CLIcoverPath"], fields["MOScoverPath"]),
                         (["plan@corp.netease.com"], "c", "https://cli", ""))
        self.assertEqual(t.refreshed_fields({**INFO, "pycover": {"url": "https://mos", "tag": "mhxy"}})["MOScoverPath"], "https://mos")

    def test_new_request_defaults(self):
        fields = t.build_fields("838743", INFO, None, "模板A", "https://cov/new", "<p>重点</p>")
        self.assertEqual(fields["testRequestID"], "")
        self.assertEqual((fields["patch"], fields["pcSrc"]), ("模板A", "模板A"))
        self.assertEqual(fields["CliCheckListPath"], t.CHECKLIST)
        self.assertEqual((fields["coverPath"], fields["MOScoverPath"]), (t.SERVER_PLACEHOLDER, t.SERVER_PLACEHOLDER))
        self.assertEqual((fields["testPort"], fields["selfTest"], fields["cli_checked"], fields["at_content"]), ("", "0", "", ""))
        self.assertEqual(fields["cliCoder"], '["dev@corp.netease.com"]')
        self.assertEqual(fields["testRequestName"], fields["sysName"])

    def test_update_keeps_server_fields_and_overrides_client_fields(self):
        fields = t.build_fields("838743", INFO, EXISTING, "新模板", "https://cov/new", "<p>新重点</p>")
        self.assertEqual(fields["testRequestID"], "1790135449544")
        for key in ("testPort", "coverPath", "MOScoverPath", "selfTest", "at_content", "pro_content"):
            self.assertEqual(fields[key], EXISTING[key], key)
        self.assertEqual((fields["patch"], fields["CLIcoverPath"], fields["attition"]), ("新模板", "https://cov/new", f"<p>旧重点</p>\n{t.CLIENT_HEADING}\n<p>新重点</p>"))
        self.assertEqual(fields["sysName"], "旧名")
        kept = t.build_fields("838743", INFO, EXISTING, None, None, "")
        self.assertEqual((kept["patch"], kept["CLIcoverPath"], kept["attition"]), ("旧模板", "https://cov/old", "<p>旧重点</p>"))

    def test_missing_required_fields(self):
        with self.assertRaises(t.TestReportError) as error:
            t.build_fields("838743", {**INFO, "cehua": "", "qa": []}, None, "", "", "")
        for label in ("策划", "QA", "Patch 模板", "客户端覆盖率地址", "测试需特别注意"):
            self.assertIn(label, str(error.exception))
        with self.assertRaises(t.TestReportError):
            t.build_fields("abc", INFO, None, "模板", "x", "y")

    def test_my_requests_parsing_and_save_result(self):
        client = t.Client(MagicMock())
        html = ("<table><tr class='a'><th><a href='http://xyq.pm.netease.com/v6/issues/828900'>828900</a></th>"
                "<th><a href=\"/testreport/preViewTestRequest?testRequestID=111\">x</a>"
                "<a href=\"/testreport/preViewTestRequest?testRequestID=111&re=1\">y</a></th></tr>"
                "<tr><th>表头</th></tr><tr><th><a href='/v6/issues/838743'>8</a></th>"
                "<th><a href='?testRequestID=222'>z</a></th></tr></table>")
        client._read = MagicMock(return_value=html)
        self.assertEqual(client.my_requests(), [{"redmineId": "828900", "testRequestID": "111"},
                                                {"redmineId": "838743", "testRequestID": "222"}])
        client._read = MagicMock(return_value='"1790135449544"')
        self.assertEqual(client.save({}), "1790135449544")
        client._read = MagicMock(return_value="<html>error</html>")
        with self.assertRaises(t.TestReportError):
            client.save({})

    def test_prepare_uses_root_issue_and_existing_records(self):
        client = MagicMock()
        client.redmine_info.side_effect = lambda issue: {**INFO, "subject": f"单{issue}"}
        client.my_requests.return_value = [{"redmineId": "838743", "testRequestID": "222"},
                                           {"redmineId": "838743", "testRequestID": "222"},
                                           {"redmineId": "1", "testRequestID": "333"}]
        client.get_request.return_value = EXISTING
        result = t.prepare(client, "838745")
        self.assertEqual(result["redmineId"], "838743")
        self.assertEqual(result["refreshed"]["sysName"], "单838743")
        self.assertEqual([e["testRequestID"] for e in result["existing"]], ["222"])
        self.assertEqual(result["existing"][0]["link"], t.preview_link("222"))

    def run_main(self, argv, client=None):
        """运行命令行；connect 被替换，返回 (退出码, 标准输出 JSON, 标准错误 JSON, connect mock)。"""
        out, err = io.StringIO(), io.StringIO()
        with patch.object(t, "connect", return_value=client) as connect, \
             patch.object(sys, "stdout", out), patch.object(sys, "stderr", err):
            code = t.main(argv)
        return (code, json.loads(out.getvalue()) if out.getvalue() else None,
                json.loads(err.getvalue()) if err.getvalue() else None, connect)

    def test_cli_validates_arguments_and_files_before_login(self):
        with tempfile.TemporaryDirectory() as directory:
            gbk = Path(directory) / "attention.html"
            gbk.write_bytes("<p>重点</p>".encode("gbk"))
            for argv, message in ((["prepare"], "--issue-id"), (["prepare", "--issue-id", "abc"], "--issue-id"),
                                  (["save"], "--redmine-id"), (["save", "--redmine-id", "8387a"], "--redmine-id"),
                                  (["save", "--redmine-id", "838743", "--test-request-id", "x"], "--test-request-id"),
                                  (["save", "--redmine-id", "838743", "--attention-file", str(gbk)], "UTF-8"),
                                  (["save", "--redmine-id", "838743"], "--root")):
                code, _, error, connect = self.run_main(argv)
                self.assertEqual(code, 1, argv)
                self.assertIn(message, error["error"])
                connect.assert_not_called()

    def test_update_requires_matching_request_and_never_falls_back_to_new(self):
        client = MagicMock()
        client.redmine_info.return_value = INFO
        argv = ["save", "--root", tempfile.gettempdir(), "--redmine-id", "838743", "--test-request-id", "1790135449544", "--patch", "模板"]
        for record in ({**EXISTING, "_id": "999"}, {**EXISTING, "redmineId": "1"}, {}):
            client.get_request.return_value = record
            code, _, error, _ = self.run_main(argv, client)
            self.assertEqual(code, 1)
            self.assertIn("1790135449544", error["error"])
        client.get_request.return_value = EXISTING
        code, result, _, _ = self.run_main(argv, client)
        self.assertEqual(code, 0)
        self.assertEqual((result["mode"], result["fields"]["testRequestID"]), ("更新", "1790135449544"))
        client.save.assert_not_called()
        api = t.Client(MagicMock())
        api._read = MagicMock(return_value="null")
        with self.assertRaises(t.TestReportError):
            api.get_request("1")

    def test_attention_appends_after_server_content(self):
        head = t.CLIENT_HEADING
        self.assertEqual(t.merge_attention("", "<p>客</p>"), (f"{head}\n<p>客</p>", ""))
        first, replaced = t.merge_attention("<p>服</p>", "<p>客1</p>")
        self.assertEqual((first, replaced), (f"<p>服</p>\n{head}\n<p>客1</p>", ""))
        # 再次保存只替换客户端部分；网页编辑器改写过分隔行的样式也能识别；文件自带分隔行时不重复。
        for current in (first, first.replace(head, '<p style="x"><b><span>以下为客户端补充</span></b><br></p>')):
            for new in ("<p>客2</p>", f"{head}\n<p>客2</p>"):
                self.assertEqual(t.merge_attention(current, new), (f"<p>服</p>\n{head}\n<p>客2</p>", "<p>客1</p>"))
        self.assertEqual(t.merge_attention(first, ""), (first, ""))
        self.assertEqual(t.merge_attention("<p>旧</p>", "<p>客</p>", replace=True), (f"{head}\n<p>客</p>", "<p>旧</p>"))
        with self.assertRaises(t.TestReportError):
            t.merge_attention("<p>服</p>", first)

    def test_save_keeps_server_attention_and_reports_replaced(self):
        client = MagicMock()
        client.redmine_info.return_value = INFO
        client.save.return_value = "1790135449544"
        server = "<div>服务端<a href='x'>链接</a></div>"
        client.get_request.return_value = {**EXISTING, "attition": f"{server}\n{t.CLIENT_HEADING}\n<p>旧</p>"}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "attention.html"
            argv = ["save", "--root", directory, "--redmine-id", "838743", "--test-request-id", "1790135449544", "--attention-file", str(path), "--no-ui-confirm", "--apply"]
            path.write_text("<p>新</p>", encoding="utf-8")
            code, result, _, _ = self.run_main(argv, client)
            self.assertEqual((code, result["attention_replaced"], result["attention_issues"]), (0, "<p>旧</p>", []))
            self.assertEqual(client.save.call_args.args[0]["attition"], f"{server}\n{t.CLIENT_HEADING}\n<p>新</p>")
            client.save.reset_mock()
            with patch.object(t, "linshi_gate", return_value=(["界面 A 还有临时图"], [])):
                self.assertIn("界面 A", self.run_main(argv, client)[2]["error"])  # 有临时图不保存
                self.assertEqual(self.run_main(argv[:-1], client)[1]["linshi"], ["界面 A 还有临时图"])  # 预览照常，列出来
            with patch.object(t, "ui_gate", return_value=(["HT 验收未验：A01"], [])):
                self.assertIn("A01", self.run_main(argv, client)[2]["error"])
                self.assertEqual(self.run_main(argv[:-1], client)[1]["ui"], ["HT 验收未验：A01"])
            client.save.assert_not_called()
            path.write_text("<div>新</div>", encoding="utf-8")
            self.assertEqual(self.run_main(argv, client)[0], 1)
            client.save.assert_not_called()

    FORM = ("""<select id="selected_uis" class="x"><option value='gzwzh'>W翁泽华</option></select>"""
            """<select id="selected_guis"><option value='wb.qiu01'>Q丘望文</option><option value='wb.qiu'>Q丘望文</option>"""
            """<option value='wb.chenxinyu05'>C陈心宇</option></select>""")

    def ui_client(self, info=INFO):
        """人员名单来自 FORM 的客户端 mock。"""
        api = t.Client(MagicMock())
        api._read = MagicMock(return_value=self.FORM)
        client = MagicMock()
        client.ui_people.side_effect = api.ui_people
        client.redmine_info.return_value = info
        client.save.return_value = "1790135449544"
        return client

    def test_ui_people_match_by_name_account_or_email(self):
        people = self.ui_client().ui_people()
        self.assertEqual(people["UI"], {"gzwzh": "翁泽华"})
        found, missing, ambiguous = t.match_people(people, ["翁泽华", "GZWZH@corp.netease.com", "wb.chenxinyu05@mesg.corp.netease.com", "没有", "丘望文"])
        self.assertEqual((found, missing), ({"UI": ["gzwzh"], "GUI": ["wb.chenxinyu05"]}, ["没有"]))
        self.assertIn("wb.qiu01、wb.qiu", ambiguous[0])
        api = t.Client(MagicMock())
        api._read = MagicMock(return_value="<html></html>")
        with self.assertRaises(t.TestReportError):
            api.ui_people()

    def test_prepare_lists_ui_candidates(self):
        client = self.ui_client({**INFO, "ui": ["ux@corp.netease.com", "gzwzh@corp.netease.com"]})
        client.my_requests.return_value = []
        self.assertEqual(t.prepare(client, "838745")["ui_candidates"],
                         {"UI": {"gzwzh": "翁泽华"}, "GUI": {}, "unmatched": ["ux@corp.netease.com"]})

    def test_ui_confirm_fields(self):
        people = {"UI": ["gzwzh"], "GUI": []}
        fields, decided = t.ui_confirm_fields(EXISTING, people, patch="模板")
        self.assertTrue(decided)
        self.assertEqual((fields["dutyUI"], fields["selfTest"], fields["uiTemplate"]), ('["gzwzh"]', "48", "模板"))
        self.assertEqual(fields["htTestDate"], (t.date.today() + t.HT_TEST_DELAY).isoformat())
        # 再次更新时没指定就保留页面上已填的内容；改为无需验收时一并清空，其余自测位不变。
        filled = {**EXISTING, "selfTest": "48", "dutyUI": ["gzwzh"], "dutyGUI": "", "htTestDate": "2027-01-06", "uiTemplate": "指令"}
        fields, decided = t.ui_confirm_fields(filled, patch="模板")
        self.assertEqual((decided, fields["dutyUI"], fields["selfTest"], fields["htTestDate"], fields["uiTemplate"]),
                         (True, '["gzwzh"]', "48", "2027-01-06", "指令"))
        fields, decided = t.ui_confirm_fields(filled, no_confirm=True, patch="模板")
        self.assertEqual((decided, fields["dutyUI"], fields["selfTest"], fields["htTestDate"], fields["uiTemplate"]), (True, "[]", "16", "", ""))
        self.assertFalse(t.ui_confirm_fields(None, patch="模板")[1])

    def test_save_requires_ui_decision(self):
        client = self.ui_client()
        client.get_request.return_value = EXISTING
        argv = ["save", "--root", tempfile.gettempdir(), "--redmine-id", "838743", "--test-request-id", "1790135449544"]
        self.assertFalse(self.run_main(argv, client)[1]["ui_confirm_decided"])
        for extra, message in (([], "--ui-person"), (["--ui-person", "没有"], "没有"), (["--ui-person", "丘望文"], "多个账号"),
                               (["--ui-person", "翁泽华", "--no-ui-confirm"], "只能选一个"),
                               (["--ui-person", "翁泽华", "--ht-test-date", "1月6日"], "YYYY-MM-DD")):
            self.assertIn(message, self.run_main([*argv, *extra, "--apply"], client)[2]["error"])
        client.save.assert_not_called()
        self.assertEqual(self.run_main([*argv, "--ui-person", "翁泽华", "--ht-test-date", "2027-01-06", "--apply"], client)[0], 0)
        saved = client.save.call_args.args[0]
        self.assertEqual((saved["dutyUI"], saved["htTestDate"], saved["uiTemplate"]), ('["gzwzh"]', "2027-01-06", "旧模板"))

    def test_attention_html_check(self):
        self.assertEqual(t.attention_issues("<p>回归慧根<br/>测一下<strong>蓝耗</strong></p><ul><li>a</li></ul>"), [])
        issues = t.attention_issues("<p>x</p></parameter><script>1</script>**重点** ``` {{x}} <!-- c -->")
        self.assertEqual(issues[:2], ["不允许的标签 <parameter>", "不允许的标签 <script>"])
        for label in ("代码块", "粗体", "占位符", "注释"):
            self.assertTrue(any(label in issue for issue in issues), label)

    def test_eros_redirect_whitelist(self):
        handler = eros_auth._redirects(t.SITE)()
        for url in ("http://auth.eros.nie.netease.com/oid_login", "https://login.netease.com/accounts/login/",
                    t.SITE + "/auth/after_login"):
            handler.redirect_request(MagicMock(get_method=lambda: "GET", headers={}, unredirected_hdrs={},
                                               get_full_url=lambda: url, data=None, origin_req_host="x",
                                               unverifiable=False), None, 302, "Found", {}, url)
        for url in ("http://newtestreport.eros.nie.netease.com/", "https://evil.example.com/",
                    "http://login.netease.com/", "https://user@login.netease.com/"):
            with self.assertRaises(eros_auth.LoginError):
                handler.redirect_request(None, None, 302, "Found", {}, url)


if __name__ == "__main__":
    unittest.main()
