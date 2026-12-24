#!/usr/bin/env python3
"""检查本 skill 的说明文件：变长、重复、没人引用、引用失效。只读；`--tighten` 只会把已变短文件的上限收紧。

不自动删内容：脚本判断不了一段话还有没有用，只负责报出来，由会话改。tests/test_docs_check.py 会对真实文件跑一遍，
所以改完 skill 跑测试就会查到。上限在 config/docs-budget.json：没列出的文件用 default，要放宽只能手改并说明理由。
退出码：0 没问题；1 有问题。
"""
import argparse
import json
from pathlib import Path
import re
import sys

SKILL = Path(__file__).resolve().parents[1]
MIN_REPEAT = 30  # 两处一样的句子短于这个字数多是固定说法，不算重复
CROSS = re.compile(r"`?([\w-]+\.md)`?\)?「([^」]+)」")


def documents(root):
    """会话会读的说明；specs 只留档，不算。"""
    files = [root / "SKILL.md", *sorted((root / "references").glob("*.md")), *sorted((root / "assets").glob("*.md"))]
    return {f.relative_to(root).as_posix(): f.read_text(encoding="utf-8") for f in files if f.is_file()}


def load_budget(root):
    return json.loads((root / "config" / "docs-budget.json").read_text(encoding="utf-8"))


def sentences(text):
    text = re.sub(r"```.*?```", "", text, flags=re.S)  # 命令和格式示例允许重复
    for part in re.split(r"[。；\n]", text):
        part = re.sub(r"^[\s\-*|>\d.]+|\s+$", "", part)
        if len(part) >= MIN_REPEAT and "python " not in part:
            yield part


def check(root=SKILL):
    texts, budget, problems = documents(root), load_budget(root), []
    names = {Path(name).name: name for name in texts}
    for name, text in texts.items():
        limit = budget["files"].get(name, budget["default"])
        if len(text) > limit:
            problems.append(f"{name} 有 {len(text)} 字，上限 {limit}：先删掉没用的或改成脚本，再加新内容")
    places = {}
    for name, text in texts.items():
        for sentence in sentences(text):
            places.setdefault(sentence, set()).add(name)
    problems += [f"{'、'.join(sorted(found))} 重复：{sentence[:50]}" for sentence, found in places.items() if len(found) > 1]
    for name in (n for n in texts if n.startswith("references/")):
        if not any(Path(name).name in text for other, text in texts.items() if other != name):
            problems.append(f"{name} 没有别的说明指向它，会话读不到")
    for name, text in texts.items():
        for target, title in CROSS.findall(text):
            if target in names and not any(title in line for line in texts[names[target]].splitlines() if re.match(r"\s*(#|\*\*|[-*\d]+\.? \*\*)", line)):
                problems.append(f"{name} 指向的 {target}「{title}」不存在")
        for script in set(re.findall(r"<skill>/(scripts/[\w./-]+\.py)", text)):
            if not (root / script).is_file():
                problems.append(f"{name} 提到的 {script} 不存在")
    return problems


def tighten(root=SKILL):
    """已经变短的文件把上限降到现在的字数，降到 default 以下就去掉这一条。"""
    texts, budget = documents(root), load_budget(root)
    files = {n: min(limit, len(texts[n])) for n, limit in budget["files"].items() if n in texts}
    budget["files"] = {n: limit for n, limit in files.items() if limit > budget["default"]}
    (root / "config" / "docs-budget.json").write_text(json.dumps(budget, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return budget


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="检查 skill 说明文件的长度、重复和引用")
    parser.add_argument("--tighten", action="store_true", help="收紧已变短文件的上限")
    args = parser.parse_args(argv)
    result = {"budget": tighten()} if args.tighten else {}
    problems = check()
    print(json.dumps({"ok": not problems, **result, "problems": problems}, ensure_ascii=False, indent=1))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
