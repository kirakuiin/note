"""经验库使用情况：每篇经验在多少个会话里真的被读过，列出该清理的。只读，不删不改。

用法：lessons.py report --root <项目> [--logs <目录>]... [--days 60]
从会话记录的工具调用里统计，不需要会话自己登记；只统计读，写过该文件的会话不算（写之前本来就要读）。
被读过不等于有用，没被读过的基本没用。
"""
import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import workspace

INDEX = "_index.md"
MAX_FILES, MAX_CHARS = 15, 20000      # 超过就先清理再新增
WRITERS = {"Write", "Edit", "MultiEdit", "apply_patch"}


def tool_calls(record):
    """(工具名, 参数文本)。Claude 和 Codex 的会话记录格式不同；工具返回和注入的规则文本不算。"""
    message = record.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    for item in content if isinstance(content, list) else []:
        if isinstance(item, dict) and item.get("type") == "tool_use":
            yield str(item.get("name")), json.dumps(item.get("input"), ensure_ascii=False)
    payload = record.get("payload")
    if isinstance(payload, dict) and payload.get("type") in ("function_call", "custom_tool_call"):
        yield str(payload.get("name")), str(payload.get("arguments") or payload.get("input") or "")


def usage(names, logs, since):
    """{文件名: [读过它的会话的最近时间]}。"""
    found = {name: [] for name in names}
    # 中文在记录里可能是原文、转义一层，或（Codex 的参数是 JSON 里套 JSON）转义两层
    markers = {name: {name.encode("utf-8"), json.dumps(name)[1:-1].encode("ascii"),
                      json.dumps(json.dumps(name))[3:-3].encode("ascii")} for name in names}
    for base in logs:
        for path in base.rglob("*.jsonl") if base.is_dir() else ():
            try:
                modified = path.stat().st_mtime
                data = path.read_bytes() if modified >= since else b""
            except OSError:
                continue
            present = [name for name in names if any(mark in data for mark in markers[name])]
            if not present:
                continue
            read, written = set(), set()
            for line in data.splitlines():
                if not any(mark in line for name in present for mark in markers[name]):
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                for tool, text in tool_calls(record) if isinstance(record, dict) else ():
                    hit = {name for name in present if name in text or json.dumps(name)[1:-1] in text}
                    (written if tool in WRITERS or "*** Begin Patch" in text else read).update(hit)
            for name in read - written:
                found[name].append(modified)
    return found


def report(directory, logs, days, now=None):
    now = now or time.time()
    files = sorted(path for path in directory.glob("*.md") if path.name != INDEX)
    used = usage([path.name for path in files], logs, now - days * 86400)
    index = (directory / INDEX).read_text(encoding="utf-8") if (directory / INDEX).is_file() else ""
    rows = []
    for path in files:
        stat = path.stat()
        age = int((now - getattr(stat, "st_birthtime", stat.st_ctime)) / 86400)
        reads, reasons = used[path.name], []
        if not reads and age >= days:
            reasons.append(f"{days} 天没有会话读过")
        if f"[[{path.stem}]]" not in index:
            reasons.append("索引里没有，会话找不到它")
        rows.append({"file": path.name, "chars": len(path.read_text(encoding="utf-8")), "age_days": age,
                     "read_sessions": len(reads),
                     "last_read": datetime.fromtimestamp(max(reads)).strftime("%Y-%m-%d") if reads else None,
                     "clean_up": reasons})
    total = sum(row["chars"] for row in rows)
    return {"lessons_dir": str(directory), "days": days, "files": len(rows), "chars": total,
            "over_limit": len(rows) > MAX_FILES or total > MAX_CHARS,
            "limit": {"files": MAX_FILES, "chars": MAX_CHARS},
            "lessons": sorted(rows, key=lambda row: (row["read_sessions"], -row["chars"]))}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    reporter = commands.add_parser("report", help="每篇经验的使用情况和清理建议（只读）")
    reporter.add_argument("--root", required=True)
    reporter.add_argument("--global-config", default=str(Path.home() / ".mhxy-workspace/config.json"))
    reporter.add_argument("--logs", action="append", default=[], help="额外的会话记录目录，如后台服务的数据目录")
    reporter.add_argument("--days", type=int, default=60)
    args = parser.parse_args(argv)
    try:
        value = workspace.load_config(args.root, args.global_config).get("lessons_dir")
        if not value or not Path(value).is_dir():
            raise workspace.WorkspaceError("没有配置经验库 lessons_dir，或目录不存在")
        logs = [Path.home() / ".claude/projects", Path.home() / ".codex/sessions", *map(Path, args.logs)]
        print(json.dumps(report(Path(value), logs, args.days), ensure_ascii=False, indent=2))
        return 0
    except (workspace.WorkspaceError, OSError) as error:
        print(json.dumps({"error": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
