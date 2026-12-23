//! 表现报告工具 showcase.exe：录游戏窗口、剪辑录像、生成带视频的单页 HTML。
//!
//! 每个命令的 stdout 都是一个 JSON 对象：成功 `{"ok": true, ...}`，失败 `{"ok": false, "error": "原因"}`。
//! 退出码 0 成功、1 失败。设计见 specs/2026-12-07-showcase-tool.md。
mod ffmpeg;
mod record;
mod report;
mod win;

use clap::{Parser, Subcommand};
use serde_json::{json, Map, Value};
use std::path::PathBuf;

/// 命令出错：给用户看的中文原因。
pub type Res<T> = Result<T, String>;

#[derive(Parser)]
#[command(name = "showcase", version, about = "表现报告工具：录游戏窗口、剪辑录像、生成带视频的单页 HTML")]
struct Cli {
    #[command(subcommand)]
    command: Cmd,
}

#[derive(Subcommand)]
enum Cmd {
    /// 定位 ffmpeg（默认用 POPO 自带的）并写配置
    Init {
        /// 手动指定 ffmpeg.exe
        #[arg(long)]
        ffmpeg: Option<PathBuf>,
    },
    /// 列出可见窗口，找游戏窗口用
    Windows {
        /// 只列标题包含该关键字的窗口（不区分大小写）
        #[arg(long)]
        filter: Option<String>,
    },
    /// 录制窗口
    Record {
        #[command(subcommand)]
        action: RecordCmd,
    },
    /// 视频的时长、尺寸、帧率
    Probe { video: PathBuf },
    /// 拼总览图，供看图定剪辑区间
    Sheet {
        video: PathBuf,
        #[arg(long)]
        out: PathBuf,
        /// 每秒取几帧
        #[arg(long, default_value_t = 1.0)]
        fps: f64,
        #[arg(long)]
        from: Option<f64>,
        #[arg(long)]
        to: Option<f64>,
        /// 每行几格
        #[arg(long, default_value_t = 6)]
        cols: u32,
    },
    /// 只校验 showcase.json，不剪辑
    Check {
        source: PathBuf,
        /// 相对路径找不到时再按这个目录找
        #[arg(long)]
        root: Option<PathBuf>,
    },
    /// 按 showcase.json 剪辑并生成 HTML（写在 showcase.json 同目录）
    Build {
        source: PathBuf,
        #[arg(long)]
        root: Option<PathBuf>,
    },
}

#[derive(Subcommand)]
enum RecordCmd {
    /// 后台开始录制，立即返回
    Start {
        /// 窗口句柄（十进制或 0x 开头），或标题关键字
        #[arg(long)]
        window: String,
        /// 输出 mp4 路径
        #[arg(long)]
        out: PathBuf,
        #[arg(long, default_value_t = 30)]
        fps: u32,
        /// 最长录制秒数，到时自动停止
        #[arg(long, default_value_t = 600)]
        max: u64,
    },
    /// 停止录制并等文件写完
    Stop,
    /// 是否在录
    Status,
    /// 内部使用：后台监护进程
    #[command(name = "__supervise", hide = true)]
    Supervise,
}

fn run(cli: Cli) -> Res<Map<String, Value>> {
    match cli.command {
        Cmd::Init { ffmpeg } => ffmpeg::init(ffmpeg),
        Cmd::Windows { filter } => {
            let list = win::list_windows(filter.as_deref());
            Ok(obj(json!({"windows": list.iter().map(win::Window::to_json).collect::<Vec<_>>()})))
        }
        Cmd::Record { action } => match action {
            RecordCmd::Start { window, out, fps, max } => record::start(&window, &out, fps, max),
            RecordCmd::Stop => record::stop(),
            RecordCmd::Status => record::status(),
            RecordCmd::Supervise => record::supervise(),
        },
        Cmd::Probe { video } => ffmpeg::probe_json(&video),
        Cmd::Sheet { video, out, fps, from, to, cols } => ffmpeg::sheet(&video, &out, fps, from, to, cols),
        Cmd::Check { source, root } => report::check(&source, root.as_deref()),
        Cmd::Build { source, root } => report::build(&source, root.as_deref()),
    }
}

/// 把 json! 生成的对象取成 Map。
pub fn obj(value: Value) -> Map<String, Value> {
    match value {
        Value::Object(map) => map,
        _ => Map::new(),
    }
}

fn main() {
    let cli = Cli::parse();
    let (code, mut out) = match run(cli) {
        Ok(map) => (0, map),
        Err(error) => (1, obj(json!({"error": error}))),
    };
    out.insert("ok".into(), Value::Bool(code == 0));
    let mut ordered = Map::new();
    ordered.insert("ok".into(), Value::Bool(code == 0));
    for (k, v) in out {
        if k != "ok" {
            ordered.insert(k, v);
        }
    }
    println!("{}", serde_json::to_string_pretty(&Value::Object(ordered)).unwrap_or_default());
    std::process::exit(code);
}
