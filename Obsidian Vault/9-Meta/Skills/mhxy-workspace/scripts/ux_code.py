#!/usr/bin/env python3
"""界面代码用到的控件，互通端界面里有没有：查缺的、改了名或类型的、换了层级的，绑了点击却收不到消息的图片，以及会加载成 PC 界面的写法。只读代码和 prefab，不运行。

只在 PC 分支里用到的不报（认 is_mobile_platform() 和由它赋值的模块变量，含提前 return）；getattr 带默认值、hasattr 判断过的不报。
查不出来的：代码按数据拼的名字、从别的模块传进来的控件、只有 PC 才有的引擎类。通过不等于能跑，仍要真机打开一次。
"""
import argparse
import ast
from collections import defaultdict
import json
from pathlib import Path
import re
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ux_prefab  # noqa: E402
import ux_split as ux  # noqa: E402

BOTH, PC, HT = frozenset(("pc", "ht")), frozenset(("pc",)), frozenset(("ht",))
# 控件类型 → 代码里的前缀，取自 westworld/ui_core/uicreator.py 的 CreateMap；没列的类型不查
PREFIX = {
    "Button": "btn", "TabButton": "tbtn", "Label": "lbl", "Edit": "edt", "MutiLineEdit": "medt", "PwdEdit": "pwd", "RichLabel": "rbl",
    "Dialog": "dlg", "Panel": "pal", "WPanel": "pal", "RefPanel": "pal", "ShadowPanel": "sdpal", "Image": "img", "RoundImage": "rimg",
    "MaskImage": "mskimg", "Animate": "ani", "MaskAnimate": "mskani", "CharacterAnimate": "cani", "Layout": "lyt", "UILayoutLinear": "lytl",
    "UILayoutGrid": "lytg", "List": "lst", "VScroll": "srl", "VScrollSingle": "srl", "HScrollSingle": "srl", "MHVScroll": "mhsrl",
    "HScroll": "hsrl", "Item": "item", "ItemBox": "box", "Border": "bdr", "GroupButton": "btns", "GroupSelctButton": "tbtns",
    "GroupTabButton": "tbtns", "DropDownList": "ddl", "DropDownListM": "ddl", "DropDownListComp": "ddl", "MHDropDownList": "mhddl",
    "DropDownButton": "ddb", "SignButton": "sbtn", "SelectButton": "selbtn", "UserControl": "ctl", "Tree": "tree", "Table": "tbl",
    "TableM": "tbl", "ClickableLabel": "cbl", "ScrollPanel": "srlpal", "ScrollPanelMobile": "srlpal", "ScrollPanelMobileOpt": "srlpal",
    "TouchScrollPanel": "srlpal", "Progress": "prog", "ProgressVertical": "progv", "SwitchButton": "swbtn", "SjfSwitchButton": "swbtn",
    "Spine": "spine", "Particle": "pts", "NumPanel": "palNum", "HeroAvt": "avt", "TextEffect": "txteff", "HeadFrame": "hdfrm", "SkillItem": "sklitem",
}
CODE_NAME = re.compile("(?:" + "|".join(sorted(set(PREFIX.values()), key=len, reverse=True)) + r")(?=[A-Z0-9])")


# ---------- prefab ----------

def controls(path, seen=()):
    """界面里每个控件的路径，用代码里的名字：{("palPage", "imgIcon"): 收不收得到鼠标消息}；引用的子面板一起展开。"""
    found = {}

    def visit(control, where):
        name = control.get("UIName")
        target = path.parent.parent / name if name else None
        if target and target.is_file() and target not in seen:
            found.update((where + inner, hears) for inner, hears in controls(target, (*seen, path)).items())
        for kind in control.get("ObjList") or []:
            child = control.get(f"{kind}Map")
            if isinstance(child, dict):
                here = where + (PREFIX.get(child.get("Type"), "?") + str(child.get("Name")),)
                found[here] = child.get("Type") != "Image" or bool(child.get("Msg"))  # Msg 是 0 的图片，引擎不派发鼠标消息
                visit(child, here)
    visit(ux_prefab.load(path)[0]["mhxy_data"]["MainMap"], ())
    return found


def lookup(table, path, rooted):
    """路径能对上的控件；rooted 为假时不知道从哪层开始，只比最后几层。"""
    return {p for p in table if (len(p) == len(path) if rooted else len(p) >= len(path))
            and all(re.fullmatch(want, have) for want, have in zip(path[::-1], p[::-1]))}


# ---------- 代码 ----------

class Class:
    def __init__(self, name, side, outer=None, bases=()):
        self.name, self.side, self.outer, self.bases = name, side, outer, bases
        self.ui = self.mobile_ui = None
        self.uses, self.made, self.guarded, self.alias, self.explicit = [], set(), set(), {}, []
        self.binds = []


class Reader:
    """按语句顺序走一遍，记下每处取控件的写法：路径、行号、在哪一端执行。"""

    def __init__(self, path):
        self.file, self.classes = path.name, []
        module = ast.parse(path.read_bytes())
        self.flags = {t.id for n in module.body if isinstance(n, ast.Assign) and self.is_call(n.value) for t in n.targets if isinstance(t, ast.Name)}
        self.module = self.current = Class("（模块函数）", BOTH)
        self.classes.append(self.module)
        self.block(module.body, BOTH, {})

    @staticmethod
    def is_call(node):
        return isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")) == "is_mobile_platform"

    def condition(self, node):
        """条件成立时、不成立时各在哪一端。"""
        if self.is_call(node) or isinstance(node, ast.Name) and node.id in self.flags or isinstance(node, ast.Attribute) and re.fullmatch("(?i)is_?mobile", node.attr):
            return HT, PC
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            return self.condition(node.operand)[::-1]
        if isinstance(node, ast.BoolOp):
            parts = [self.condition(v) for v in node.values]
            if isinstance(node.op, ast.And):
                return frozenset.intersection(*(p[0] for p in parts)), BOTH
            return BOTH, frozenset.intersection(*(p[1] for p in parts))
        return BOTH, BOTH

    def block(self, body, side, env):
        for node in body:
            if not side:
                return
            if isinstance(node, ast.If):
                yes, no = self.condition(node.test)
                self.expr(node.test, side, env)
                self.block(node.body, side & yes, env)
                self.block(node.orelse, side & no, env)
                if isinstance(node.body[-1], (ast.Return, ast.Raise, ast.Continue, ast.Break)):
                    side = side & no
            elif isinstance(node, ast.ClassDef):
                outer = self.current
                self.current = Class(node.name, side, outer if outer is not self.module else None, [getattr(b, "attr", getattr(b, "id", "")) for b in node.bases])
                self.classes.append(self.current)
                self.block(node.body, side, {})
                self.current = outer
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for mark in node.decorator_list:
                    if isinstance(mark, ast.Call) and getattr(mark.func, "attr", "") == "on" and mark.args:
                        for text, where in self.texts(mark.args[0], side):
                            self.use(tuple(text.split(r"\.")), True, node.lineno, where)
                            self.current.binds.append((tuple(text.split(r"\.")), True, node.lineno, where))
                self.block(node.body, side, dict(env))
            elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Attribute) and node.target.attr.startswith("msg_mouse"):
                self.bind(node.target.value, side, env)
                self.expr(node.target, side, env)
                self.expr(node.value, side, env)
            elif isinstance(node, ast.Assign):
                self.expr(node.value, side, env)
                known = self.place(node.value, env)
                for target in node.targets:
                    self.assign(target, known, node.value, side, env)
            else:
                for _, value in ast.iter_fields(node):
                    items = value if isinstance(value, list) else [value]
                    if items and isinstance(items[0], ast.stmt):
                        self.block(items, side, env)
                    else:
                        for item in items:
                            if isinstance(item, (ast.ExceptHandler, ast.match_case)):
                                self.block(item.body, side, env)
                            elif isinstance(item, ast.AST):
                                self.expr(item, side, env)

    def assign(self, target, known, value, side, env):
        if isinstance(target, ast.Name):
            env.pop(target.id, None)
            if known is not None:
                env[target.id] = known
            if isinstance(value, ast.Constant) and isinstance(value.value, str) and target.id in ("UiFileName", "UiFileNameMb"):
                setattr(self.current, "ui" if target.id == "UiFileName" else "mobile_ui", value.value)
        elif isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id == "self":
            self.current.made.add(target.attr)
            if known is not None and not CODE_NAME.match(target.attr):
                self.current.alias[target.attr] = known
        elif isinstance(target, (ast.Tuple, ast.List)):
            for one in target.elts:
                self.assign(one, None, None, side, env)
        else:
            self.expr(target, side, env)

    def texts(self, node, side):
        """字符串表达式可能的取值，写成正则：拼进去的部分当数字或任意字。"""
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return [(re.escape(node.value), side)]
        if isinstance(node, ast.JoinedStr):
            return [("".join(re.escape(v.value) if isinstance(v, ast.Constant) else r"\w+" for v in node.values), side)]
        if isinstance(node, ast.IfExp):
            yes, no = self.condition(node.test)
            return self.texts(node.body, side & yes) + self.texts(node.orelse, side & no)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
            return [(re.sub(r"%[ds]", r"\\w+", t.replace("\\%", "%")), s) for t, s in self.texts(node.left, side)]
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left = self.texts(node.left, side)
            return [(t + r"\w+", s) for t, s in left]
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "format":
            return [(re.sub(r"\\\{\w*\\\}", r"\\w+", t), s) for t, s in self.texts(node.func.value, side)]
        return []

    def place(self, node, env):
        """表达式指的是哪个控件：(路径, 是不是从界面根算起)；不是控件返回 None。"""
        if isinstance(node, ast.Name):
            return ((), True) if node.id == "self" else env.get(node.id)
        if isinstance(node, ast.Attribute):
            above = self.place(node.value, env)
            if node.attr == "ctrl":
                return above
            if above == ((), True) and node.attr in self.current.alias:
                return self.current.alias[node.attr]
            if CODE_NAME.match(node.attr):
                return ((*above[0], re.escape(node.attr)), above[1]) if above else ((re.escape(node.attr),), False)
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "getattr" and len(node.args) > 1:
            above, names = self.place(node.args[0], env), self.texts(node.args[1], BOTH)
            if above and len(names) == 1 and CODE_NAME.match(names[0][0]):
                return (*above[0], names[0][0]), above[1]
        return None

    def use(self, path, rooted, line, side):
        if side and path and all(CODE_NAME.match(p) for p in path):
            self.current.uses.append((path, rooted, line, side))

    def bind(self, node, side, env):
        known = self.place(node, env)
        if side and known and known[0]:
            self.current.binds.append((*known, node.lineno, side))

    def expr(self, node, side, env):
        if not side:
            return
        if isinstance(node, ast.IfExp):
            yes, no = self.condition(node.test)
            self.expr(node.test, side, env)
            self.expr(node.body, side & yes, env)
            return self.expr(node.orelse, side & no, env)
        if isinstance(node, ast.BoolOp):  # 短路：前面的条件决定后面在哪一端执行
            for value in node.values:
                self.expr(value, side, env)
                side = side & self.condition(value)[0 if isinstance(node.op, ast.And) else 1]
            return None
        if isinstance(node, ast.Lambda):
            env = {k: v for k, v in env.items() if k not in {a.arg for a in node.args.args}}
        if isinstance(node, ast.Attribute):
            found = self.place(node, env)
            if found and node.attr != "ctrl" and found[0] and found[0][-1] == re.escape(node.attr):
                self.use(*found, node.lineno, side)
        if isinstance(node, ast.Call):
            called = getattr(node.func, "id", "")
            if (called or getattr(node.func, "attr", "")) in ("BindTips", "bind_tips") and node.args:
                self.bind(node.args[0], side, env)
            if called == "hasattr" and len(node.args) == 2:
                self.current.guarded.update(t for t, _ in self.texts(node.args[1], side))
            if called == "getattr" and len(node.args) == 2:
                above = self.place(node.args[0], env)
                for text, where in self.texts(node.args[1], side):
                    self.use((*above[0], text) if above else (text,), bool(above and above[1]), node.lineno, where)
            for arg in node.args:
                if isinstance(arg, ast.Attribute) and arg.attr == "UiFileName" and "ht" in side:
                    owner = getattr(arg.value, "attr", getattr(arg.value, "id", ""))
                    self.current.explicit.append((node.lineno, self.current.name if owner in ("cls", "self") else owner))
        for child in ast.iter_child_nodes(node):
            self.expr(child, side, env)
        return None


# ---------- 对照 ----------

def plain(path):
    return ".".join(re.sub(r"\\(.)", r"\1", p.replace(r"\w+", "*")) for p in path)


def reason(path, pc, ht):
    """互通端为什么取不到：换了层级、换了类型，还是没有。"""
    last = path[-1]
    moved = lookup(ht, (last,), False)
    if moved:
        return "互通端在 " + "、".join(sorted({".".join(p[:-1]) or "最外层" for p in moved})[:3])
    bare = CODE_NAME.sub("", last, count=1)
    other = sorted({p[-1] for p in ht if CODE_NAME.match(p[-1]) and re.fullmatch(bare, CODE_NAME.sub("", p[-1], count=1))})
    return "互通端叫 " + "、".join(other[:3]) if other else "互通端没有"


def check(pc_dir, ht_dir, files):
    pc_dir, ht_dir = Path(pc_dir), Path(ht_dir)
    tables = {}
    for path in sorted(pc_dir.glob("*.mhprefab")):
        twin = ht_dir / f"M{path.name}"
        tables[path.name] = (controls(path), controls(twin) if twin.is_file() else None)
    if not tables:
        raise ux.UxError(f"{pc_dir} 里没有 prefab")
    mobile = {p.name: controls(p) for p in sorted(ht_dir.glob("*.mhprefab"))}
    if not mobile:
        raise ux.UxError(f"{ht_dir} 里没有 prefab")
    every_pc = {p: hears for t in tables.values() for p, hears in t[0].items()}
    every_ht = {}
    for table in mobile.values():
        for p, hears in table.items():
            every_ht[p] = every_ht.get(p, False) or hears
    readers = [Reader(Path(f)) for f in files]
    named = {c.name: c for r in readers for c in r.classes}

    def ui_of(cls, seen=()):
        if cls.ui or cls.mobile_ui or cls.name in seen:
            return cls.ui, cls.mobile_ui
        return next((u for b in cls.bases if b in named for u in [ui_of(named[b], (*seen, cls.name))] if any(u)), (None, None))

    def pc_only(cls):  # 只给没有互通端界面的窗口当父类
        kids = [c for c in named.values() if cls.name in c.bases]
        return bool(kids) and all(k.ui in tables and tables[k.ui][1] is None and not k.mobile_ui for k in kids)
    found, mapped = defaultdict(set), 0
    for reader in readers:
        for cls in reader.classes:
            if "ht" not in cls.side or pc_only(cls):
                continue
            for line, target in cls.explicit:
                if target not in named or named[target].ui in mobile:  # 没给那个文件，或者写的就是互通端的文件名
                    continue
                found[f"{reader.file} {cls.name} 直接传了 UiFileName，互通端会加载成 PC 的界面，改用 get_uifilename()"].add(line)
            name, own = ui_of(cls)
            holder, rooted_here = cls, True
            while not name and not own and holder.outer:  # 列表项的类写在窗口里，控件也在窗口的界面里
                holder, rooted_here = holder.outer, False
                name, own = ui_of(holder)
            only_ht = name in mobile  # 直接写互通端文件名的类
            pc = tables.get(name[1:], ({}, None))[0] if only_ht else tables.get(name, (None, None))[0]
            ht = mobile.get(name if only_ht else own or f"M{name}")
            if name in tables and ht is None:
                if holder is cls and cls.ui and not own:
                    found[f"{reader.file} {cls.name} 用的 {name} 没有互通端界面"].add(0)
                continue
            if name and pc is None and holder is cls:
                continue  # 用的是别的工程的界面
            mapped += pc is not None and holder is cls
            for path, rooted, line, side in cls.binds:
                hit = lookup(ht if ht is not None else every_ht, path, rooted and rooted_here and ht is not None) if "ht" in side else ()
                table = ht if ht is not None else every_ht
                if hit and not any(table[p] for p in hit):
                    found[f"{reader.file} {cls.name} 给图片 {plain(path)} 绑了点击或悬停，但它的 Msg 是 0，收不到；界面里改成 1"].add(line)
            for path, rooted, line, side in cls.uses:
                if "ht" not in side or path[-1] in cls.guarded:
                    continue
                rooted = rooted and rooted_here and pc is not None
                here_pc, here_ht = (pc, ht) if pc is not None and lookup(pc, path, rooted) else (every_pc, every_ht)
                if rooted:
                    here_pc, here_ht = pc, ht
                if lookup(here_ht, path, rooted) or rooted and len(path) > 1 and not lookup(here_ht, path[:-1], True):
                    continue
                if lookup(here_pc, path, rooted):
                    found[f"{reader.file} {cls.name} 用到 {plain(path)}，{reason(path, here_pc, here_ht)}"].add(line)
                # 进度条、按钮这类控件自带的零件不在界面文件里，只查面板下的
                elif rooted and (only_ht or side == HT) and (len(path) == 1 or path[-2].startswith("pal")) and not any(re.fullmatch(path[-1], m) for m in cls.made):
                    found[f"{reader.file} {cls.name} 用到 {plain(path)}，互通端界面没有"].add(line)
    if not mapped:
        raise ux.UxError("这些代码里没有一个类的 UiFileName 指向 PC 工程的界面，确认 --code 和 --pc 给对了")
    problems = [text + (f"（第 {'、'.join(map(str, sorted(lines)[:4]))} 行）" if lines != {0} else "") for text, lines in sorted(found.items())]
    return {"ok": not problems, "classes": mapped, "problems": problems}


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="查界面代码用到的控件，互通端有没有")
    parser.add_argument("--pc", required=True, help="PC 工程目录")
    parser.add_argument("--dir", required=True, help="互通端工程目录")
    parser.add_argument("--code", nargs="+", required=True, help="界面代码文件")
    args = parser.parse_args(argv)
    try:
        result = check(args.pc, args.dir, args.code)
    except (ux.UxError, OSError, SyntaxError, ValueError) as error:
        result = {"ok": False, "error": str(error)}
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
