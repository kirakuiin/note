"""docs_check：真实说明文件不能有问题；检查规则用临时目录测。"""
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import docs_check as d


def test_real_documents_are_clean():
    assert d.check() == []


@pytest.fixture
def skill(tmp_path):
    for folder in ("references", "assets", "config", "scripts"):
        (tmp_path / folder).mkdir()
    (tmp_path / "config" / "docs-budget.json").write_text(json.dumps({"default": 200, "files": {}}), encoding="utf-8")

    def write(name, text):
        (tmp_path / name).write_text(text, encoding="utf-8")
    write("SKILL.md", "见 references/a.md 和 a.md「流程」。")
    write("references/a.md", "# 甲\n\n## 流程\n")
    return tmp_path, write


def test_finds_each_problem(skill):
    root, write = skill
    assert d.check(root) == []
    same = "这一句话在两个文件里一字不差地写了两遍，以后改了一处就会忘记另一处还没有改"
    write("references/a.md", f"# 甲\n\n{same}。\n" + "长" * 200)
    write("references/b.md", f'- {same}\n`python "<skill>/scripts/none.py"`\n')
    problems = "\n".join(d.check(root))
    for expected in ("a.md 有", "重复：这一句话", "b.md 没有别的说明指向它", "「流程」不存在", "scripts/none.py 不存在"):
        assert expected in problems


def test_tighten_only_lowers(skill):
    root, write = skill
    budget = {"default": 200, "files": {"references/a.md": 900, "references/b.md": 250, "references/gone.md": 500}}
    (root / "config" / "docs-budget.json").write_text(json.dumps(budget), encoding="utf-8")
    write("references/a.md", "长" * 300)
    write("references/b.md", "长" * 400)
    assert d.tighten(root)["files"] == {"references/a.md": 300, "references/b.md": 250}
    write("references/a.md", "短")
    assert d.tighten(root)["files"] == {"references/b.md": 250}
