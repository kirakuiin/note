//! 窗口录制：start 启动后台监护进程后立即返回，stop 通知它结束并等文件写完。
//!
//! 监护进程持有 ffmpeg 的标准输入（写 q 让 ffmpeg 正常收尾），先录成 .mkv（被强制结束也能用），
//! 结束后无损转成 .mp4。状态都在 %APPDATA%\showcase 下：recording.json（进行中）、stop.flag（停止标记）、
//! last_result.json（最近一次的结果）、record.log（ffmpeg 的报错）。
use crate::ffmpeg::{self, data_dir, CREATE_NO_WINDOW};
use crate::{obj, win, Res};
use serde_json::{json, Map, Value};
use std::io::Write;
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

const DETACHED_PROCESS: u32 = 0x0000_0008;
const CREATE_NEW_PROCESS_GROUP: u32 = 0x0000_0200;
const CREATE_BREAKAWAY_FROM_JOB: u32 = 0x0100_0000;
const START_WAIT: Duration = Duration::from_secs(8);
const STOP_WAIT: Duration = Duration::from_secs(120);

fn state_path() -> PathBuf {
    data_dir().join("recording.json")
}
fn stop_path() -> PathBuf {
    data_dir().join("stop.flag")
}
fn result_path() -> PathBuf {
    data_dir().join("last_result.json")
}
fn log_path() -> PathBuf {
    data_dir().join("record.log")
}

fn now() -> f64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs_f64()).unwrap_or(0.0)
}

fn read_json(path: &Path) -> Option<Map<String, Value>> {
    let text = std::fs::read_to_string(path).ok()?;
    match serde_json::from_str(&text).ok()? {
        Value::Object(map) => Some(map),
        _ => None,
    }
}

fn write_json(path: &Path, map: &Map<String, Value>) {
    // 先写临时文件再改名，避免另一个进程读到半个文件
    let tmp = path.with_extension("tmp");
    if std::fs::write(&tmp, serde_json::to_string_pretty(map).unwrap_or_default()).is_ok() {
        let _ = std::fs::rename(&tmp, path);
    }
}

fn get_str(map: &Map<String, Value>, key: &str) -> String {
    map.get(key).and_then(Value::as_str).unwrap_or("").to_string()
}

fn get_u64(map: &Map<String, Value>, key: &str) -> u64 {
    map.get(key).and_then(Value::as_u64).unwrap_or(0)
}

/// 进行中的录制（监护进程还活着）。
fn active() -> Option<Map<String, Value>> {
    let state = read_json(&state_path())?;
    let pid = get_u64(&state, "supervisor_pid") as u32;
    if pid != 0 && win::process_alive(pid) {
        Some(state)
    } else {
        None
    }
}

fn log_tail() -> String {
    let text = std::fs::read_to_string(log_path()).unwrap_or_default();
    let text = text.trim();
    let tail: String = text.chars().rev().take(400).collect::<Vec<_>>().into_iter().rev().collect();
    if tail.is_empty() { "（ffmpeg 没有输出）".into() } else { tail }
}

pub fn start(window: &str, out: &Path, fps: u32, max: u64) -> Res<Map<String, Value>> {
    if let Some(state) = active() {
        return Err(format!("已经在录制 {}，先运行 showcase record stop", get_str(&state, "out")));
    }
    if fps == 0 || fps > 60 || max == 0 {
        return Err("--fps 应在 1～60 之间，--max 应大于 0".into());
    }
    if out.extension().map(|e| e.to_string_lossy().to_lowercase()) != Some("mp4".into()) {
        return Err("--out 应是 .mp4 文件".into());
    }
    let out = std::path::absolute(out).map_err(|e| format!("输出路径不对：{e}"))?;
    if let Some(dir) = out.parent() {
        std::fs::create_dir_all(dir).map_err(|e| format!("建不了输出目录 {}：{e}", dir.display()))?;
    }
    let ffmpeg = ffmpeg::locate()?;
    let target = win::pick(window, &win::list_windows(None))?;
    if win::restore(target.hwnd) {
        return Err(format!("窗口“{}”是最小化的，没能自动恢复：请手动把它还原（不用放到最前面），再开始录制", target.title));
    }
    let target = win::window_by_handle(target.hwnd).unwrap_or(target);
    for path in [stop_path(), result_path(), log_path()] {
        let _ = std::fs::remove_file(path);
    }
    let mkv = out.with_extension("recording.mkv");
    let state = obj(json!({
        "status": "starting", "supervisor_pid": 0, "ffmpeg": ffmpeg.to_string_lossy(), "hwnd": target.hwnd, "title": target.title,
        "width": target.width, "height": target.height, "out": out.to_string_lossy(), "mkv": mkv.to_string_lossy(),
        "fps": fps, "max": max, "started": now(),
    }));
    write_json(&state_path(), &state);
    let exe = std::env::current_exe().map_err(|e| format!("找不到自身路径：{e}"))?;
    let spawn = |flags: u32| {
        Command::new(&exe)
            .args(["record", "__supervise"])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .creation_flags(flags)
            .spawn()
    };
    let base = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP;
    // 跳出调用方（AI 工具）的作业对象，避免命令结束时录制被一起结束；不允许跳出时退回普通方式
    let child = spawn(base | CREATE_BREAKAWAY_FROM_JOB).or_else(|_| spawn(base)).map_err(|e| format!("启动录制进程失败：{e}"))?;
    // 状态文件此后只由监护进程写（它启动时先写入自己的进程号），避免两边互相覆盖
    let begin = Instant::now();
    while begin.elapsed() < START_WAIT {
        std::thread::sleep(Duration::from_millis(200));
        let current = read_json(&state_path());
        match current.as_ref().map(|s| get_str(s, "status")).as_deref() {
            Some("recording") => {
                return Ok(obj(json!({
                    "recording": true, "out": out.to_string_lossy(), "hwnd": target.hwnd, "title": target.title,
                    "width": target.width, "height": target.height, "fps": fps, "max": max,
                    "note": "录制已在后台进行，结束时运行 showcase record stop",
                })));
            }
            Some("failed") => {
                let error = current.as_ref().map(|s| get_str(s, "error")).unwrap_or_default();
                let _ = std::fs::remove_file(state_path());
                return Err(format!("录制没能开始：{error}"));
            }
            None if result_path().is_file() => break,
            _ => {}
        }
        if !win::process_alive(child.id()) && read_json(&state_path()).map(|s| get_str(&s, "status")) != Some("recording".into()) {
            break;
        }
    }
    let _ = std::fs::remove_file(state_path());
    Err(format!("录制没能开始：{}", log_tail()))
}

/// 后台监护进程：启动 ffmpeg，等停止标记、超时或 ffmpeg 自己退出，然后收尾。
pub fn supervise() -> Res<Map<String, Value>> {
    let Some(mut state) = read_json(&state_path()) else {
        return Err("没有录制状态".into());
    };
    state.insert("supervisor_pid".into(), json!(std::process::id()));
    write_json(&state_path(), &state);
    let ffmpeg =PathBuf::from(get_str(&state, "ffmpeg"));
    let mkv = PathBuf::from(get_str(&state, "mkv"));
    let out = PathBuf::from(get_str(&state, "out"));
    let max = get_u64(&state, "max");
    let fail = |mut state: Map<String, Value>, error: String| {
        state.insert("status".into(), json!("failed"));
        state.insert("error".into(), json!(error));
        write_json(&state_path(), &state);
        Err(error)
    };
    let log = match std::fs::File::create(log_path()) {
        Ok(f) => f,
        Err(e) => return fail(state, format!("写不了日志：{e}")),
    };
    let args: Vec<String> = vec![
        "-hide_banner".into(), "-loglevel".into(), "error".into(), "-y".into(), "-f".into(), "gdigrab".into(), "-draw_mouse".into(),
        "0".into(), "-framerate".into(), get_u64(&state, "fps").to_string(), "-i".into(),
        // 句柄后的空格不能省：这版 gdigrab 把整串数字误判为非法句柄
        format!("hwnd={} ", state.get("hwnd").and_then(Value::as_i64).unwrap_or(0)),
        "-vf".into(), "crop=trunc(iw/2)*2:trunc(ih/2)*2".into(), "-c:v".into(), "libx264".into(), "-preset".into(), "veryfast".into(),
        "-crf".into(), "18".into(), "-pix_fmt".into(), "yuv420p".into(), mkv.to_string_lossy().into(),
    ];
    let mut child = match Command::new(&ffmpeg).args(&args).stdin(Stdio::piped()).stdout(Stdio::null()).stderr(log).creation_flags(CREATE_NO_WINDOW).spawn() {
        Ok(c) => c,
        Err(e) => return fail(state, format!("启动 ffmpeg 失败：{e}")),
    };
    std::thread::sleep(Duration::from_secs(1));
    if let Ok(Some(_)) = child.try_wait() {
        return fail(state, log_tail());
    }
    state.insert("status".into(), json!("recording"));
    state.insert("ffmpeg_pid".into(), json!(child.id()));
    write_json(&state_path(), &state);
    let begin = Instant::now();
    let mut auto_stopped = false;
    let mut ffmpeg_exited = false;
    loop {
        std::thread::sleep(Duration::from_millis(200));
        if stop_path().is_file() {
            break;
        }
        if begin.elapsed().as_secs() >= max {
            auto_stopped = true;
            break;
        }
        if let Ok(Some(_)) = child.try_wait() {
            ffmpeg_exited = true;
            break;
        }
    }
    if !ffmpeg_exited {
        if let Some(stdin) = child.stdin.as_mut() {
            let _ = stdin.write_all(b"q");
            let _ = stdin.flush();
        }
        drop(child.stdin.take());
        let wait = Instant::now();
        loop {
            if let Ok(Some(_)) = child.try_wait() {
                break;
            }
            if wait.elapsed() > Duration::from_secs(30) {
                let _ = child.kill();
                let _ = child.wait();
                break;
            }
            std::thread::sleep(Duration::from_millis(100));
        }
    }
    let mut result = obj(json!({"out": out.to_string_lossy(), "title": get_str(&state, "title"), "auto_stopped": auto_stopped, "consumed": false}));
    if ffmpeg_exited {
        result.insert("warning".into(), json!(format!("ffmpeg 提前退出（窗口可能被关闭）：{}", log_tail())));
    }
    let remux: Vec<String> = vec![
        "-hide_banner".into(), "-loglevel".into(), "error".into(), "-y".into(), "-i".into(), mkv.to_string_lossy().into(), "-c".into(),
        "copy".into(), "-movflags".into(), "+faststart".into(), out.to_string_lossy().into(),
    ];
    match ffmpeg::run_checked(&ffmpeg, &remux, "转成 mp4") {
        Ok(()) => {
            let _ = std::fs::remove_file(&mkv);
            if let Ok(info) = ffmpeg::probe(&ffmpeg, &out) {
                result.insert("seconds".into(), json!(ffmpeg::round2(info.seconds)));
                result.insert("width".into(), json!(info.width));
                result.insert("height".into(), json!(info.height));
                result.insert("fps".into(), json!(info.fps));
            }
        }
        Err(e) => {
            result.insert("error".into(), json!(format!("{e}；原始录像保留在 {}", mkv.display())));
        }
    }
    write_json(&result_path(), &result);
    let _ = std::fs::remove_file(state_path());
    let _ = std::fs::remove_file(stop_path());
    Ok(Map::new())
}

/// 取出最近一次的结果并标记为已读。
fn take_result() -> Option<Map<String, Value>> {
    let mut result = read_json(&result_path())?;
    if result.get("consumed").and_then(Value::as_bool) == Some(true) {
        return None;
    }
    result.insert("consumed".into(), json!(true));
    write_json(&result_path(), &result);
    result.remove("consumed");
    Some(result)
}

fn finish(mut result: Map<String, Value>) -> Res<Map<String, Value>> {
    if let Some(error) = result.remove("error") {
        return Err(error.as_str().unwrap_or("录制收尾失败").to_string());
    }
    if result.get("auto_stopped").and_then(Value::as_bool) == Some(true) {
        result.insert("note".into(), json!("到达最长录制时间，已自动停止"));
    }
    Ok(result)
}

pub fn stop() -> Res<Map<String, Value>> {
    let Some(state) = active() else {
        if let Some(result) = take_result() {
            return finish(result);
        }
        if let Some(stale) = read_json(&state_path()) {
            let _ = std::fs::remove_file(state_path());
            return Err(format!("录制进程已意外退出，原始录像（如有）在 {}", get_str(&stale, "mkv")));
        }
        return Err("没有正在进行的录制".into());
    };
    let pid = get_u64(&state, "supervisor_pid") as u32;
    std::fs::write(stop_path(), b"stop").map_err(|e| format!("写不了停止标记：{e}"))?;
    let begin = Instant::now();
    while win::process_alive(pid) {
        if begin.elapsed() > STOP_WAIT {
            return Err("等待录制收尾超时：稍后再运行一次 showcase record stop".into());
        }
        std::thread::sleep(Duration::from_millis(200));
    }
    match take_result() {
        Some(result) => finish(result),
        None => Err(format!("录制收尾失败：{}", log_tail())),
    }
}

pub fn status() -> Res<Map<String, Value>> {
    if let Some(state) = active() {
        let started = state.get("started").and_then(Value::as_f64).unwrap_or(0.0);
        return Ok(obj(json!({
            "recording": get_str(&state, "status") == "recording", "status": get_str(&state, "status"), "out": get_str(&state, "out"),
            "title": get_str(&state, "title"), "elapsed": ffmpeg::round2(now() - started), "max": get_u64(&state, "max"),
        })));
    }
    let mut out = obj(json!({"recording": false}));
    if let Some(result) = read_json(&result_path()) {
        out.insert("last".into(), Value::Object(result));
    }
    Ok(out)
}
