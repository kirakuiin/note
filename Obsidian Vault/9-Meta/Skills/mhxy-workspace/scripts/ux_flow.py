#!/usr/bin/env python3
"""从策划文案和交互稿到提测的主控：排步骤、生成给各执行者的任务、检查产物、记录用户确认。用法见 references/ux-flow.md。

  init     建 `流程.json`（计划，主会话填模块）；进度在 `流程状态.json`，只由本脚本写。
  status   现在能做哪些、等用户确认什么。
  task     生成某一步的任务文件，并标成进行中。
  done     检查这一步的产物，通过才标成完成。
  confirm  记录用户的确认；确认文档时锁定验收标准。
  reset    退回某一步重做，后面依赖它的确认一并作废。

步骤名：PC/需求、PC/标准、PC/界面/<模块>、PC/代码/<模块>、PC/验收，HT 同样。确认点：PC/文档、PC/界面、PC/验收。
退出码：0 成功；1 失败或检查没通过。
"""
import argparse
import ast
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ux_accept as accept  # noqa: E402
import ux_need as need  # noqa: E402
import ux_prefab as prefab  # noqa: E402
import ux_split as ux  # noqa: E402
import ux_style as style  # noqa: E402
import workspace  # noqa: E402

PAGES = ("PC", "HT")
SKILL = Path(__file__).resolve().parents[1]
RUNNING, FINISHED = "进行中", "完成"
GUIDES = ("mh-ui-code-guide", "mhprefab-runtime-naming")  # 技能库里写界面代码要看的


class Flow:
    def __init__(self, root, global_config, link):
        self.link, self.global_arg = link, str(global_config)
        self.key, _ = ux.parse_link(link)
        self.root, personal, config = workspace.paths(root, global_config)
        workspace.require_initialized(self.root)
        self.folder = personal / "figma" / self.key
        self.cached = (config.parent / "figma-cache" / self.key / "file.json").is_file()
        self.plan = self.read("流程.json")
        self.state = self.read("流程状态.json") or {"steps": {}, "confirmed": {}}

    def read(self, name):
        path = self.folder / name
        try:
            return json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else None
        except ValueError as error:
            raise ux.UxError(f"{name} 不是合法 JSON：{error}") from None

    def write(self, name, value):
        workspace.atomic_write(self.folder / name, json.dumps(value, ensure_ascii=False, indent=1).encode("utf-8"))

    def args(self, page, **more):
        return argparse.Namespace(root=str(self.root), global_config=self.global_arg, link=self.link, page=page, **more)

    @property
    def docs(self):
        return Path(self.plan["docs"])

    def module(self, ident):
        found = next((m for m in self.plan["modules"] if m["id"] == ident), None)
        if found is None:
            raise ux.UxError(f"没有模块 {ident}")
        return found

    def part(self, page, ident):
        return self.module(ident).get(page) or {}


# ---------- 排步骤 ----------

def plan_problems(flow):
    """计划有没有写错：依赖成环、能同时做的模块改同一个文件、目录不存在。"""
    modules, problems = {m["id"]: m for m in flow.plan["modules"]}, []

    def upstream(ident, seen=()):
        if ident in seen:
            problems.append(f"模块依赖成环：{'、'.join(seen)}")
            return set()
        after = [a for a in modules[ident].get("after", []) if a in modules]
        return set(after).union(*(upstream(a, (*seen, ident)) for a in after))
    problems += [f"模块 {m['id']} 依赖的 {a} 不存在" for m in modules.values() for a in m.get("after", []) if a not in modules]
    above = {i: upstream(i) for i in modules}
    for page in flow.plan["pages"]:
        for i, one in enumerate(flow.plan["modules"]):
            for other in flow.plan["modules"][i + 1:]:
                a, b = one["id"], other["id"]
                shared = set((one.get(page) or {}).get("prefabs", [])) & set((other.get(page) or {}).get("prefabs", []))
                if a not in above[b] and b not in above[a]:
                    shared |= set((one.get(page) or {}).get("code", [])) & set((other.get(page) or {}).get("code", []))
                if shared:
                    problems.append(f"{page} 的模块 {a} 和 {b} 都要改 {'、'.join(sorted(shared))}：合并模块，或用 after 排先后")
        for module in flow.plan["modules"]:
            folder = (module.get(page) or {}).get("dir")
            if folder and not Path(folder).is_dir():
                problems.append(f"{page} 的模块 {module['id']} 的界面目录不存在：{folder}")
    return list(dict.fromkeys(problems))


def steps(flow):
    """全部步骤和前置：{步骤: [前置步骤或确认点]}；确认点以“确认:”开头。"""
    result, previous = {}, []
    for page in flow.plan["pages"]:
        result[f"{page}/需求"], result[f"{page}/标准"] = list(previous), list(previous)
        modules = [m for m in flow.plan["modules"] if m.get(page)]
        for m in modules:
            if m[page].get("prefabs"):
                result[f"{page}/界面/{m['id']}"] = [f"确认:{page}/文档"]
            if m[page].get("code"):
                result[f"{page}/代码/{m['id']}"] = [f"确认:{page}/文档", *([f"确认:{page}/界面"] if any(x[page].get("prefabs") for x in modules) else []),
                                                  *(f"{page}/代码/{a}" for a in m.get("after", []) if flow.part(page, a).get("code"))]
        built = [s for s in result if s.startswith((f"{page}/界面/", f"{page}/代码/"))]
        result[f"{page}/验收"] = [f"确认:{page}/文档", *built]
        previous = [f"确认:{page}/验收"]
    return result


def gates(flow):
    """确认点：{名字: 要先完成的步骤}。"""
    found = {}
    for page in flow.plan["pages"]:
        found[f"{page}/文档"] = [f"{page}/需求", f"{page}/标准"]
        screens = [s for s in steps(flow) if s.startswith(f"{page}/界面/")]
        if screens:
            found[f"{page}/界面"] = screens
        found[f"{page}/验收"] = [f"{page}/验收"]
    return found


def docs_print(flow, page):
    """需求文档内容的指纹，确认之后变了要重新确认。"""
    texts = [p.read_bytes() for p in need.documents(flow.docs, page)]
    return hashlib.sha256(b"\0".join(texts)).hexdigest()[:16]


def confirmed(flow, gate):
    """文档确认之后内容变了就不算确认；HT 依赖 PC，PC 的条目变了 HT 也要重新确认。"""
    record, page = flow.state["confirmed"].get(gate), gate.split("/")[0]
    if not record or not gate.endswith("/文档"):
        return bool(record)
    return record.get("docs") == docs_print(flow, page) and (page != "HT" or record.get("pc_items") == need.snapshot(need.documents(flow.docs, "PC")))


def finished(flow, step):
    return flow.state["steps"].get(step, {}).get("status") == FINISHED


def missing(flow, step):
    """还差哪些前置。"""
    return [d for d in steps(flow)[step] if not (confirmed(flow, d[3:]) if d.startswith("确认:") else finished(flow, d))]


def status(flow):
    problems = plan_problems(flow)
    every, running, ready = steps(flow), [], []
    for step in every:
        now = flow.state["steps"].get(step, {}).get("status")
        if now == RUNNING:
            running.append(step)
        elif now != FINISHED and not missing(flow, step):
            ready.append(step)
    busy = [s for s in running if "/界面/" in s]
    screens = [s for s in ready if "/界面/" in s]
    ready = [s for s in ready if s not in screens] + ([] if busy else screens[:1])  # 界面编辑器只有一个，一次只做一个
    waiting = [g for g, before in gates(flow).items() if all(finished(flow, s) for s in before) and not confirmed(flow, g)]
    changed = [g for g in waiting if g in flow.state["confirmed"]]
    result = {"ready": ready, "running": running, "wait_user": waiting, "done": [s for s in every if finished(flow, s)],
              "todo": [s for s in every if not finished(flow, s) and s not in running and s not in ready]}
    if changed:
        result["changed_after_confirm"] = changed
        if "HT/文档" in changed:
            result["pc_changed"] = need.outdated(need.items(need.documents(flow.docs, "HT"))[0], need.documents(flow.docs, "PC"),
                                                 flow.state["confirmed"]["HT/文档"]["pc_items"])
    documented = any(g.endswith("/文档") for g in waiting)
    if documented and not flow.plan["modules"]:
        problems.append("还没分模块：按需求文档填 流程.json 的 modules，和文档一起给用户确认")
    if all(confirmed(flow, g) for g in gates(flow)) and flow.plan["modules"]:
        result["next"] = "全部确认，可以走提交和提测"
    return {**result, "problems": problems}


# ---------- 任务 ----------

def command(script, flow, page, *more):
    return " ".join([f'python -X utf8 "{SKILL / "scripts" / script}"', *more, f'--root "{flow.root}"', f'--link "{flow.link}"', f"--page {page}"])


def make_task(flow, step):
    """给执行者的任务：只写这一步要的输入、产物、检查和边界；做法在 references 里。"""
    page, stage, *rest = step.split("/")
    refs = SKILL / "references"
    draft = [str(flow.folder / "稿子拆分.md")]
    if stage == "需求":
        lines = [f"写 {page} 的需求文档，放进 {flow.docs}，按 ux-doc.md「需求文档」的写法。只看策划文案和稿子，不看工程、prefab 和代码。",
                 f"说明区的贴图也要看：先运行 {command('ux_accept.py', flow, page, 'images')} 得到每个画板的图，逐张看。",
                 f"写完运行检查，改到通过：{command('ux_need.py', flow, page)} --docs \"{flow.docs}\""]
        if page == "HT":
            lines.insert(1, "先读同目录的 PC 需求文档；HT 文档名以 HT 开头，只写和 PC 的差异，按 PC 条目编号引用。不改 PC 文档。")
        files = [str(refs / "ux-doc.md"), *draft, *flow.plan.get("brief", [])]
        return {"instructions": "\n".join(lines), "references": files, "write_dirs": [str(flow.docs)]}
    if stage == "标准":
        lines = [f"写 {page} 的验收条目 {flow.folder / f'验收-{page}.json'}，按 ux-accept.md「生成」和「条目字段」。只根据稿子写，不看代码，也不看需求文档：两份各写各的，才能互相查出漏读。",
                 f"先运行 {command('ux_accept.py', flow, page, 'images')} 得到画板图，逐张看。",
                 f"写完运行检查，改到通过；不加 --lock：{command('ux_accept.py', flow, page, 'build')}"]
        if page == "HT":
            lines.insert(1, "和 PC 相同的规则在互通端也要验，条目按触屏操作写。")
        return {"instructions": "\n".join(lines), "references": [str(refs / "ux-accept.md"), *draft], "write_dirs": [str(flow.folder)]}
    if stage not in ("界面", "代码"):
        raise ux.UxError(f"{step} 由主会话按 ux-accept.md「执行」做，不生成任务")
    module, part = flow.module(rest[0]), flow.part(page, rest[0])
    docs = [str(p) for p in need.documents(flow.docs, page) if page == "HT" or p.stem.split("_")[0] in module["units"]]
    if page == "HT":
        docs += [str(p) for p in need.documents(flow.docs, "PC") if p.stem.split("_")[0] in module["units"]]
    units = "、".join(module["units"])
    if stage == "界面":
        sources = "；".join(f"{k} 来自 {v}" for k, v in (part.get("sources") or {}).items()) or "全部新做"
        lines = [f"做 {page} 模块“{module['title']}”（需求单元 {units}）的界面，放进 {part['dir']}：{'、'.join(part['prefabs'])}。来源：{sources}。按 ux-prefab.md 做。",
                 "只改上面列出的 prefab 和它们自己的子面板；不提交，不动其他界面和线上来源。",
                 f"写完运行结构检查，改到通过：python -X utf8 \"{SKILL / 'scripts/ux_prefab.py'}\" check --dir \"{part['dir']}\" --only {' '.join(part['prefabs'])}",
                 f"再比样式，处理自己这几个 prefab 的差异：{command('ux_style.py', flow, page)}"]
        if page == "HT":
            other = flow.part("PC", rest[0]).get("dir")
            lines.insert(1, f"业务代码和 PC 共用，控件名、类型和层级要和 PC 工程 {other} 里的一致；缺了会报错的用检查命令加 --pc \"{other}\" 查。")
        return {"instructions": "\n".join(lines), "references": [str(refs / "ux-prefab.md"), *docs],
                "write_dirs": [part["dir"], str(flow.folder)], "mcp_tools": {"neox-editor": part["editor_tools"]} if part.get("editor_tools") else {}}
    code = [str(flow.root / f) for f in part["code"]]
    guides = [str(p) for name in GUIDES for library in workspace.skill_libraries(workspace.load_config(str(flow.root), flow.global_arg))
              if (p := library / name / "SKILL.md").is_file()]
    lines = [f"实现 {page} 模块“{module['title']}”（需求单元 {units}），界面在 {part.get('dir') or flow.part('PC', rest[0]).get('dir')}。",
             "只改 files 列出的文件；别的模块正由其他人同时改。要动公共代码、协议或别的文件就停下，写进 questions。",
             "控件名以 prefab 为准，不猜。需求文档里标“待确认”的不自己定。写完检查语法，没在客户端验过的写进 unverified。"]
    if page == "HT":
        lines.insert(1, "业务逻辑沿用 PC 已有的代码，只补互通端不同的操作和显示，不改 PC 的行为。")
    return {"instructions": "\n".join(lines), "references": [str(refs / "engineering-principles.md"), *guides, *docs], "files": code,
            "write_dirs": sorted({str(Path(f).parent) for f in code})}


def task(flow, step):
    if step not in steps(flow):
        raise ux.UxError(f"没有这一步：{step}；可用：{'、'.join(steps(flow))}")
    if problems := plan_problems(flow):
        raise ux.UxError("；".join(problems))
    if left := missing(flow, step):
        raise ux.UxError(f"{step} 还不能开始，差：{'、'.join(left)}")
    busy = [s for s, v in flow.state["steps"].items() if v.get("status") == RUNNING and "/界面/" in s and s != step]
    if "/界面/" in step and busy:
        raise ux.UxError(f"界面编辑器只有一个，先等 {busy[0]} 做完")
    content = make_task(flow, step)
    if "/需求" in step:
        flow.docs.mkdir(parents=True, exist_ok=True)
    folder = flow.folder / "任务"
    folder.mkdir(exist_ok=True)
    path = folder / (step.replace("/", "-") + ".json")
    workspace.atomic_write(path, json.dumps(content, ensure_ascii=False, indent=1).encode("utf-8"))
    flow.state["steps"][step] = {"status": RUNNING, "at": now()}
    flow.write("流程状态.json", flow.state)
    return {"task": str(path), "start": f'python -X utf8 "{SKILL / "scripts/codex_cli.py"}" start --root "{flow.root}" --kind build --task-file "{path}"'}


# ---------- 检查和确认 ----------

def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def inspect(flow, step):
    """检查这一步的产物，返回 (问题, 给主会话看的摘要)。"""
    page, stage, *rest = step.split("/")
    if stage == "需求":
        _, folder, boards, same = need.load_boards(str(flow.root), flow.global_arg, flow.link, page)
        result = need.check(boards, flow.docs, page, [*need.read_skip(folder, page), *same])
        return result["problems"], {k: result[k] for k in ("files", "items", "open_questions") if result.get(k)}
    if stage == "标准":
        result = accept.run(flow.args(page, action="build", lock=False))
        return result.get("problems", []), {k: result[k] for k in ("report", "items") if k in result}
    if stage == "界面":
        part = flow.part(page, rest[0])
        absent = [p for p in part["prefabs"] if not (Path(part["dir"]) / f"{p}.mhprefab").is_file()]
        if absent:
            return [f"没有做：{'、'.join(absent)}"], {}
        pc = flow.part("PC", rest[0]) if page == "HT" else {}
        code = [flow.root / f for f in pc.get("code", []) if (flow.root / f).is_file()]
        return prefab.check(part["dir"], part["prefabs"], pc.get("dir"), code)["problems"], {"prefabs": part["prefabs"]}
    if stage == "代码":
        problems = []
        for name in flow.part(page, rest[0])["code"]:
            path = flow.root / name
            try:
                ast.parse(path.read_bytes(), str(path))
            except OSError:
                problems.append(f"没有文件 {name}")
            except (SyntaxError, ValueError) as error:
                problems.append(f"{name} 语法错误：{error}")
        return problems, {"note": "只查了语法；行为要在验收时看"}
    result = accept.run(flow.args(page, action="build", lock=False))
    if result.get("problems"):
        return result["problems"], {}
    counts, problems = result["results"], []
    problems += [f"{counts[r]} 条{r}" for r in ("未验", "不通过") if counts.get(r)]
    if not result["locked"]:
        problems.append("验收标准没锁定")
    if any((m.get(page) or {}).get("prefabs") for m in flow.plan["modules"]):
        look = style.run(flow.args(page))
        problems += [f"样式还有 {look['open']} 处没处理，见 {look['report']}"] if look["open"] else []
    return problems, {"report": result["report"], "results": counts}


def done(flow, step):
    if step not in steps(flow):
        raise ux.UxError(f"没有这一步：{step}")
    if left := missing(flow, step):
        raise ux.UxError(f"{step} 的前置还没完成：{'、'.join(left)}")
    problems, summary = inspect(flow, step)
    if problems:
        return {"ok": False, "error": f"{step} 没通过检查", "problems": problems, **summary}
    flow.state["steps"][step] = {"status": FINISHED, "at": now()}
    flow.write("流程状态.json", flow.state)
    return {**summary, "next": status(flow)}


def confirm(flow, gate, note):
    if gate not in gates(flow):
        raise ux.UxError(f"没有这个确认点：{gate}；可用：{'、'.join(gates(flow))}")
    if left := [s for s in gates(flow)[gate] if not finished(flow, s)]:
        raise ux.UxError(f"还没做完，不能确认：{'、'.join(left)}")
    record, page = {"note": note, "at": now()}, gate.split("/")[0]
    if gate.endswith("/文档"):
        if not flow.plan["modules"]:
            raise ux.UxError("还没分模块，先填 流程.json 的 modules")
        if problems := plan_problems(flow) + inspect(flow, f"{page}/需求")[0]:
            raise ux.UxError("；".join(problems))
        accept.run(flow.args(page, action="build", lock=True))
        record["docs"] = docs_print(flow, page)
        if page == "HT":
            record["pc_items"] = need.snapshot(need.documents(flow.docs, "PC"))
    flow.state["confirmed"][gate] = record
    flow.write("流程状态.json", flow.state)
    return {"next": status(flow)}


def reset(flow, step):
    """退回一步：直接或间接依赖它的确认作废；已完成的下游步骤保留，由主会话决定要不要也退回。"""
    if step not in steps(flow):
        raise ux.UxError(f"没有这一步：{step}")
    flow.state["steps"].pop(step, None)
    dropped = {g for g, before in gates(flow).items() if step in before}
    while more := {g for g, before in gates(flow).items() if g not in dropped and any(
            f"确认:{d}" in steps(flow)[s] for s in before for d in dropped)}:
        dropped |= more
    dropped = [g for g in gates(flow) if g in dropped and flow.state["confirmed"].pop(g, None)]
    flow.write("流程状态.json", flow.state)
    return {"unconfirmed": dropped, "next": status(flow)}


def init(flow, docs, brief, pages):
    if flow.plan:
        raise ux.UxError(f"已经有计划了：{flow.folder / '流程.json'}")
    if not flow.cached:
        raise ux.UxError("还没拆稿，先运行 ux_split.py")
    if absent := [b for b in brief if not Path(b).is_file()]:
        raise ux.UxError(f"策划文案不存在：{'、'.join(absent)}")
    flow.plan = {"link": flow.link, "docs": str(Path(docs).absolute()), "brief": [str(Path(b).absolute()) for b in brief],
                 "pages": [p for p in PAGES if p in pages], "modules": []}
    flow.write("流程.json", flow.plan)
    return {"plan": str(flow.folder / "流程.json"), "next": status(flow)}


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="交互稿到提测的流程主控")
    parser.add_argument("action", choices=("init", "status", "task", "done", "confirm", "reset"))
    parser.add_argument("name", nargs="?", help="task、done、reset 写步骤名，confirm 写确认点")
    parser.add_argument("--root", default=".")
    parser.add_argument("--global-config", default=str(Path.home() / workspace.DIRECTORY / "config.json"))
    parser.add_argument("--link", required=True)
    parser.add_argument("--docs", help="init：需求文档目录")
    parser.add_argument("--brief", nargs="*", default=[], help="init：策划文案文件")
    parser.add_argument("--pages", nargs="+", choices=PAGES, default=list(PAGES))
    parser.add_argument("--note", help="confirm：用户的原话")
    args = parser.parse_args(argv)
    try:
        flow = Flow(args.root, args.global_config, args.link)
        if args.action == "init":
            if not args.docs:
                raise ux.UxError("init 要写 --docs")
            result = init(flow, args.docs, args.brief, args.pages)
        elif flow.plan is None:
            raise ux.UxError("还没有计划，先运行 init")
        elif args.action == "status":
            result = status(flow)
        elif not args.name:
            raise ux.UxError(f"{args.action} 要写步骤或确认点的名字")
        elif args.action == "confirm":
            if not args.note:
                raise ux.UxError("confirm 要用 --note 写用户的原话；用户没确认不能代填")
            result = confirm(flow, args.name, args.note)
        else:
            result = {"task": task, "done": done, "reset": reset}[args.action](flow, args.name)
        result = {"ok": True, **result}
    except (ux.UxError, workspace.WorkspaceError, OSError, KeyError) as error:
        result = {"ok": False, "error": f"流程.json 缺少字段 {error}" if isinstance(error, KeyError) else str(error)}
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
