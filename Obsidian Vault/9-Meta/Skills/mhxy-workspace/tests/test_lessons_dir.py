"""经验库位置由配置 lessons_dir 指定，skill 文件里不写旧目录和笔记库私有区的路径。"""
import json
import sys
import unittest
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))
import workspace as w  # noqa: E402


class LessonsDirTests(unittest.TestCase):
    def test_config_value(self):
        defaults = json.loads((SKILL / "config/defaults.json").read_text(encoding="utf-8"))
        self.assertIsNone(defaults["lessons_dir"])
        w.validate_config({"lessons_dir": "D:\\notes\\lessons"}, defaults, "x")
        with self.assertRaisesRegex(w.WorkspaceError, "lessons_dir"):
            w.validate_config({"lessons_dir": "notes/lessons"}, defaults, "x")

    def test_rules_use_config_instead_of_fixed_paths(self):
        block = (SKILL / "assets/managed-block.md").read_text(encoding="utf-8")
        self.assertIn("`lessons_dir`", block)
        for path in [SKILL / "assets/managed-block.md", SKILL / "SKILL.md", *(SKILL / "references").glob("*.md")]:
            text = path.read_text(encoding="utf-8")
            self.assertNotIn(".mhxy-workspace/lessons", text, path.name)
            self.assertNotIn("Vault/Netease", text.replace("\\", "/"), path.name)


if __name__ == "__main__":
    unittest.main()
