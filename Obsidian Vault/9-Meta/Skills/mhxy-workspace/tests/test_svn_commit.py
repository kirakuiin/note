"""定向提交的范围、失败语义和临时 SVN 仓库集成测试，不连接业务仓库。"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import svn_commit as commit  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
import svn_fixture  # noqa: E402

MESSAGE = "finish #844233 【全部服务器放出】指挥系统设置界面描述优化：保留字体并调整留白"
URL = "svn://example.test/products/wzimage/trunk"
REPOSITORY = "svn://example.test"
PREFIX = "/products/wzimage/trunk/"


def setUpModule():
    """整个文件都不连接易协作；需要版本的测试自行替换返回值。"""
    query = patch.object(commit.maintenance, "query_target_version", return_value=None)
    query.start()
    unittest.addModuleCleanup(query.stop)


class CommitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="svn commit ")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.message_file = self.root / "message.txt"
        self.message_file.write_text(MESSAGE, encoding="utf-8")
        (self.root / "a.py").write_text("x = 1", encoding="utf-8")
        (self.root / "new.txt").write_text("说明", encoding="utf-8")
        (self.root / "unrelated.py").write_text("x = 2", encoding="utf-8")
        self.statuses = {"a.py": {"item": "modified", "props": "none"},
                         "new.txt": {"item": "unversioned", "props": "none"}}
        self.changelists = {}
        self.kinds = {}
        self.calls = []
        self.commit_failure = None
        self.bad_log = False
        self.extra_log_path = False
        self.foreign = False
        self.commit_message_bytes = None
        self.last_targets = []

    def fake_svn(self, root, *args):
        self.calls.append(args)
        command = args[0]
        if command == "info":
            target = args[-1].removesuffix("@").removeprefix("./")
            tree = ET.Element("info")
            entry = ET.SubElement(tree, "entry", kind="dir" if target == "." else self.kinds.get(target, "file"))
            ET.SubElement(entry, "url").text = URL if target == "." else URL + "/" + target
            repository = ET.SubElement(entry, "repository")
            ET.SubElement(repository, "root").text = REPOSITORY
            wc_info = ET.SubElement(entry, "wc-info")
            ET.SubElement(wc_info, "wcroot-abspath").text = str(self.root / "external") if self.foreign and target != "." else str(self.root)
        elif command == "status":
            target = args[-1].removesuffix("@").removeprefix("./")
            tree = ET.Element("status")
            parent = ET.SubElement(tree, "target", path=target)
            if target in self.changelists:
                parent = ET.SubElement(tree, "changelist", name=self.changelists[target])
            entry = ET.SubElement(parent, "entry", path=target)
            ET.SubElement(entry, "wc-status", **self.statuses.get(target, {"item": "normal", "props": "none"}))
        elif command == "add":
            return b"Added new.txt"
        elif command == "log":
            tree = ET.Element("log")
            entry = ET.SubElement(tree, "logentry", revision="42")
            ET.SubElement(entry, "msg").text = "wrong message" if self.bad_log else MESSAGE
            paths = ET.SubElement(entry, "paths")
            for target in self.last_targets + (["unrelated.py"] if self.extra_log_path else []):
                ET.SubElement(paths, "path").text = PREFIX + target
        else:
            raise AssertionError(args)
        return ET.tostring(tree, encoding="utf-8")

    def fake_commit(self, root, *args):
        self.calls.append(("commit", *args))
        if isinstance(self.commit_failure, Exception):
            raise self.commit_failure
        if self.commit_failure:
            return subprocess.CompletedProcess(args, 1, b"", self.commit_failure.encode("utf-8"))
        self.commit_message_bytes = Path(args[args.index("-F") + 1]).read_bytes()
        self.last_targets = [target.removesuffix("@").removeprefix("./") for target in args[args.index("-F") + 2:]]
        return subprocess.CompletedProcess(args, 0, b"Committed revision 42.", b"")

    def submit(self, paths=None, apply=False):
        with patch.object(commit, "run_svn", side_effect=self.fake_svn), \
                patch.object(commit, "commit_process", side_effect=self.fake_commit):
            return commit.submit(self.root, paths or ["a.py", "new.txt"], self.message_file, apply)

    def test_known_formal_branch_names_and_dates(self):
        self.assertEqual(commit.branch_kind(URL), "trunk")
        for name in commit.workspace.PERIODIC_TYPES:
            with self.subTest(name=name):
                self.assertEqual(commit.branch_kind(f"svn://example.test/wzimage/branchs/2026_ship/{name}_2026_10_13"),
                                 "周期分支")
        self.assertEqual(commit.branch_kind("svn://example.test/wzimage/branchs/2026_dev/test"), "研发分支")
        # 周期分支一定带日期：_ship 下不带日期的类型名不是周期分支；_dev 之外的其他位置也不接受。
        for path in ("branchs/2026_ship/test_bugfix", "branchs/2026_ship/research", "branchs/2026_ship/test",
                     "branchs/2026_ship/zlp", "branchs/2026_ship/release2", "branchs/other/x", "tags/x",
                     "branchs/2026_dev/a/b"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                commit.branch_kind("svn://example.test/wzimage/" + path)

    def test_preview_is_read_only_and_reports_exact_selection(self):
        result = self.submit()
        self.assertNotIn("error", result)
        self.assertEqual(result["changed_count"], 2)
        self.assertEqual(result["will_add"], ["new.txt"])
        self.assertEqual([entry["path"] for entry in result["entries"]], ["a.py", "new.txt"])
        self.assertFalse(result["committed"])
        self.assertTrue(all(call[0] in ("info", "status") for call in self.calls))

    def test_apply_adds_only_selected_files_and_preserves_utf8_message(self):
        result = self.submit(apply=True)
        self.assertNotIn("error", result)
        self.assertTrue(result["committed"])
        self.assertTrue(result["verified"])
        self.assertEqual(result["revision"], 42)
        self.assertEqual(self.commit_message_bytes, MESSAGE.encode("utf-8"))
        self.assertEqual([call for call in self.calls if call[0] == "add"], [("add", "--depth", "empty", "./new.txt@")])
        self.assertEqual(self.last_targets, ["a.py", "new.txt"])

    def test_no_commit_env_allows_preview_but_refuses_apply(self):
        with patch.dict(commit.workspace.os.environ, {"MHXY_NO_COMMIT": "1"}):
            preview = self.submit()
            self.assertNotIn("error", preview)
            result = self.submit(apply=True)
        self.assertIs(result["committed"], False)
        self.assertIn("MHXY_NO_COMMIT", result["error"])
        self.assertFalse([call for call in self.calls if call[0] in ("add", "commit")])
        with patch.dict(commit.workspace.os.environ, {"MHXY_NO_COMMIT": "0"}):
            self.assertTrue(self.submit(apply=True)["committed"])

    def test_commit_removes_committed_files_from_review_mark(self):
        mark = self.root / ".mhxy-workspace" / "review-mark.json"
        mark.parent.mkdir()
        mark.write_text(json.dumps({"marked_at": "t", "files": {"a.py": "x", "new.txt": "y", "b.py": "z"}}),
                        encoding="utf-8")
        result = self.submit(apply=True)
        self.assertTrue(result["committed"] and result["verified"])
        self.assertNotIn("warnings", result)
        self.assertEqual(json.loads(mark.read_text(encoding="utf-8")), {"marked_at": "t", "files": {"b.py": "z"}})
        # 记录损坏只给警告，不影响已提交的结果。
        mark.write_text("[]", encoding="utf-8")
        result = self.submit(apply=True)
        self.assertTrue(result["committed"] and result["verified"])
        self.assertNotIn("error", result)
        self.assertIn("review 记录", result["warnings"][0])

    def submit_periodic(self, version, **options):
        """在 test_2026_12_22 上提交；version 是工单目标版本名或要抛出的异常。"""
        url = "svn://example.test/wzimage/branchs/2026_ship/test_2026_12_22"
        query = patch.object(commit.maintenance, "query_target_version",
                             **({"side_effect": version} if isinstance(version, Exception) else {"return_value": version}))
        with patch.dict(globals(), URL=url, PREFIX="/wzimage/branchs/2026_ship/test_2026_12_22/"), query:
            with patch.object(commit, "run_svn", side_effect=self.fake_svn), \
                    patch.object(commit, "commit_process", side_effect=self.fake_commit):
                return commit.submit(self.root, ["a.py", "new.txt"], self.message_file, **options)

    def test_version_mismatch_blocks_preview_and_apply(self):
        for apply in (False, True):
            with self.subTest(apply=apply):
                result = self.submit_periodic("2026-12-29维护内容", apply=apply)
                self.assertIs(result["committed"], False)
                self.assertIn("2026-12-29维护内容", result["error"])
                self.assertIn("test_2026_12_22", result["error"])
        self.assertFalse([call for call in self.calls if call[0] in ("add", "commit")])

    def test_version_match_override_and_query_failure(self):
        result = self.submit_periodic("2026-12-22维护内容", apply=True)
        self.assertTrue(result["committed"] and result["verified"])
        self.assertEqual(result["target_version"], "2026-12-22维护内容")
        self.assertNotIn("warnings", result)
        result = self.submit_periodic("2026-12-29维护内容", apply=True, allow_version_mismatch=True)
        self.assertTrue(result["committed"] and result["verified"])
        self.assertIn("--allow-version-mismatch", result["warnings"][0])
        result = self.submit_periodic(commit.maintenance.corp_login.LoginError("网络请求失败"), apply=True)
        self.assertTrue(result["committed"] and result["verified"])
        self.assertIn("网络请求失败", result["warnings"][0])

    def test_version_check_scope(self):
        check = commit.maintenance.check
        ship = "svn://example.test/wzimage/branchs/2026_ship/"
        with patch.object(commit.maintenance, "query_target_version", return_value="2026-12-29维护内容") as query:
            for url, message in ((URL, MESSAGE), ("svn://example.test/wzimage/branchs/2026_dev/x", "#1 标题"),
                                 (ship + "shiwan_2026_12_22", MESSAGE),
                                 (ship + "test_2026_12_22", "finish #816033 #跟测 bugfix %291271 #W某某 描述")):
                with self.subTest(url=url, message=message):
                    self.assertEqual(check(url, message), (None, None))
            query.assert_not_called()
            with self.assertRaises(commit.maintenance.VersionMismatch):
                check(ship + "release2_2026_12_22", MESSAGE)
            query.assert_called_once_with("844233")
        for version in (None, "项目研发内容", "长期维护内容"):
            with self.subTest(version=version), \
                    patch.object(commit.maintenance, "query_target_version", return_value=version):
                self.assertEqual(check(ship + "test_2026_12_22", MESSAGE), (version, None))

    def test_rejects_unsafe_or_unrelated_paths_without_writes(self):
        for path in (".", "../outside.py", str(self.root / "a.py"), "AGENTS.md", ".mhxy-workspace/cache.json", "data/table.py"):
            with self.subTest(path=path):
                self.calls.clear()
                result = self.submit([path], apply=True)
                self.assertIn("error", result)
                self.assertFalse(result["committed"])
                self.assertTrue(all(call[0] in ("info", "status") for call in self.calls))
        result = self.submit(["a.py", "./a.py"], apply=True)
        self.assertIn("重复", result["error"])

    def test_rejects_invalid_messages_without_any_svn_call(self):
        for message in ("", "finish #844233", "refs #844233 title", "finish #844233 auto commit: title"):
            with self.subTest(message=message):
                self.message_file.write_text(message, encoding="utf-8")
                result = self.submit(apply=True)
                self.assertIn("error", result)
                self.assertFalse(self.calls)

    def test_message_format_must_match_branch_kind(self):
        dev = "svn://example.test/products/wzimage/branchs/2026_dev/feature"
        cases = ((URL, "#844233 指挥系统：调整留白", "finish"),
                 (dev, MESSAGE, "不加 finish"))
        for url, message, expected in cases:
            with self.subTest(url=url), patch.dict(globals(), {"URL": url}):
                self.calls = []
                self.message_file.write_text(message, encoding="utf-8")
                result = self.submit(apply=True)
                self.assertIn(expected, result["error"])
                self.assertFalse(any(call[0] in ("add", "commit") for call in self.calls))

    def test_dev_branch_preview_and_apply(self):
        dev = "svn://example.test/products/wzimage/branchs/2026_dev/feature"
        message = "#844233 指挥系统设置界面描述优化：保留字体并调整留白"
        self.message_file.write_text(message, encoding="utf-8")
        with patch.dict(globals(), {"URL": dev, "PREFIX": "/products/wzimage/branchs/2026_dev/feature/",
                                    "MESSAGE": message}):
            preview = self.submit()
            self.assertNotIn("error", preview)
            self.assertEqual(preview["branch"]["kind"], "研发分支")
            result = self.submit(apply=True)
        self.assertNotIn("error", result)
        self.assertTrue(result["committed"] and result["verified"])
        self.assertEqual(self.commit_message_bytes, message.encode("utf-8"))

    def test_rejects_conflicts_missing_ignored_and_unchanged_files(self):
        for item in ("conflicted", "missing", "obstructed", "ignored", "normal"):
            with self.subTest(item=item):
                self.statuses["a.py"]["item"] = item
                self.calls.clear()
                result = self.submit(["a.py"], apply=True)
                self.assertIn("error", result)
                self.assertFalse(result["committed"])
                self.assertTrue(all(call[0] in ("info", "status") for call in self.calls))

    def test_rejects_external_workcopy_and_switched_file(self):
        self.foreign = True
        self.assertIn("error", self.submit(["a.py"], apply=True))
        self.foreign = False
        self.statuses["a.py"]["switched"] = "true"
        self.assertIn("error", self.submit(["a.py"], apply=True))

    def test_commit_failure_is_unknown_and_never_retried(self):
        for failure in ("svn: E170013: Unable to connect to a repository\nsvn: E730054: connection reset",
                        "svn: E155011: Commit failed (details follow):\nsvn: E170013: connection lost",
                        "svn: unexpected failure without code",
                        commit.precommit.SvnTimeout("svn commit 超过 3600 秒未结束")):
            with self.subTest(failure=str(failure)):
                self.calls.clear()
                self.commit_failure = failure
                result = self.submit(["a.py"], apply=True)
                self.assertIsNone(result["committed"])
                self.assertFalse(result["verified"])
                self.assertEqual(sum(call[0] == "commit" for call in self.calls), 1)
        self.assertIn("提交超时，结果不明，可能需要 cleanup", result["error"])

    def test_rejected_commit_reports_not_committed(self):
        for failure in ("svn: E155011: Commit failed (details follow):\nsvn: E155011: File 'a.py' is out of date\n"
                        "svn: E160028: File '/trunk/a.py' is out of date",
                        "svn: E165001: Commit failed (details follow):\nsvn: E165001: Commit blocked by pre-commit hook",
                        "svn: E200009: Commit failed (details follow):\nsvn: E200009: 'd' is not known to exist",
                        "svn: E155015: Commit failed (details follow):\nsvn: E155015: Aborting commit: remains in conflict",
                        commit.precommit.PrecheckError("svn 不可用：not found")):
            with self.subTest(failure=str(failure)):
                self.commit_failure = failure
                result = self.submit(["a.py"], apply=True)
                self.assertIs(result["committed"], False)
                self.assertIn("error", result)

    def test_rejects_ignore_on_commit_changelist_and_shows_other_changelists(self):
        self.changelists["a.py"] = "ignore-on-commit"
        result = self.submit(["a.py"], apply=True)
        self.assertIn("ignore-on-commit", result["error"])
        self.assertFalse(any(call[0] in ("add", "commit") for call in self.calls))
        self.changelists["a.py"] = "feature"
        result = self.submit(["a.py"])
        self.assertNotIn("error", result)
        self.assertEqual(result["entries"][0]["changelist"], "feature")

    def test_new_directories_are_committed_with_their_listed_files(self):
        (self.root / "dir" / "sub").mkdir(parents=True)
        (self.root / "dir" / "sub" / "f.py").write_text("x = 1", encoding="utf-8")
        self.kinds.update({"dir": "dir", "dir/sub": "dir"})
        # 已 add 的新目录：只提交，不再 add。
        self.statuses.update({"dir": {"item": "added", "props": "none"}, "dir/sub": {"item": "added", "props": "none"},
                              "dir/sub/f.py": {"item": "added", "props": "none"}})
        result = self.submit(["dir/sub/f.py"], apply=True)
        self.assertNotIn("error", result)
        self.assertEqual(result["new_dirs"], ["dir", "dir/sub"])
        self.assertEqual(self.last_targets, ["dir", "dir/sub", "dir/sub/f.py"])
        self.assertFalse(any(call[0] == "add" for call in self.calls))
        # 未纳管的新目录：其下 svn 查不到状态，父目录先于子目录和文件逐个 add。
        self.calls.clear()
        self.statuses["dir"] = {"item": "unversioned", "props": "none"}
        self.statuses.pop("dir/sub")
        self.statuses.pop("dir/sub/f.py")
        result = self.submit(["dir/sub/f.py", "a.py"], apply=True)
        self.assertNotIn("error", result)
        self.assertEqual(result["will_add"], ["dir", "dir/sub", "dir/sub/f.py"])
        self.assertEqual([call[-1] for call in self.calls if call[0] == "add"],
                         ["./dir@", "./dir/sub@", "./dir/sub/f.py@"])
        self.assertEqual(self.last_targets, ["dir", "dir/sub", "dir/sub/f.py", "a.py"])
        self.assertFalse(any(call[0] == "status" and call[-1].startswith("./dir/") for call in self.calls))

    def test_rejects_files_under_deleted_replaced_or_propset_directories(self):
        (self.root / "dir").mkdir()
        (self.root / "dir" / "f.py").write_text("x = 1", encoding="utf-8")
        self.statuses["dir/f.py"] = {"item": "added", "props": "none"}
        for status, expected in (({"item": "deleted", "props": "none"}, "目录删除"),
                                 ({"item": "replaced", "props": "none"}, "replaced"),
                                 ({"item": "added", "props": "modified"}, "目录属性")):
            with self.subTest(status=status):
                self.calls.clear()
                self.statuses["dir"] = status
                result = self.submit(["dir/f.py"], apply=True)
                self.assertIn(expected, result["error"])
                self.assertIs(result["committed"], False)
                self.assertFalse(any(call[0] in ("add", "commit") for call in self.calls))

    def test_deleted_directory_reports_directory_rule(self):
        self.statuses["olddir"] = {"item": "deleted", "props": "none"}
        self.kinds["olddir"] = "dir"
        result = self.submit(["olddir"], apply=True)
        self.assertIn("目录删除由用户自行提交", result["error"])

    def test_log_failure_preserves_committed_revision_without_retry(self):
        for mode in ("bad_log", "extra_log_path"):
            with self.subTest(mode=mode):
                self.calls.clear()
                setattr(self, mode, True)
                result = self.submit(["a.py"], apply=True)
                self.assertTrue(result["committed"])
                self.assertEqual(result["revision"], 42)
                self.assertFalse(result["verified"])
                self.assertIn("error", result)
                self.assertEqual(sum(call[0] == "commit" for call in self.calls), 1)
                setattr(self, mode, False)


@svn_fixture.requires_svn
class LocalRepositoryTests(unittest.TestCase):
    def test_real_dev_branch_commit(self):
        with tempfile.TemporaryDirectory(prefix="svn dev commit ") as directory:
            base = Path(directory).resolve()
            repository, seed, root = base / "repository", base / "seed", base / "working copy"
            seed.mkdir()
            (seed / "a.py").write_text("x = 1", encoding="utf-8")
            subprocess.run(["svnadmin", "create", str(repository)], check=True, capture_output=True)
            url = repository.as_uri() + "/wzimage/branchs/2026_dev/feature"
            subprocess.run(["svn", "import", str(seed), url, "-m", "seed", "--non-interactive"],
                           check=True, capture_output=True)
            subprocess.run(["svn", "checkout", url, str(root), "--non-interactive"], check=True, capture_output=True)
            (root / "a.py").write_text("x = 2", encoding="utf-8")
            message_file = base / "message.txt"
            message_file.write_text(MESSAGE, encoding="utf-8")
            rejected = commit.submit(root, ["a.py"], message_file, apply=True)
            self.assertIn("不加 finish", rejected["error"])
            self.assertIs(rejected["committed"], False)
            message = "#844233 指挥系统：调整留白"
            message_file.write_text(message, encoding="utf-8")
            preview = commit.submit(root, ["a.py"], message_file)
            self.assertNotIn("error", preview, preview)
            self.assertEqual(preview["branch"]["kind"], "研发分支")
            result = commit.submit(root, ["a.py"], message_file, apply=True)
            self.assertNotIn("error", result, result)
            self.assertTrue(result["committed"] and result["verified"])
            log = subprocess.run(["svn", "log", "--xml", "-r", str(result["revision"]), url, "--non-interactive"],
                                 check=True, capture_output=True).stdout
            self.assertEqual(ET.fromstring(log).findtext(".//msg"), message)

    def test_real_preview_commit_delete_and_unselected_changes(self):
        with tempfile.TemporaryDirectory(prefix="svn commit integration ") as directory:
            base = Path(directory).resolve()
            repository = base / "repository"
            root = base / "working copy"
            subprocess.run(["svnadmin", "create", str(repository)], check=True, capture_output=True)
            url = repository.as_uri() + "/wzimage/trunk"
            subprocess.run(["svn", "mkdir", "--parents", url, "-m", "setup", "--non-interactive"], check=True, capture_output=True)
            subprocess.run(["svn", "checkout", url, str(root), "--non-interactive"], check=True, capture_output=True)
            message_file = base / "message.txt"
            message_file.write_text(MESSAGE, encoding="utf-8")
            names = ["-a@名字.py", "unrelated.py", "deleted.py"]
            for name in names:
                (root / name).write_text("x = 1", encoding="utf-8")
            seeded = commit.submit(root, names, message_file, apply=True)
            self.assertNotIn("error", seeded, seeded)
            self.assertTrue(seeded["verified"])
            for name in names[:2]:
                (root / name).write_text("x = 2", encoding="utf-8")
            (root / "new.txt").write_text("中文说明", encoding="utf-8")
            subprocess.run(["svn", "delete", "./deleted.py@", "--non-interactive"], cwd=root, check=True, capture_output=True)
            selected = [names[0], "new.txt", "deleted.py"]
            preview = commit.submit(root, selected, message_file)
            self.assertNotIn("error", preview, preview)
            before = subprocess.run(["svn", "status", "--xml", "--non-interactive"], cwd=root, check=True, capture_output=True).stdout
            self.assertEqual(ET.fromstring(before).find(".//entry[@path='new.txt']/wc-status").get("item"), "unversioned")
            result = commit.submit(root, selected, message_file, apply=True)
            self.assertNotIn("error", result, result)
            self.assertTrue(result["verified"])
            self.assertEqual(result["revision"], seeded["revision"] + 1)
            after = ET.fromstring(subprocess.run(["svn", "status", "--xml", "--non-interactive"], cwd=root, check=True, capture_output=True).stdout)
            self.assertEqual([entry.get("path") for entry in after.findall(".//entry")], ["unrelated.py"])

            # 新目录随清单中的文件一起提交：已 add 的和未纳管的嵌套目录都行，目录里没列出的文件不带上。
            svn = lambda *args: subprocess.run(["svn", *args, "--non-interactive"], cwd=root, check=True, capture_output=True)
            (root / "newdir").mkdir()
            (root / "newdir" / "f.py").write_text("x = 1", encoding="utf-8")
            (root / "plain" / "sub").mkdir(parents=True)
            (root / "plain" / "sub" / "g.py").write_text("x = 1", encoding="utf-8")
            (root / "plain" / "skip.txt").write_text("x", encoding="utf-8")
            svn("add", "--depth", "empty", "newdir")
            result = commit.submit(root, ["newdir/f.py", "plain/sub/g.py"], message_file, apply=True)
            self.assertNotIn("error", result, result)
            self.assertTrue(result["verified"], result)
            self.assertEqual(result["new_dirs"], ["newdir", "plain", "plain/sub"])
            left = ET.fromstring(svn("status", "--xml").stdout)
            self.assertEqual(sorted(entry.get("path").replace("\\", "/") for entry in left.findall(".//entry")),
                             ["plain/skip.txt", "unrelated.py"])
            # 已删除的上级目录仍交给用户。
            svn("delete", "newdir")
            rejected = commit.submit(root, ["newdir/f.py"], message_file, apply=True)
            self.assertIn("error", rejected)
            self.assertIs(rejected["committed"], False)
            svn("revert", "--depth", "infinity", "newdir")

            # ignore-on-commit 中的文件不能被显式路径带进提交。
            svn("changelist", "ignore-on-commit", "unrelated.py")
            rejected = commit.submit(root, ["unrelated.py"], message_file, apply=True)
            self.assertIn("ignore-on-commit", rejected["error"])
            svn("changelist", "--remove", "unrelated.py")

            # 版本过旧：仓库被另一个工作副本推进后，提交被拒绝，committed 为 false。
            other = base / "other copy"
            svn("checkout", url, str(other))
            (other / "unrelated.py").write_text("x = 3", encoding="utf-8")
            pushed = commit.submit(other, ["unrelated.py"], message_file, apply=True)
            self.assertTrue(pushed["verified"], pushed)
            stale = commit.submit(root, ["unrelated.py"], message_file, apply=True)
            self.assertIs(stale["committed"], False, stale)
            self.assertIn("E155011", stale["error"])


@svn_fixture.requires_svn
class PrefabTests(unittest.TestCase):
    """资源工作副本 _test：只接受 ui/、ui_ht/ 下的 prefab，说明不带 finish。"""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="svn-prefab-")
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        repository = svn_fixture.Repository(self.base)
        repository.import_tree({"readme.txt": "x"}, "xyq-res/xyq/xyq_test")
        self.root = repository.checkout("xyq-res/xyq/xyq_test", self.base / "_test")
        (self.root / "ui").mkdir()
        for name in ("a.mhprefab", "other.mhprefab", "b.png"):
            (self.root / "ui" / name).write_text("{}", encoding="utf-8")
        self.message = self.base / "message.txt"
        self.message.write_text("#905514 光效修复：调整坐标", encoding="utf-8")

    def test_commits_listed_prefab_only(self):
        result = commit.submit(self.root, ["ui/a.mhprefab"], self.message, apply=True)
        self.assertNotIn("error", result, result)
        self.assertTrue(result["verified"])
        self.assertEqual((result["branch"]["kind"], result["new_dirs"]), ("资源目录", ["ui"]))
        left = svn_fixture.svn("status", cwd=self.root).stdout.decode()
        self.assertIn("other.mhprefab", left)
        self.assertNotIn("a.mhprefab", left)

    def test_rejects_other_files_and_finish(self):
        self.assertIn(".mhprefab", commit.submit(self.root, ["ui/b.png"], self.message)["error"])
        self.message.write_text("finish #905514 光效修复：调整坐标", encoding="utf-8")
        self.assertIn("不加 finish", commit.submit(self.root, ["ui/a.mhprefab"], self.message)["error"])

    def test_resource_urls(self):
        for url in ("svn://h/xyq-res/xyq/xyq_release2", "svn://h/svn/products/xy1/share/patch/branchs/2026_dev/wzw_x/_test"):
            self.assertEqual(commit.branch_kind(url), "资源目录")
        for url in ("svn://h/xyq-res/xyq/branches/xyq_all_res", "svn://h/share/patch/branchs/2026_dev/wzw_x/_testhd"):
            with self.assertRaises(ValueError):
                commit.branch_kind(url)


if __name__ == "__main__":
    unittest.main()
