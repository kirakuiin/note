"""经验库使用统计：只认工具调用里的读，写过的会话、规则文本和工具返回不算。只用临时目录。"""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import lessons  # noqa: E402

DAY = 86400


def claude(tool, **value):
    return {"message": {"content": [{"type": "tool_use", "name": tool, "input": value}]}}


class LessonsReportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir, self.logs = Path(temp.name, "lib"), Path(temp.name, "logs")
        self.dir.mkdir()
        self.logs.mkdir()
        for name in ("协议", "特效", "打包"):
            (self.dir / f"{name}.md").write_text("正文", encoding="utf-8")
        (self.dir / "_index.md").write_text("- [[协议]]\n- [[特效]]\n", encoding="utf-8")
        (self.dir / "归档").mkdir()
        (self.dir / "归档/旧.md").write_text("旧", encoding="utf-8")

    def log(self, name, *records, ascii=False):
        path = self.logs / f"{name}.jsonl"
        path.write_text("\n".join(json.dumps(r, ensure_ascii=ascii) for r in records), encoding="utf-8")
        return path

    def rows(self, later=0):
        result = lessons.report(self.dir, [self.logs, self.logs / "不存在"], 60, now=time.time() + later * DAY)
        return result, {row["file"]: row for row in result["lessons"]}

    def test_counts_reads_only(self):
        self.log("a", claude("Read", file_path="D:/lib/协议.md"), claude("Read", file_path="D:/lib/协议.md"))
        self.log("b", {"payload": {"type": "function_call", "name": "shell", "arguments": json.dumps({"c": "cat 协议.md"})}}, ascii=True)
        self.log("c", claude("Read", file_path="D:/lib/特效.md"), claude("Edit", file_path="D:/lib/特效.md"))
        self.log("d", {"message": {"content": "规则里提到 特效.md"}},
                 {"message": {"content": [{"type": "tool_result", "content": "特效.md"}]}})
        result, rows = self.rows()
        self.assertEqual((rows["协议.md"]["read_sessions"], rows["特效.md"]["read_sessions"]), (2, 0))
        self.assertEqual((result["files"], result["over_limit"]), (3, False))       # 归档不算
        self.assertEqual(rows["特效.md"]["clean_up"], [])                              # 刚写的先观察
        self.assertIn("索引", rows["打包.md"]["clean_up"][0])

    def test_unread_after_period_is_flagged(self):
        recent = self.log("a", claude("Read", file_path="协议.md"))
        os.utime(recent, (time.time() + 50 * DAY,) * 2)
        _, rows = self.rows(later=61)
        self.assertEqual(rows["协议.md"]["clean_up"], [])
        self.assertIn("60 天", rows["特效.md"]["clean_up"][0])

    def test_over_limit(self):
        (self.dir / "协议.md").write_text("长" * lessons.MAX_CHARS, encoding="utf-8")
        self.assertTrue(self.rows()[0]["over_limit"])


if __name__ == "__main__":
    unittest.main()
