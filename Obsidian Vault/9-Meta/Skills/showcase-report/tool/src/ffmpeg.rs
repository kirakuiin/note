//! ffmpeg 的定位、配置和调用。默认用 POPO 自带的 ffmpeg（带 gdigrab 和 libx264）。
use crate::{obj, Res};
use serde_json::{json, Map, Value};
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Output, Stdio};

pub const CREATE_NO_WINDOW: u32 = 0x0800_0000;
const POPO_SUFFIXES: [&str; 2] = [r"popo\POPORecorder\ffmpeg.exe", r"POPORecorder\ffmpeg.exe"];

/// 工具自己的数据目录：%APPDATA%\showcase。
pub fn data_dir() -> PathBuf {
    let base = std::env::var_os("APPDATA").map(PathBuf::from).unwrap_or_else(std::env::temp_dir);
    let dir = base.join("showcase");
    let _ = std::fs::create_dir_all(&dir);
    dir
}

fn config_path() -> PathBuf {
    data_dir().join("config.json")
}

/// 不弹黑窗口地运行 ffmpeg 并收集输出。
pub fn run(ffmpeg: &Path, args: &[String]) -> std::io::Result<Output> {
    Command::new(ffmpeg).args(args).stdin(Stdio::null()).creation_flags(CREATE_NO_WINDOW).output()
}

/// 该 ffmpeg 是否同时有 gdigrab 输入和 libx264 编码器。
pub fn usable(path: &Path) -> bool {
    if !path.is_file() {
        return false;
    }
    let ask = |flag: &str| run(path, &["-hide_banner".into(), flag.into()]).map(|o| o.stdout).unwrap_or_default();
    let has = |hay: &[u8], needle: &[u8]| hay.windows(needle.len()).any(|w| w == needle);
    has(&ask("-devices"), b"gdigrab") && has(&ask("-encoders"), b"libx264")
}

/// 注册表卸载信息里 POPO 的安装目录。
fn popo_install_dirs() -> Vec<PathBuf> {
    let keys = [
        r"HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
        r"HKLM\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall",
        r"HKCU\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
    ];
    let mut dirs = Vec::new();
    for key in keys {
        let Ok(out) = Command::new("reg").args(["query", key, "/s", "/f", "POPO", "/d"]).creation_flags(CREATE_NO_WINDOW).output() else {
            continue;
        };
        // reg 的输出是本机代码页；路径里通常只有 ASCII，非 ASCII 的行解码不对也只是找不到
        let text = String::from_utf8_lossy(&out.stdout).to_string();
        let mut block_is_popo = false;
        let mut block: Vec<String> = Vec::new();
        let flush = |block: &mut Vec<String>, is_popo: bool, dirs: &mut Vec<PathBuf>| {
            if is_popo {
                for line in block.iter() {
                    for name in ["InstallLocation", "DisplayIcon", "UninstallString"] {
                        if let Some(rest) = line.trim().strip_prefix(name) {
                            if let Some(value) = rest.trim().strip_prefix("REG_SZ").or_else(|| rest.trim().strip_prefix("REG_EXPAND_SZ")) {
                                let value = value.trim().trim_matches('"');
                                let path = PathBuf::from(value.split(',').next().unwrap_or(value));
                                let dir = if path.extension().is_some() { path.parent().map(Path::to_path_buf) } else { Some(path) };
                                if let Some(dir) = dir {
                                    if !dir.as_os_str().is_empty() {
                                        dirs.push(dir);
                                    }
                                }
                            }
                        }
                    }
                }
            }
            block.clear();
        };
        for line in text.lines() {
            if line.starts_with("HKEY_") {
                flush(&mut block, block_is_popo, &mut dirs);
                block_is_popo = false;
            } else if line.contains("DisplayName") && line.to_uppercase().contains("POPO") {
                block_is_popo = true;
            }
            block.push(line.to_string());
        }
        flush(&mut block, block_is_popo, &mut dirs);
    }
    dirs
}

/// 按顺序列出候选：环境变量 → PATH → POPO 默认安装路径 → 注册表里 POPO 的安装目录。
fn candidates() -> Vec<PathBuf> {
    let mut list = Vec::new();
    if let Some(p) = std::env::var_os("SHOWCASE_FFMPEG") {
        list.push(PathBuf::from(p));
    }
    if let Some(paths) = std::env::var_os("PATH") {
        for dir in std::env::split_paths(&paths) {
            list.push(dir.join("ffmpeg.exe"));
        }
    }
    let mut roots = Vec::new();
    for var in ["ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA", "ProgramW6432"] {
        if let Some(base) = std::env::var_os(var) {
            roots.push(PathBuf::from(&base).join(r"Netease\POPO"));
            roots.push(PathBuf::from(&base).join(r"NetEase\POPO"));
        }
    }
    roots.extend(popo_install_dirs());
    for root in roots {
        for suffix in POPO_SUFFIXES {
            list.push(root.join(suffix));
        }
        list.push(root.join("ffmpeg.exe"));
    }
    let mut seen = std::collections::HashSet::new();
    list.retain(|p| seen.insert(p.to_string_lossy().to_lowercase()));
    list
}

fn read_config() -> Option<PathBuf> {
    let text = std::fs::read_to_string(config_path()).ok()?;
    let value: Value = serde_json::from_str(&text).ok()?;
    value.get("ffmpeg")?.as_str().map(PathBuf::from)
}

fn search() -> Option<PathBuf> {
    candidates().into_iter().find(|p| usable(p))
}

/// 取可用的 ffmpeg：先用配置，配置失效时重新查找（不写配置）。
pub fn locate() -> Res<PathBuf> {
    if let Some(path) = read_config() {
        if path.is_file() {
            return Ok(path);
        }
    }
    search().ok_or_else(|| "没有找到可用的 ffmpeg：请先安装 POPO，或运行 showcase init --ffmpeg <ffmpeg.exe 路径>".to_string())
}

pub fn init(given: Option<PathBuf>) -> Res<Map<String, Value>> {
    let (path, source) = match given {
        Some(p) => {
            if !usable(&p) {
                return Err(format!("{} 不可用：需要带 gdigrab 输入和 libx264 编码的 ffmpeg", p.display()));
            }
            (p, "参数")
        }
        None => (search().ok_or("没有找到可用的 ffmpeg：请先安装 POPO，或用 --ffmpeg 指定 ffmpeg.exe 路径")?, "自动查找"),
    };
    let config = json!({"ffmpeg": path.to_string_lossy()});
    std::fs::write(config_path(), serde_json::to_string_pretty(&config).unwrap_or_default())
        .map_err(|e| format!("写不了配置 {}：{}", config_path().display(), e))?;
    let version = run(&path, &["-hide_banner".into(), "-version".into()])
        .map(|o| String::from_utf8_lossy(&o.stdout).lines().next().unwrap_or("").to_string())
        .unwrap_or_default();
    Ok(obj(json!({"ffmpeg": path.to_string_lossy(), "source": source, "version": version, "config": config_path().to_string_lossy()})))
}

/// 视频的基本信息（解析 ffmpeg -i 的输出）。
pub struct Probe {
    pub seconds: f64,
    pub width: u32,
    pub height: u32,
    pub fps: f64,
}

pub fn parse_probe(text: &str) -> Option<Probe> {
    let duration = regex::Regex::new(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)").ok()?.captures(text)?;
    let seconds = duration[1].parse::<f64>().ok()? * 3600.0 + duration[2].parse::<f64>().ok()? * 60.0 + duration[3].parse::<f64>().ok()?;
    let stream = regex::Regex::new(r"Stream #[^\n]*Video:[^\n]*?, (\d{2,5})x(\d{2,5})[^\n]*?, (\d+(?:\.\d+)?) (?:fps|tbr)").ok()?;
    let (width, height, fps) = match stream.captures(text) {
        Some(c) => (c[1].parse().unwrap_or(0), c[2].parse().unwrap_or(0), c[3].parse().unwrap_or(0.0)),
        None => (0, 0, 0.0),
    };
    Some(Probe { seconds, width, height, fps })
}

pub fn probe(ffmpeg: &Path, video: &Path) -> Res<Probe> {
    if !video.is_file() {
        return Err(format!("找不到视频：{}", video.display()));
    }
    let out = run(ffmpeg, &["-hide_banner".into(), "-i".into(), video.to_string_lossy().into()]).map_err(|e| format!("运行 ffmpeg 失败：{e}"))?;
    parse_probe(&String::from_utf8_lossy(&out.stderr)).ok_or_else(|| format!("读不出视频信息：{}", video.display()))
}

pub fn probe_json(video: &Path) -> Res<Map<String, Value>> {
    let p = probe(&locate()?, video)?;
    Ok(obj(json!({"video": video.to_string_lossy(), "seconds": round2(p.seconds), "width": p.width, "height": p.height, "fps": p.fps})))
}

pub fn round2(v: f64) -> f64 {
    (v * 100.0).round() / 100.0
}

/// 运行 ffmpeg，失败时带上它报错的末尾。
pub fn run_checked(ffmpeg: &Path, args: &[String], what: &str) -> Res<()> {
    let out = run(ffmpeg, args).map_err(|e| format!("{what}：运行 ffmpeg 失败：{e}"))?;
    if !out.status.success() {
        let err = String::from_utf8_lossy(&out.stderr);
        let tail: String = err.trim().chars().rev().take(400).collect::<Vec<_>>().into_iter().rev().collect();
        return Err(format!("{what}失败：{tail}"));
    }
    Ok(())
}

pub fn sheet(video: &Path, out: &Path, fps: f64, from: Option<f64>, to: Option<f64>, cols: u32) -> Res<Map<String, Value>> {
    let ffmpeg = locate()?;
    let info = probe(&ffmpeg, video)?;
    let start = from.unwrap_or(0.0).max(0.0);
    let stop = to.unwrap_or(info.seconds).min(info.seconds);
    if !(fps > 0.0) || stop <= start || cols == 0 {
        return Err("区间或参数不对：需要 fps > 0、cols > 0，且 to 晚于 from".into());
    }
    let count = ((stop - start) * fps).ceil().max(1.0) as u32;
    if count > 120 {
        return Err(format!("这样会拼 {count} 格，太多看不清：缩小 --from/--to 区间或降低 --fps（最多 120 格）"));
    }
    let rows = count.div_ceil(cols);
    let columns = cols.min(count);
    if let Some(dir) = out.parent() {
        let _ = std::fs::create_dir_all(dir);
    }
    let args: Vec<String> = [
        "-hide_banner", "-loglevel", "error", "-y", "-ss", &fmt(start), "-to", &fmt(stop), "-i", &video.to_string_lossy(),
        "-vf", &format!("fps={fps},scale=320:-2,tile={columns}x{rows}:padding=4:color=white"), "-frames:v", "1", "-update", "1",
        &out.to_string_lossy(),
    ]
    .iter()
    .map(|s| s.to_string())
    .collect();
    run_checked(&ffmpeg, &args, "拼总览图")?;
    let cells: Vec<Value> = (0..count).map(|i| json!(round2(start + i as f64 / fps))).collect();
    Ok(obj(json!({
        "image": out.to_string_lossy(), "cols": columns, "rows": rows,
        "cells": cells, "note": "cells 按从左到右、从上到下的顺序，是每一格对应的视频秒数",
    })))
}

/// 秒数转给 ffmpeg 的字符串：整数不带小数点。
pub fn fmt(v: f64) -> String {
    let s = format!("{}", round2(v));
    s
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_probe_output() {
        let text = "  Duration: 00:01:02.50, start: 0.000000, bitrate: 600 kb/s\n  Stream #0:0[0x1](und): Video: h264 (High) (avc1 / 0x31637661), yuv420p(progressive), 800x600, 500 kb/s, 30 fps, 30 tbr, 15360 tbn (default)\n";
        let p = parse_probe(text).unwrap();
        assert_eq!(p.seconds, 62.5);
        assert_eq!((p.width, p.height), (800, 600));
        assert_eq!(p.fps, 30.0);
    }

    #[test]
    fn formats_seconds() {
        assert_eq!(fmt(1.0), "1");
        assert_eq!(fmt(6.9), "6.9");
    }
}
