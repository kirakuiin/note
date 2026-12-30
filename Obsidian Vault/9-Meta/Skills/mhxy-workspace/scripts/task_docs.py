"""追踪工单的策划文档：把正文里的 SVN 链接检出到工单目录的 docs/，转成 Markdown，并改写 issue.md 的链接。

布局（都在 .mhxy-workspace/tasks/<工单号>/ 下）：
- docs/<目录名>/：SVN 稀疏工作副本（根目录 --depth empty）。链接是文件时只取这个文件；链接是目录时
  按文件逐个取（svn update --parents），单个超过 FILE_LIMIT 或累计超过 TOTAL_LIMIT 的不下载，只列远端链接。
  同名目录对应不同 URL 时加 -2、-3 后缀。
- docs/_converted/<目录名>/<文件名>.md 和 _images/：单个文件链接转出的 Markdown（目录链接不转）；
  xlsx 只转与客户端相关的工作表（SHEET_RULE），原件不动；源文件内容变了才重新生成。
- docs/manifest.json：链接与本地路径、版本号的对应。

只用标准库：xlsx 自己解析；docx、pptx、pdf、xls 在本机装有 markitdown 且不超过 CONVERT_LIMIT 时才转换，否则注明未转换。
"""
import hashlib
import json
from pathlib import Path
import posixpath
import re
import shutil
import sqlite3
import subprocess
from urllib.parse import quote, unquote, urlsplit
from xml.etree import ElementTree
import zipfile

DOCS = "docs"
CONVERTED = "_converted"
MANIFEST = "manifest.json"
SECTION_BEGIN = "<!-- task-docs:begin -->"
SECTION_END = "<!-- task-docs:end -->"
SVN_TIMEOUT = 1800
INFO_TIMEOUT = 120
MB = 2 ** 20
FILE_LIMIT = 20 * MB  # 目录链接里单个文件的下载上限。
TOTAL_LIMIT = 200 * MB  # 目录链接累计下载上限。
CONVERT_LIMIT = 10 * MB  # markitdown 转换的单文件上限（大 PDF 转换很慢，内容多是图片）。
SOURCE_HASH = re.compile(r"<!-- source-sha256: ([0-9a-f]{64}) -->")
# 策划 xlsx 只把工作表名含这些词的转进 Markdown 版（客户端只关心玩法规则、UI 和美术需求）；
# 数值、奖励、演算、成就、修改记录、思路等不转。原件仍完整检出。
SHEET_RULE = re.compile(r"玩法|规则|UI|界面|美术|表现|交互", re.I)
CONVERT_VERSION = "2"  # 转换方式变了就加一，旧的 Markdown 版会重新生成。
# 设计文档所在的 SVN 主机；正文里其他链接不处理。
SVN_URL = re.compile(r"(?:https?|svn)://svn[\w.-]*\.netease\.com/svn/[^\s<>()\"'\]\[|]+")
TRAILING = ".,;:!?，。；：！？、）)"
MARKITDOWN_SUFFIXES = {".docx", ".pptx", ".pdf", ".xls"}
PLAIN_SUFFIXES = {".md", ".txt"}

NS = {
    "m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
    "xdr": "http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "etc": "http://www.wps.cn/officeDocument/2017/etCustomData",
}
R_ID = f"{{{NS['r']}}}id"
R_EMBED = f"{{{NS['r']}}}embed"


class DocsError(Exception):
    """单个链接无法检出、更新或转换。"""


def decode(data):
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("gb18030", "replace")


def svn(cwd, *args, timeout=INFO_TIMEOUT):
    """运行 svn 并在失败时抛出 DocsError（带 svn 原始提示）。"""
    try:
        completed = subprocess.run(["svn", *map(str, args), "--non-interactive"], cwd=cwd, capture_output=True,
                                   timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise DocsError(f"svn {args[0]} 超过 {timeout} 秒未结束") from None
    except (OSError, subprocess.SubprocessError) as error:
        raise DocsError(f"svn 不可用：{error}") from None
    if completed.returncode:
        detail = decode(completed.stderr).strip() or decode(completed.stdout).strip()
        raise DocsError(detail or f"svn {args[0]} 失败，退出码 {completed.returncode}")
    return decode(completed.stdout).strip()


# ---------- 链接识别与 issue.md 改写 ----------

def strip_section(text):
    """去掉之前写入的策划文档小节，避免把其中列出的远端地址再当成正文链接。"""
    start, end = text.find(SECTION_BEGIN), text.find(SECTION_END)
    if start == -1 or end < start:
        return text
    return (text[:start].rstrip("\n") + "\n" + text[end + len(SECTION_END):].lstrip("\n")).rstrip("\n") + "\n"


def normalize_url(url):
    """去掉末尾标点和斜杠、解开百分号编码，作为同一链接的比较键。"""
    url = url.strip().rstrip(TRAILING).rstrip("/")
    return unquote(url)


def svn_links(text):
    """按出现顺序返回正文中的 SVN 链接（已规范化、去重）。"""
    links = []
    for match in SVN_URL.finditer(strip_section(text)):
        url = normalize_url(match[0])
        if url not in links and urlsplit(url).path.rstrip("/").count("/") >= 2:
            links.append(url)
    return links


def link_issue(text, entries, failures):
    """把正文里指向已检出文档的链接改成本地路径，并在末尾写入（或替换）策划文档小节。"""
    body = strip_section(text)
    local = {entry["url"]: entry["path"] for entry in entries}

    def replace(match):
        target = match[1] or match[2]
        key = normalize_url(target)
        return f"](<{local[key]}>)" if key in local else match[0]

    body = re.sub(r"\]\(\s*(?:<([^>\n]+)>|([^\s)]+))\s*\)", replace, body)
    if not entries and not failures:
        return body
    lines = [SECTION_BEGIN, "## 策划文档（本地检出）", ""]
    for entry in entries:
        kind = "目录" if entry["kind"] == "dir" else "文件"
        lines.append(f"- [{entry['name']}](<{entry['path']}>)（{kind}，r{entry['revision']}）")
        skipped = entry.get("skipped") or []
        if skipped:
            lines.append(f"  - 未下载 {len(skipped)} 个文件（单个超过 {FILE_LIMIT // MB} MB 或目录累计超过 "
                         f"{TOTAL_LIMIT // MB} MB），需要时从远端打开：")
            lines += [f"    - [{item['path']}](<{item['url']}>)（{item['size'] / MB:.1f} MB）" for item in skipped[:20]]
            if len(skipped) > 20:
                lines.append(f"    - ……另有 {len(skipped) - 20} 个，见 docs/manifest.json")
        for doc in entry["documents"]:
            if doc.get("plain"):
                continue  # md、txt 本身可读，目录或文件链接已经指向它。
            if doc.get("markdown"):
                scope = ""
                if doc.get("dropped"):
                    scope = f"（只含：{'、'.join(doc['sheets'])}；其余 {len(doc['dropped'])} 张工作表见原件）"
                elif doc.get("fallback"):
                    scope = "（没有名字含玩法、规则、UI、美术的工作表，转换了全部）"
                lines.append(f"  - Markdown 版：[{doc['name']}](<{doc['markdown']}>){scope}")
            elif doc.get("note") and entry["kind"] == "file":
                lines.append(f"  - {doc['name']}：{doc['note']}")
        lines.append(f"  - 远端：{entry['url']}")
    for failure in failures:
        lines.append(f"- 下载失败，保留远端链接：{failure['url']}（{failure['reason']}）")
    lines += ["", "本地文件是 SVN 稀疏工作副本：重新获取任务时会 svn update，并重新生成 Markdown 版。", SECTION_END]
    return body.rstrip("\n") + "\n\n" + "\n".join(lines) + "\n"


# ---------- 检出与更新 ----------

def read_manifest(docs):
    path = docs / MANIFEST
    if not path.is_file():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {item["url"]: item for item in value.get("docs", []) if isinstance(item, dict) and "url" in item}


def write_manifest(docs, entries):
    data = json.dumps({"docs": entries}, ensure_ascii=False, indent=2) + "\n"
    path = docs / MANIFEST
    if not path.is_file() or path.read_text(encoding="utf-8") != data:
        path.write_text(data, encoding="utf-8")


def checkout_dir(docs, parent_url, used):
    """返回 parent_url 对应的稀疏工作副本目录名；已有就复用，没有就新建（不检出任何内容）。"""
    base = posixpath.basename(urlsplit(parent_url).path.rstrip("/")) or "root"
    base = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", base)
    for index in range(1, 100):
        name = base if index == 1 else f"{base}-{index}"
        path = docs / name
        if name in used and used[name] != parent_url:
            continue
        if path.exists():
            try:
                existing = normalize_url(svn(path, "info", "--show-item", "url", "."))
            except DocsError:
                continue
            if existing != parent_url:
                continue
        used[name] = parent_url
        return name
    raise DocsError(f"无法为 {parent_url} 分配本地目录")


def ensure_clean(path):
    """本地有修改的不更新，避免覆盖用户在副本里做的改动。"""
    status = svn(path.parent if path.is_file() else path, "status", "--ignore-externals", path.name if path.is_file() else ".")
    changed = [line for line in status.splitlines() if line.strip() and line[0] in "MACDR!~"]
    if changed:
        raise DocsError(f"本地有修改，未更新：{path}")


def interrupted(wc):
    """上次更新是否停在一半（svn 留下了没做完的步骤或锁）。"""
    path = wc / ".svn" / "wc.db"
    if not path.is_file():
        return False
    try:
        db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=10)
        try:
            return any(db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() for table in ("work_queue", "wc_lock"))
        finally:
            db.close()
    except sqlite3.Error as error:
        raise DocsError(f"读不了 SVN 状态：{error}") from None


def recover(wc):
    """上次更新被打断（常见原因是文件正被 Excel 打开）时续完，返回是否续过。

    不续完的话 svn 会把旧文件当成本地修改，以后都更新不了。续完会覆盖文件，所以先确认
    磁盘上的内容是 SVN 里有过的版本；不是就说明用户改过，不动。
    """
    if not interrupted(wc):
        return False
    for line in svn(wc, "status", "--ignore-externals", ".").splitlines():
        if line[:1] in tuple("ACDR~"):
            raise DocsError(f"上次更新没完成，本地又有修改，未更新：{wc}")
        if line[:1] == "M":
            path = wc / line[8:].strip()
            digest = hashlib.sha1(path.read_bytes()).hexdigest() if path.is_file() else ""
            if not (wc / ".svn" / "pristine" / digest[:2] / f"{digest}.svn-base").is_file():
                raise DocsError(f"上次更新没完成，本地又有修改，未更新：{path}")
    try:
        svn(wc, "cleanup", ".", timeout=SVN_TIMEOUT)
    except DocsError as error:
        raise DocsError(f"上次更新没完成，这次也没能续完；文件可能正被 Excel 等程序打开，关掉后重试：{error}") from None
    return True


def encoded(url):
    """传给 svn 的 URL 一律百分号编码成 ASCII：直接传中文时 svn 可能按系统代码页误转，报路径不存在。"""
    return quote(url, safe=":/@!$&'()*+,;=~-._")


def tree_files(url):
    """目录下的全部文件 [(相对路径, 字节数)]。用 --xml：输出固定 UTF-8，不受控制台代码页影响。"""
    root = ElementTree.fromstring(svn(None, "list", "-R", "--xml", encoded(url), timeout=SVN_TIMEOUT))
    return [(entry.findtext("name"), int(entry.findtext("size") or 0))
            for entry in root.iter("entry") if entry.get("kind") == "file"]


def pick_files(files):
    """按路径顺序挑选要下载的文件；返回 (要下载的, 跳过的 [(路径, 大小, 原因)])。"""
    picked, skipped, total = [], [], 0
    for path, size in sorted(files):
        if size > FILE_LIMIT:
            skipped.append((path, size, f"超过 {FILE_LIMIT // MB} MB"))
        elif total + size > TOTAL_LIMIT:
            skipped.append((path, size, f"目录累计超过 {TOTAL_LIMIT // MB} MB"))
        else:
            picked.append(path)
            total += size
    return picked, skipped


def update_paths(wc, paths):
    """分批 svn update --parents，命令行别太长。"""
    batch, length = [], 0
    for path in paths:
        if batch and length + len(path) > 6000:
            svn(wc, "update", "--parents", *batch, timeout=SVN_TIMEOUT)
            batch, length = [], 0
        batch.append(path)
        length += len(path) + 3
    if batch:
        svn(wc, "update", "--parents", *batch, timeout=SVN_TIMEOUT)


def sync_link(docs, url, used):
    """检出或更新一个链接，返回 manifest 条目（不含转换结果）。

    根目录一律 --depth empty 检出。文件链接只取这个文件；目录链接先 svn update 已有内容（服务器删掉的
    文件随之删除），再用 --parents 补取新挑中的文件。
    """
    kind = svn(None, "info", "--show-item", "kind", encoded(url))
    if kind not in ("file", "dir"):
        raise DocsError(f"无法识别的 SVN 节点类型：{kind}")
    parent_url = posixpath.dirname(url) if kind == "file" else url
    name = checkout_dir(docs, parent_url, used)
    wc = docs / name
    fresh = not wc.exists()
    if fresh:
        svn(docs, "checkout", "--depth", "empty", encoded(parent_url), name, timeout=SVN_TIMEOUT)
    filename = posixpath.basename(url) if kind == "file" else None
    target = wc / filename if filename else wc
    recovered = not fresh and recover(wc)
    if target.exists() and not fresh:
        ensure_clean(target)
    exists = (wc / filename).exists() if filename else not fresh
    before = svn(wc, "info", "--show-item", "last-changed-revision", filename or ".") if exists else None
    skipped = []
    if kind == "file":
        svn(wc, "update", filename, timeout=SVN_TIMEOUT)
        files = [target]
    else:
        picked, skipped = pick_files(tree_files(url))
        if not fresh:
            svn(wc, "update", ".", timeout=SVN_TIMEOUT)
        update_paths(wc, [path for path in picked if not (wc / path).exists()])
        files = [wc / path for path in picked if (wc / path).is_file()]
    if not target.exists():
        raise DocsError(f"更新后本地没有 {target.name}")
    revision = svn(wc, "info", "--show-item", "last-changed-revision", filename or ".")
    return {"url": url, "kind": kind, "name": posixpath.basename(url),
            "path": f"{DOCS}/{name}" + (f"/{filename}" if filename else ""),
            "revision": revision, "updated": recovered or (before is not None and before != revision), "files": files,
            "checkout": name,
            "skipped": [{"path": path, "size": size, "reason": reason, "url": f"{url}/{path}"}
                        for path, size, reason in skipped]}


def sync_docs(task_dir, text, markitdown=None):
    """检出或更新 text 里的全部 SVN 链接（含 manifest 里已有的），重新生成 Markdown 版。

    Returns:
        (entries, failures)：entries 是写进 manifest 的条目，failures 是 [{"url", "reason"}]。
        没有链接时不创建 docs/。
    """
    docs = Path(task_dir) / DOCS
    previous = read_manifest(docs)
    links = svn_links(text)
    links += [url for url in previous if url not in links]
    if not links:
        return [], []
    docs.mkdir(parents=True, exist_ok=True)
    used = {item["checkout"]: posixpath.dirname(item["url"]) if item.get("kind") == "file" else item["url"]
            for item in previous.values() if item.get("checkout")}
    entries, failures = [], []
    converter = markitdown if markitdown is not None else shutil.which("markitdown")
    for url in links:
        try:
            entry = sync_link(docs, url, used)
        except DocsError as error:
            failures.append({"url": url, "reason": str(error)})
            continue
        # 只有单个文件的链接才转 Markdown；目录链接只检出，按需打开原件。
        files = entry.pop("files")
        entry["documents"] = [convert(path, docs / CONVERTED / entry["checkout"], converter, Path(task_dir))
                              for path in files] if entry["kind"] == "file" else []
        entries.append(entry)
    write_manifest(docs, entries)
    return entries, failures


# ---------- 转换 ----------

def convert(path, out_dir, markitdown, task_dir):
    """把一个文件转成 Markdown，返回 {"name", "markdown"} 或 {"name", "note"}；路径相对工单目录。"""
    suffix = path.suffix.lower()
    if suffix in PLAIN_SUFFIXES:
        return {"name": path.name, "markdown": path.relative_to(task_dir).as_posix(), "plain": True}
    target = out_dir / (path.name + ".md")
    images = out_dir / (path.name + "_images")
    if suffix != ".xlsx" and suffix not in MARKITDOWN_SUFFIXES:
        return {"name": path.name, "note": "不是可转换的文档，未转换"}
    if suffix in MARKITDOWN_SUFFIXES and not markitdown:
        return {"name": path.name, "note": "未转换（本机没有 markitdown）"}
    if suffix in MARKITDOWN_SUFFIXES and path.stat().st_size > CONVERT_LIMIT:
        return {"name": path.name, "note": f"超过 {CONVERT_LIMIT // MB} MB，未转换"}
    # 哈希含筛选规则版本：规则调整后旧的 Markdown 版会重新生成。
    source = hashlib.sha256(path.read_bytes() + (SHEET_RULE.pattern + CONVERT_VERSION).encode("utf-8")).hexdigest()
    result = {"name": path.name, "markdown": target.relative_to(task_dir).as_posix()}
    try:
        if suffix == ".xlsx":
            result.update(pick_sheets(sheet_titles(path)))
    except (OSError, zipfile.BadZipFile, ElementTree.ParseError, KeyError) as error:
        return {"name": path.name, "note": f"转换失败：{error}"}
    if target.is_file():
        match = SOURCE_HASH.search(target.read_text(encoding="utf-8", errors="replace")[:500])
        if match and match[1] == source:
            return result  # 源文件没变，沿用上次生成的 Markdown。
    try:
        if suffix == ".xlsx":
            text, pictures = xlsx_markdown(path, images.name, set(result["sheets"]))
            note = "> ~~这样划掉的文字~~：策划在原表里加了删除线，已作废，不当需求。\n\n" if "~~" in text else ""
            if result["dropped"]:
                note += ("> 只转换了与客户端相关的工作表（玩法规则、UI、美术需求等）；"
                        f"未转换：{'、'.join(result['dropped'])}，需要时看原件。\n\n")
            if note:
                text = text.replace("\n", "\n\n" + note, 1) if text.startswith("# ") else note + text
        else:
            text, pictures = run_markitdown(markitdown, path), {}
    except (DocsError, OSError, zipfile.BadZipFile, ElementTree.ParseError, KeyError, ValueError) as error:
        return {"name": path.name, "note": f"转换失败：{error}"}
    out_dir.mkdir(parents=True, exist_ok=True)
    if images.exists():
        shutil.rmtree(images)
    if pictures:
        images.mkdir()
        for name, data in pictures.items():
            (images / name).write_bytes(data)
    header = (f"<!-- 由 {path.name} 自动生成，源文件变化时重新生成，不要手工修改 -->\n"
              f"<!-- source-sha256: {source} -->\n\n")
    data = (header + text).encode("utf-8")
    target.write_bytes(data)
    return result


def run_markitdown(command, path):
    try:
        completed = subprocess.run([command, str(path)], capture_output=True, timeout=600,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as error:
        raise DocsError(f"markitdown 无法运行：{error}") from None
    if completed.returncode:
        raise DocsError(decode(completed.stderr).strip()[-300:] or "markitdown 失败")
    return decode(completed.stdout)


def zip_xml(archive, name):
    return ElementTree.fromstring(archive.read(name))


def rels(archive, part):
    """读取 part 的关系表：{rId: 目标 part 的包内路径}。"""
    folder, base = posixpath.split(part)
    rel_path = posixpath.join(folder, "_rels", base + ".rels")
    if rel_path not in archive.namelist():
        return {}
    result = {}
    for rel in zip_xml(archive, rel_path).findall("rel:Relationship", NS):
        target = rel.get("Target", "")
        if rel.get("TargetMode") == "External":
            continue
        result[rel.get("Id")] = posixpath.normpath(target.lstrip("/") if target.startswith("/")
                                                   else posixpath.join(folder, target))
    return result


def column_index(ref):
    letters = re.match(r"[A-Z]+", ref)[0]
    value = 0
    for char in letters:
        value = value * 26 + ord(char) - 64
    return value - 1


def column_name(index):
    name = ""
    index += 1
    while index:
        index, rest = divmod(index - 1, 26)
        name = chr(65 + rest) + name
    return name


def struck(font):
    """字体设置里有没有删除线。"""
    node = font.find("m:strike", NS) if font is not None else None
    return node is not None and node.get("val", "1") not in ("0", "false")


def struck_styles(archive, names):
    """带删除线的单元格样式编号。"""
    if "xl/styles.xml" not in names:
        return set()
    root = zip_xml(archive, "xl/styles.xml")
    fonts = [struck(font) for font in root.findall("m:fonts/m:font", NS)]
    return {str(index) for index, style in enumerate(root.findall("m:cellXfs/m:xf", NS))
            if int(style.get("fontId", 0)) < len(fonts) and fonts[int(style.get("fontId", 0))]}


def text_runs(item):
    """一段文字拆成 [(文字, 是否划掉)]；没单独设字体的部分是 None，跟随单元格。"""
    runs = [(node.text or "", None) for node in item.findall("m:t", NS)]
    for run in item.findall("m:r", NS):
        font = run.find("m:rPr", NS)
        runs.append(("".join(node.text or "" for node in run.findall("m:t", NS)), None if font is None else struck(font)))
    return runs


def mark_struck(runs, cell_struck):
    """拼成一段文字，划掉的部分写成 ~~文字~~。"""
    merged = []
    for text, strike in runs:
        strike = cell_struck if strike is None else strike
        if merged and merged[-1][1] == strike:
            merged[-1][0] += text
        else:
            merged.append([text, strike])
    return "".join(re.sub(r"^(\s*)(.*?)(\s*)$", r"\1~~\2~~\3", text, count=1, flags=re.S) if strike and text.strip() else text
                   for text, strike in merged)


def cell_text(cell, shared, struck_cells=frozenset()):
    strike = cell.get("s", "0") in struck_cells
    if cell.get("t") == "inlineStr":
        return "".join(mark_struck(text_runs(node), strike) for node in cell.findall("m:is", NS))
    if cell.get("t") == "s":
        value = cell.find("m:v", NS)
        return mark_struck(shared[int(value.text)], strike) if value is not None and value.text else ""
    return mark_struck([(plain_value(cell), None)], strike)


def plain_value(cell):
    kind = cell.get("t")
    value = cell.find("m:v", NS)
    text = value.text if value is not None and value.text is not None else ""
    if kind == "b":
        return "TRUE" if text == "1" else "FALSE"
    return text


def table_cell(value):
    return value.replace("\\", "\\\\").replace("|", "\\|").replace("\r\n", "\n").replace("\n", "<br>").strip()


def sheet_titles(path):
    """工作簿里的工作表名，按顺序。"""
    with zipfile.ZipFile(path) as archive:
        workbook = zip_xml(archive, "xl/workbook.xml")
    return [sheet.get("name") for sheet in workbook.findall("m:sheets/m:sheet", NS)]


def pick_sheets(titles):
    """按 SHEET_RULE 挑出与客户端相关的工作表；一张都没命中时全部保留，避免生成空文档。"""
    kept = [title for title in titles if SHEET_RULE.search(title)]
    if not kept:
        return {"sheets": list(titles), "dropped": [], "fallback": True}
    return {"sheets": kept, "dropped": [title for title in titles if title not in kept]}


def xlsx_markdown(path, images_dir, sheets=None):
    """xlsx 转 Markdown：每个工作表一个表格，图片按锚点单元格放在表后（WPS 单元格图片放进单元格）。

    sheets 给出时只转换这些工作表（按名字）。
    """
    pictures = {}
    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
        shared = []
        if "xl/sharedStrings.xml" in names:
            for item in zip_xml(archive, "xl/sharedStrings.xml").findall("m:si", NS):
                shared.append(text_runs(item))
        struck_cells = struck_styles(archive, names)
        workbook = zip_xml(archive, "xl/workbook.xml")
        workbook_rels = rels(archive, "xl/workbook.xml")
        cell_images = wps_cell_images(archive, names)
        out = [f"# {path.name}", ""]
        for number, sheet in enumerate(workbook.findall("m:sheets/m:sheet", NS), 1):
            title = sheet.get("name")
            part = workbook_rels.get(sheet.get(R_ID))
            if not part or part not in names or (sheets is not None and title not in sheets):
                continue
            root = zip_xml(archive, part)
            grid = {}
            prefix = f"s{number:02d}"
            for cell in root.iter(f"{{{NS['m']}}}c"):
                ref = cell.get("r")
                if not ref:
                    continue
                row = int(re.search(r"\d+", ref)[0])
                col = column_index(ref)
                formula = cell.find("m:f", NS)
                text = cell_text(cell, shared, struck_cells)
                match = re.search(r'DISPIMG\("([^"]+)"', (formula.text or "") if formula is not None else "")
                if match and match[1] in cell_images:
                    data, extension = cell_images[match[1]]
                    image = f"{prefix}_cell{len(pictures) + 1:02d}{extension}"
                    pictures[image] = data
                    text = f"![]({images_dir}/{image})"
                else:
                    text = table_cell(text)
                if text:
                    grid[(row, col)] = text
            out += [f"## {title}", ""]
            if grid:
                rows = sorted({row for row, _ in grid})
                cols = range(min(col for _, col in grid), max(col for _, col in grid) + 1)
                out.append("| 行 | " + " | ".join(column_name(col) for col in cols) + " |")
                out.append("| --- |" + " --- |" * len(cols))
                for row in rows:
                    out.append(f"| {row} | " + " | ".join(grid.get((row, col), "") for col in cols) + " |")
                out.append("")
            else:
                out += ["（空表）", ""]
            for index, (anchor, data, extension) in enumerate(sheet_drawings(archive, part, names), 1):
                image = f"{prefix}_img{index:02d}{extension}"
                pictures[image] = data
                out += [f"![{title} {anchor}]({images_dir}/{image})", f"（图片锚点：{anchor}）", ""]
    return "\n".join(out).rstrip("\n") + "\n", pictures


def image_suffix(name):
    suffix = posixpath.splitext(name)[1].lower()
    return suffix if suffix in (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".emf", ".wmf") else ".bin"


def sheet_drawings(archive, sheet_part, names):
    """返回工作表浮动图片 [(锚点单元格, 数据, 扩展名)]，按锚点行列排序。"""
    result = []
    for drawing in rels(archive, sheet_part).values():
        if "/drawings/" not in drawing or drawing not in names:
            continue
        media = rels(archive, drawing)
        root = zip_xml(archive, drawing)
        for anchor in list(root):
            start = anchor.find("xdr:from", NS)
            if start is not None:
                row = int(start.find("xdr:row", NS).text) + 1
                col = int(start.find("xdr:col", NS).text)
                where, order = f"{column_name(col)}{row}", (row, col)
            else:
                where, order = "浮动", (0, 0)
            for blip in anchor.iter(f"{{{NS['a']}}}blip"):
                target = media.get(blip.get(R_EMBED))
                if target and target in names:
                    result.append((order, where, archive.read(target), image_suffix(target)))
    result.sort(key=lambda item: item[0])
    return [(where, data, suffix) for _, where, data, suffix in result]


def wps_cell_images(archive, names):
    """WPS 嵌入单元格的图片：{图片名: (数据, 扩展名)}，单元格公式里是 DISPIMG("图片名", 1)。"""
    part = "xl/cellimages.xml"
    if part not in names:
        return {}
    media = rels(archive, part)
    result = {}
    for pic in zip_xml(archive, part).iter(f"{{{NS['xdr']}}}pic"):
        props = pic.find("xdr:nvPicPr/xdr:cNvPr", NS)
        blip = next(pic.iter(f"{{{NS['a']}}}blip"), None)
        if props is None or blip is None:
            continue
        target = media.get(blip.get(R_EMBED))
        if target and target in names:
            result[props.get("name")] = (archive.read(target), image_suffix(target))
    return result
