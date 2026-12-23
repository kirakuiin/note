"""技能库查找：skill_libraries 配置校验和 skill-find 的匹配顺序。只用临时目录。"""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import workspace as w


def skill(library, folder, name=None, description=""):
    path = library / folder
    path.mkdir(parents=True)
    head = ["---", f"name: {name or folder}"]
    if "\n" in description:
        head += ["description: |", *(f"  {line}" for line in description.splitlines())]
    else:
        head.append(f"description: {description}")
    (path / "SKILL.md").write_text("\n".join(head + ["---", "# body", ""]), encoding="utf-8")


class SkillFindTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name)
        self.root = base / "project"
        self.root.mkdir()
        self.first, self.second = base / "lib1", base / "lib2"
        skill(self.first, "war-test", description="全托管跑测战斗表现")
        skill(self.first, "war-test-extra", description="别的")
        skill(self.first, "at-gm", description="反查 at 测试指令\n或 GM 指令")
        skill(self.second, "war_test", description="第二个库里同名")
        (self.first / "not-a-skill").mkdir()
        self.config = base / "config.json"
        self.config.write_text(json.dumps({"skill_libraries": f"{self.first};{self.second}"}), encoding="utf-8")

    def tearDown(self):
        self.temp.cleanup()

    def find(self, *words):
        return w.find_skills(self.root, self.config, list(words))

    def test_exact_name_first_then_library_order_then_contains(self):
        result = self.find("war-test")
        names = [(m["name"], m["match"]) for m in result["matches"]]
        self.assertEqual(names, [("war-test", "名字一致"), ("war_test", "名字一致"), ("war-test-extra", "名字包含")])
        self.assertTrue(result["matches"][0]["skill_md"].endswith("SKILL.md"))

    def test_keywords_match_multiline_description(self):
        result = self.find("GM", "指令")
        self.assertEqual([m["name"] for m in result["matches"]], ["at-gm"])
        self.assertEqual(result["matches"][0]["match"], "描述包含关键词")

    def test_missing_library_is_reported_not_fatal(self):
        self.config.write_text(json.dumps({"skill_libraries": f"{self.first};D:\\不存在的库"}), encoding="utf-8")
        result = self.find("at-gm")
        self.assertEqual(result["missing_libraries"], ["D:\\不存在的库"])
        self.assertEqual(result["matches"][0]["name"], "at-gm")

    def test_requires_configuration_and_words(self):
        with self.assertRaises(w.WorkspaceError):
            self.find()
        self.config.write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(w.WorkspaceError, "skill_libraries"):
            self.find("war-test")

    def test_config_validation(self):
        defaults = {"skill_libraries": None}
        w.validate_config({"skill_libraries": "D:\\a;E:\\b"}, defaults, "x")
        w.validate_config({"skill_libraries": None}, defaults, "x")
        for bad in ("relative\\dir", "D:\\a;;E:\\b", "", 3):
            with self.subTest(bad), self.assertRaises(w.WorkspaceError):
                w.validate_config({"skill_libraries": bad}, defaults, "x")


if __name__ == "__main__":
    unittest.main()
