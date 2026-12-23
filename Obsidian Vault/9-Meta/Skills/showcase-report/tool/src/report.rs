//! showcase.json 的校验、剪辑和 HTML 生成。版式固定：场景 → 带编号的待确认表 → 文字小节 → 附件。
use crate::ffmpeg::{self, fmt, round2};
use crate::{obj, Res};
use base64::Engine;
use serde_json::{json, Map, Value};
use std::path::{Path, PathBuf};

const TOP_FIELDS: &[&str] = &["title", "lead", "embed", "scenes", "todo", "sections", "attachments"];
const SCENE_FIELDS: &[&str] = &["id", "title", "nav", "tag", "video", "clip", "poster", "notes"];
const TODO_FIELDS: &[&str] = &["title", "columns", "rows"];
const SECTION_FIELDS: &[&str] = &["id", "title", "blocks"];
const RESERVED_IDS: &[&str] = &["todo", "attachments"];

pub const CSS: &str = include_str!("report.css");

#[derive(Debug)]
pub struct Scene {
    pub id: String,
    pub title: String,
    pub nav: String,
    pub tag: String,
    pub video: PathBuf,
    pub clip: (f64, f64),
    pub poster: f64,
    pub notes: Vec<String>,
}

#[derive(Debug)]
pub struct Todo {
    pub title: String,
    pub columns: Vec<String>,
    pub rows: Vec<Vec<String>>,
}

#[derive(Debug)]
pub enum Block {
    Para(String),
    List(&'static str, Vec<String>),
}

#[derive(Debug)]
pub struct Section {
    pub id: String,
    pub title: String,
    pub blocks: Vec<Block>,
}

#[derive(Debug)]
pub struct Report {
    pub title: String,
    pub lead: String,
    pub embed: bool,
    pub scenes: Vec<Scene>,
    pub todo: Option<Todo>,
    pub sections: Vec<Section>,
    pub attachments: Vec<PathBuf>,
}

fn check_fields<'a>(value: &'a Value, allowed: &[&str], at: &str) -> Res<&'a Map<String, Value>> {
    let map = value.as_object().ok_or_else(|| format!("{at} 应为对象"))?;
    let mut unknown: Vec<&str> = map.keys().map(String::as_str).filter(|k| !allowed.contains(k)).collect();
    unknown.sort();
    if !unknown.is_empty() {
        return Err(format!("{at} 有不认识的字段：{}", unknown.join(", ")));
    }
    Ok(map)
}

fn need_text(map: &Map<String, Value>, key: &str, at: &str) -> Res<String> {
    match map.get(key).and_then(Value::as_str) {
        Some(s) if !s.trim().is_empty() => Ok(s.to_string()),
        _ => Err(format!("{at} 缺少 {key}（非空字符串）")),
    }
}

fn opt_text(map: &Map<String, Value>, key: &str, at: &str) -> Res<String> {
    match map.get(key) {
        None => Ok(String::new()),
        Some(Value::String(s)) => Ok(s.clone()),
        Some(_) => Err(format!("{at}.{key} 应为字符串")),
    }
}

fn text_list(value: Option<&Value>, at: &str) -> Res<Vec<String>> {
    let Some(value) = value else { return Ok(Vec::new()) };
    let list = value.as_array().ok_or_else(|| format!("{at} 应为字符串数组"))?;
    list.iter().map(|v| v.as_str().map(str::to_string).ok_or_else(|| format!("{at} 应为字符串数组"))).collect()
}

fn number(value: &Value) -> Option<f64> {
    if value.is_boolean() { None } else { value.as_f64() }
}

/// 相对路径先按 showcase.json 所在目录找，再按 root 找。
fn resolve(raw: &str, base: &Path, root: Option<&Path>) -> Res<PathBuf> {
    let path = PathBuf::from(raw);
    let mut tries = Vec::new();
    if path.is_absolute() {
        tries.push(path.clone());
    } else {
        tries.push(base.join(&path));
        if let Some(root) = root {
            tries.push(root.join(&path));
        }
    }
    tries
        .into_iter()
        .find(|p| p.is_file())
        .map(|p| std::path::absolute(&p).unwrap_or(p))
        .ok_or_else(|| format!("找不到文件：{raw}"))
}

fn check_id(id: &str, ids: &mut Vec<String>, at: &str) -> Res<()> {
    let ok_shape = id.chars().next().is_some_and(|c| c.is_ascii_alphabetic())
        && id.chars().all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '-');
    if !ok_shape || ids.iter().any(|x| x == id) || RESERVED_IDS.contains(&id) {
        return Err(format!("{at}.id 需为字母开头的英文标识且不重复（不能用 todo、attachments）：{id}"));
    }
    ids.push(id.to_string());
    Ok(())
}

pub fn load(source: &Path, root: Option<&Path>) -> Res<Report> {
    let text = std::fs::read_to_string(source).map_err(|e| format!("读不了 {}：{e}", source.display()))?;
    let text = text.trim_start_matches('\u{feff}');
    let data: Value = serde_json::from_str(text).map_err(|e| format!("{} 不是合法的 JSON：{e}", source.display()))?;
    let top = check_fields(&data, TOP_FIELDS, "showcase.json")?;
    let base = source.parent().unwrap_or(Path::new("."));
    let embed = match top.get("embed") {
        None => true,
        Some(Value::Bool(b)) => *b,
        Some(_) => return Err("embed 应为 true 或 false".into()),
    };
    let mut ids = Vec::new();
    let scenes_raw = top.get("scenes").and_then(Value::as_array).filter(|a| !a.is_empty()).ok_or("scenes 至少要有一段")?;
    let mut scenes = Vec::new();
    for (i, raw) in scenes_raw.iter().enumerate() {
        let at = format!("scenes[{}]", i + 1);
        let map = check_fields(raw, SCENE_FIELDS, &at)?;
        let id = need_text(map, "id", &at)?;
        check_id(&id, &mut ids, &at)?;
        let title = need_text(map, "title", &at)?;
        let clip = map.get("clip").and_then(Value::as_array).filter(|a| a.len() == 2).and_then(|a| Some((number(&a[0])?, number(&a[1])?)));
        let clip = match clip {
            Some((a, b)) if a >= 0.0 && b > a => (a, b),
            _ => return Err(format!("{at}.clip 应为 [开始秒, 结束秒]，且结束晚于开始")),
        };
        let length = clip.1 - clip.0;
        let poster = match map.get("poster") {
            None => round2(length / 3.0),
            Some(v) => number(v).ok_or_else(|| format!("{at}.poster 应为数字"))?,
        };
        if !(0.0..length).contains(&poster) {
            return Err(format!("{at}.poster 应为片段内的秒数（0 到 {} 之间）", fmt(length)));
        }
        let video = map.get("video").and_then(Value::as_str).ok_or_else(|| format!("{at}.video 应为视频文件路径"))?;
        let nav = opt_text(map, "nav", &at)?;
        scenes.push(Scene {
            nav: if nav.trim().is_empty() { title.clone() } else { nav },
            id,
            title,
            tag: opt_text(map, "tag", &at)?,
            video: resolve(video, base, root).map_err(|e| format!("{at}.video {e}"))?,
            clip,
            poster,
            notes: text_list(map.get("notes"), &format!("{at}.notes"))?,
        });
    }
    let todo = match top.get("todo") {
        None => None,
        Some(raw) => {
            let map = check_fields(raw, TODO_FIELDS, "todo")?;
            let columns = match map.get("columns") {
                None => vec!["内容".into(), "视频里用的".into(), "需要".into()],
                some => text_list(some, "todo.columns")?,
            };
            if columns.is_empty() {
                return Err("todo.columns 至少要有一列".into());
            }
            let rows_raw = map.get("rows").and_then(Value::as_array).filter(|a| !a.is_empty()).ok_or("todo.rows 至少要有一行")?;
            let mut rows = Vec::new();
            for (i, row) in rows_raw.iter().enumerate() {
                let row = text_list(Some(row), &format!("todo.rows[{}]", i + 1))?;
                if row.len() != columns.len() {
                    return Err(format!("todo.rows[{}] 的列数应与 columns 一致（{} 列）", i + 1, columns.len()));
                }
                rows.push(row);
            }
            let title = match map.get("title").and_then(Value::as_str) {
                Some(t) if !t.trim().is_empty() => t.to_string(),
                _ => "需要确认和提供的内容".into(),
            };
            Some(Todo { title, columns, rows })
        }
    };
    let mut sections = Vec::new();
    let sections_raw = match top.get("sections") {
        None => Vec::new(),
        Some(v) => v.as_array().cloned().ok_or("sections 应为数组")?,
    };
    for (i, raw) in sections_raw.iter().enumerate() {
        let at = format!("sections[{}]", i + 1);
        let map = check_fields(raw, SECTION_FIELDS, &at)?;
        let id = need_text(map, "id", &at)?;
        check_id(&id, &mut ids, &at)?;
        let blocks_raw = map.get("blocks").and_then(Value::as_array).filter(|a| !a.is_empty()).ok_or_else(|| format!("{at}.blocks 至少要有一项"))?;
        let mut blocks = Vec::new();
        for (j, block) in blocks_raw.iter().enumerate() {
            let bat = format!("{at}.blocks[{}]", j + 1);
            match block {
                Value::String(s) => blocks.push(Block::Para(s.clone())),
                Value::Object(m) => {
                    check_fields(block, &["ol", "ul"], &bat)?;
                    if m.len() != 1 {
                        return Err(format!("{bat} 只能是 ol 或 ul 之一"));
                    }
                    let (kind, items) = m.iter().next().unwrap();
                    let kind: &'static str = if kind == "ol" { "ol" } else { "ul" };
                    blocks.push(Block::List(kind, text_list(Some(items), &bat)?));
                }
                _ => return Err(format!("{bat} 应为段落字符串或 {{\"ol\"/\"ul\": [...]}}")),
            }
        }
        sections.push(Section { id, title: need_text(map, "title", &at)?, blocks });
    }
    let mut attachments = Vec::new();
    for item in text_list(top.get("attachments"), "attachments")? {
        attachments.push(resolve(&item, base, root).map_err(|e| format!("attachments {e}"))?);
    }
    Ok(Report {
        title: need_text(top, "title", "showcase.json")?,
        lead: opt_text(top, "lead", "showcase.json")?,
        embed,
        scenes,
        todo,
        sections,
        attachments,
    })
}

fn escape(text: &str, quote: bool) -> String {
    let mut out = String::with_capacity(text.len());
    for c in text.chars() {
        match c {
            '&' => out.push_str("&amp;"),
            '<' => out.push_str("&lt;"),
            '>' => out.push_str("&gt;"),
            '"' if quote => out.push_str("&quot;"),
            '\'' if quote => out.push_str("&#x27;"),
            _ => out.push(c),
        }
    }
    out
}

/// 转义后支持两种行内标记：**加粗**、`代码`。
pub fn inline(text: &str) -> String {
    let text = escape(text, false);
    let code = regex::Regex::new(r"`([^`]+)`").unwrap();
    let bold = regex::Regex::new(r"\*\*(.+?)\*\*").unwrap();
    let text = code.replace_all(&text, "<code>$1</code>");
    bold.replace_all(&text, "<strong>$1</strong>").into_owned()
}

/// media：每个场景的 (视频 src, 封面 src)，与 scenes 顺序一致。
pub fn render(report: &Report, media: &[(String, String)]) -> String {
    let mut parts = Vec::new();
    let mut nav = Vec::new();
    for (scene, (src, poster)) in report.scenes.iter().zip(media) {
        let tag = if scene.tag.is_empty() { String::new() } else { format!(r#"<span class="tag">{}</span>"#, inline(&scene.tag)) };
        let notes: String = scene.notes.iter().map(|n| format!("<p>{}</p>", inline(n))).collect();
        parts.push(format!(
            r#"<section id="{id}"><div class="head"><h2>{title}</h2>{tag}</div><video controls loop muted playsinline preload="metadata" poster="{poster}" src="{src}"></video><div class="notes">{notes}</div></section>"#,
            id = scene.id,
            title = inline(&scene.title),
        ));
        nav.push(format!(r##"<a href="#{}">{}</a>"##, scene.id, inline(&scene.nav)));
    }
    if let Some(todo) = &report.todo {
        let head: String = std::iter::once("编号".to_string()).chain(todo.columns.iter().cloned()).map(|c| format!("<th>{}</th>", inline(&c))).collect();
        let rows: String = todo
            .rows
            .iter()
            .enumerate()
            .map(|(i, row)| {
                let mut cells = format!(r#"<td class="no">{}</td><td class="key">{}</td>"#, i + 1, inline(&row[0]));
                for (column, value) in todo.columns.iter().zip(row).skip(1) {
                    cells.push_str(&format!(r#"<td data-label="{}">{}</td>"#, escape(column, true), inline(value)));
                }
                format!("<tr>{cells}</tr>")
            })
            .collect();
        parts.push(format!(
            r#"<section id="todo"><h2>{}</h2><div class="scroll"><table><thead><tr>{head}</tr></thead><tbody>{rows}</tbody></table></div></section>"#,
            inline(&todo.title)
        ));
        nav.push(format!(r##"<a href="#todo">{}</a>"##, inline(&todo.title)));
    }
    for section in &report.sections {
        let body: String = section
            .blocks
            .iter()
            .map(|b| match b {
                Block::Para(p) => format!("<p>{}</p>", inline(p)),
                Block::List(kind, items) => format!("<{kind}>{}</{kind}>", items.iter().map(|i| format!("<li>{}</li>", inline(i))).collect::<String>()),
            })
            .collect();
        parts.push(format!(r#"<section id="{}" class="text"><h2>{}</h2>{body}</section>"#, section.id, inline(&section.title)));
        nav.push(format!(r##"<a href="#{}">{}</a>"##, section.id, inline(&section.title)));
    }
    if !report.attachments.is_empty() {
        let items: String = report
            .attachments
            .iter()
            .map(|p| {
                let name = escape(&p.file_name().unwrap_or_default().to_string_lossy(), true);
                format!(r#"<li><a href="{name}"><code>{name}</code></a></li>"#)
            })
            .collect();
        parts.push(format!(r#"<section id="attachments" class="text"><h2>附件</h2><p>和本报告放在同一个文件夹里。</p><ul>{items}</ul></section>"#));
    }
    let title = inline(&report.title);
    let lead = if report.lead.is_empty() { String::new() } else { format!(r#"<p class="lead">{}</p>"#, inline(&report.lead)) };
    format!(
        "<!doctype html>\n<html lang=\"zh-CN\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\"><title>{title}</title><style>{CSS}</style></head><body><main>\n<h1>{title}</h1>{lead}<nav>{}</nav>\n{}\n</main></body></html>\n",
        nav.concat(),
        parts.join("\n")
    )
}

pub fn safe_name(title: &str) -> String {
    let name: String = title.chars().map(|c| if r#"\/:*?"<>|"#.contains(c) { '_' } else { c }).collect();
    let name = name.trim().to_string();
    if name.is_empty() { "report".into() } else { name }
}

fn summary(report: &Report) -> Map<String, Value> {
    obj(json!({
        "title": report.title, "embed": report.embed, "scenes": report.scenes.len(),
        "todo": report.todo.as_ref().map(|t| t.rows.len()).unwrap_or(0), "sections": report.sections.len(),
        "attachments": report.attachments.iter().map(|p| p.file_name().unwrap_or_default().to_string_lossy().to_string()).collect::<Vec<_>>(),
    }))
}

pub fn check(source: &Path, root: Option<&Path>) -> Res<Map<String, Value>> {
    let report = load(source, root)?;
    Ok(summary(&report))
}

/// 剪出片段并截封面，返回片段时长（秒）。
fn cut(ffmpeg: &Path, scene: &Scene, video: &Path, image: &Path) -> Res<f64> {
    let common = ["-hide_banner", "-loglevel", "error", "-y"];
    let mut clip: Vec<String> = common.iter().map(|s| s.to_string()).collect();
    clip.extend(
        [
            "-ss", &fmt(scene.clip.0), "-to", &fmt(scene.clip.1), "-i", &scene.video.to_string_lossy(), "-an", "-c:v", "libx264",
            "-preset", "slow", "-crf", "20", "-pix_fmt", "yuv420p", "-r", "30", "-movflags", "+faststart", &video.to_string_lossy(),
        ]
        .iter()
        .map(|s| s.to_string()),
    );
    ffmpeg::run_checked(ffmpeg, &clip, &format!("剪辑 {} ", scene.id))?;
    let mut shot: Vec<String> = common.iter().map(|s| s.to_string()).collect();
    shot.extend(
        ["-ss", &fmt(scene.poster), "-i", &video.to_string_lossy(), "-frames:v", "1", "-update", "1", "-q:v", "4", &image.to_string_lossy()]
            .iter()
            .map(|s| s.to_string()),
    );
    ffmpeg::run_checked(ffmpeg, &shot, &format!("截 {} 的封面", scene.id))?;
    if !video.is_file() || !image.is_file() {
        return Err(format!("剪辑 {} 没有生成文件", scene.id));
    }
    Ok(round2(scene.clip.1 - scene.clip.0))
}

fn data_uri(path: &Path, mime: &str) -> Res<String> {
    let bytes = std::fs::read(path).map_err(|e| format!("读不了 {}：{e}", path.display()))?;
    Ok(format!("data:{mime};base64,{}", base64::engine::general_purpose::STANDARD.encode(bytes)))
}

pub fn build(source: &Path, root: Option<&Path>) -> Res<Map<String, Value>> {
    let source = std::path::absolute(source).map_err(|e| format!("路径不对：{e}"))?;
    let report = load(&source, root)?;
    let ffmpeg = ffmpeg::locate()?;
    let out_dir = source.parent().unwrap_or(Path::new(".")).to_path_buf();
    let work = if report.embed {
        std::env::temp_dir().join(format!("showcase-build-{}", std::process::id()))
    } else {
        out_dir.join("videos")
    };
    std::fs::create_dir_all(&work).map_err(|e| format!("建不了目录 {}：{e}", work.display()))?;
    let result = (|| -> Res<(PathBuf, Vec<Value>)> {
        let mut media = Vec::new();
        let mut clips = Vec::new();
        for scene in &report.scenes {
            let video = work.join(format!("{}.mp4", scene.id));
            let image = work.join(format!("{}.jpg", scene.id));
            let seconds = cut(&ffmpeg, scene, &video, &image)?;
            let mb = round2(std::fs::metadata(&video).map(|m| m.len()).unwrap_or(0) as f64 / 1e6);
            clips.push(json!({"id": scene.id, "seconds": seconds, "mb": mb}));
            media.push(if report.embed {
                (data_uri(&video, "video/mp4")?, data_uri(&image, "image/jpeg")?)
            } else {
                (format!("videos/{}.mp4", scene.id), format!("videos/{}.jpg", scene.id))
            });
        }
        let page = out_dir.join(format!("{}.html", safe_name(&report.title)));
        std::fs::write(&page, render(&report, &media)).map_err(|e| format!("写不了 {}：{e}", page.display()))?;
        Ok((page, clips))
    })();
    if report.embed {
        let _ = std::fs::remove_dir_all(&work);
    }
    let (page, clips) = result?;
    for item in &report.attachments {
        let target = out_dir.join(item.file_name().unwrap_or_default());
        if std::path::absolute(&target).ok().as_deref() != Some(item.as_path()) {
            std::fs::copy(item, &target).map_err(|e| format!("拷不了附件 {}：{e}", item.display()))?;
        }
    }
    let mut out = summary(&report);
    out.insert("html".into(), json!(page.to_string_lossy()));
    out.insert("mb".into(), json!(round2(std::fs::metadata(&page).map(|m| m.len()).unwrap_or(0) as f64 / 1e6)));
    out.insert("clips".into(), Value::Array(clips));
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Dir(PathBuf);
    impl Drop for Dir {
        fn drop(&mut self) {
            let _ = std::fs::remove_dir_all(&self.0);
        }
    }

    fn setup(name: &str, data: Value) -> (Dir, PathBuf) {
        let dir = std::env::temp_dir().join(format!("showcase-test-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(dir.join("raw")).unwrap();
        std::fs::write(dir.join("raw/a.mp4"), b"x").unwrap();
        std::fs::write(dir.join("Skill.py"), b"x = 1\n").unwrap();
        let path = dir.join("showcase.json");
        std::fs::write(&path, serde_json::to_string(&data).unwrap()).unwrap();
        (Dir(dir), path)
    }

    fn sample() -> Value {
        json!({
            "title": "演示<报告>", "lead": "共 **2** 项",
            "scenes": [
                {"id": "main", "title": "主界面：登场", "nav": "登场", "tag": "战斗外", "video": "raw/a.mp4", "clip": [1, 4], "poster": 1, "notes": ["说明 `code`", "补充"]},
                {"id": "war", "title": "战斗", "video": "raw/a.mp4", "clip": [0, 3]},
            ],
            "todo": {"rows": [["造型", "占位", "正式<造型>"], ["底图", "旧图", "新图"]]},
            "sections": [{"id": "config", "title": "怎么配", "blocks": ["段落", {"ol": ["一", "二"]}]}],
            "attachments": ["Skill.py"],
        })
    }

    #[test]
    fn renders_fixed_layout() {
        let (_dir, path) = setup("render", sample());
        let report = load(&path, None).unwrap();
        assert_eq!(report.scenes[1].poster, 1.0);
        assert_eq!(report.scenes[1].nav, "战斗");
        let media = vec![("v1".to_string(), "p1".to_string()), ("v2".to_string(), "p2".to_string())];
        let html = render(&report, &media);
        assert!(html.contains("<title>演示&lt;报告&gt;</title>"));
        assert!(html.contains("共 <strong>2</strong> 项"));
        assert!(html.contains("<code>code</code>"));
        assert!(html.contains(r#"<td class="no">2</td>"#));
        assert!(html.contains("正式&lt;造型&gt;"));
        assert!(html.contains(r#"data-label="需要""#));
        assert!(html.contains("<ol><li>一</li><li>二</li></ol>"));
        assert!(html.contains(r##"<a href="#main">登场</a>"##));
        assert!(html.contains(r#"poster="p2" src="v2""#));
        assert!(html.contains(r#"<a href="Skill.py">"#));
        assert_eq!(safe_name("演示<报告>"), "演示_报告_");
    }

    #[test]
    fn rejects_bad_input() {
        let cases: Vec<(Value, &str)> = vec![
            (json!({"extra": 1}), "不认识的字段"),
            (json!({"scenes": []}), "scenes"),
            (json!({"scenes": [{"id": "a", "title": "t", "video": "raw/a.mp4", "clip": [3, 1]}]}), "clip"),
            (json!({"scenes": [{"id": "a", "title": "t", "video": "raw/a.mp4", "clip": [0, 2], "poster": 5}]}), "poster"),
            (json!({"scenes": [{"id": "a", "title": "t", "video": "nope.mp4", "clip": [0, 2]}]}), "找不到文件"),
            (json!({"scenes": [{"id": "a", "title": "t", "video": "raw/a.mp4", "clip": [0, 2]}, {"id": "a", "title": "t", "video": "raw/a.mp4", "clip": [0, 2]}]}), "不重复"),
            (json!({"scenes": [{"id": "todo", "title": "t", "video": "raw/a.mp4", "clip": [0, 2]}]}), "不重复"),
            (json!({"todo": {"rows": [["只有一列"]]}}), "列数"),
            (json!({"sections": [{"id": "s", "title": "t", "blocks": [{"ol": ["a"], "ul": ["b"]}]}]}), "之一"),
            (json!({"embed": "yes"}), "embed"),
        ];
        for (override_, message) in cases {
            let mut data = sample();
            for (k, v) in override_.as_object().unwrap() {
                data[k] = v.clone();
            }
            let (_dir, path) = setup("bad", data);
            let err = load(&path, None).unwrap_err();
            assert!(err.contains(message), "{message} 不在：{err}");
        }
    }

    #[test]
    fn resolves_against_root() {
        let mut data = sample();
        data["scenes"][0]["video"] = json!("other/b.mp4");
        let (dir, path) = setup("root", data);
        let root = dir.0.join("rootdir");
        std::fs::create_dir_all(root.join("other")).unwrap();
        std::fs::write(root.join("other/b.mp4"), b"x").unwrap();
        assert!(load(&path, None).is_err());
        assert!(load(&path, Some(&root)).unwrap().scenes[0].video.ends_with("b.mp4"));
    }
}
