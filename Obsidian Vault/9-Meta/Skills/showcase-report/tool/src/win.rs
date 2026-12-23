//! 窗口枚举与进程状态（Win32）。
use serde_json::{json, Value};
use windows_sys::Win32::Foundation::{CloseHandle, BOOL, HWND, LPARAM, RECT, STILL_ACTIVE};
use windows_sys::Win32::System::Threading::{GetExitCodeProcess, OpenProcess, PROCESS_QUERY_LIMITED_INFORMATION};
use windows_sys::Win32::UI::WindowsAndMessaging::{
    EnumWindows, GetClientRect, GetWindowTextLengthW, GetWindowTextW, GetWindowThreadProcessId, IsIconic, IsWindow, IsWindowVisible,
    ShowWindow, SW_SHOWNOACTIVATE,
};

#[derive(Clone, Debug)]
pub struct Window {
    pub hwnd: isize,
    pub pid: u32,
    pub title: String,
    pub width: i32,
    pub height: i32,
    pub minimized: bool,
}

impl Window {
    pub fn to_json(&self) -> Value {
        json!({"hwnd": self.hwnd, "pid": self.pid, "title": self.title, "width": self.width, "height": self.height, "minimized": self.minimized})
    }
}

fn describe(hwnd: HWND) -> Option<Window> {
    unsafe {
        if IsWindowVisible(hwnd) == 0 {
            return None;
        }
        let len = GetWindowTextLengthW(hwnd);
        if len <= 0 {
            return None;
        }
        let mut buf = vec![0u16; len as usize + 1];
        let n = GetWindowTextW(hwnd, buf.as_mut_ptr(), buf.len() as i32);
        let title = String::from_utf16_lossy(&buf[..n.max(0) as usize]);
        let mut pid = 0u32;
        GetWindowThreadProcessId(hwnd, &mut pid);
        let mut rect: RECT = std::mem::zeroed();
        GetClientRect(hwnd, &mut rect);
        Some(Window {
            hwnd: hwnd as isize,
            pid,
            title,
            width: rect.right - rect.left,
            height: rect.bottom - rect.top,
            minimized: IsIconic(hwnd) != 0,
        })
    }
}

unsafe extern "system" fn collect(hwnd: HWND, data: LPARAM) -> BOOL {
    let list = &mut *(data as *mut Vec<Window>);
    if let Some(w) = describe(hwnd) {
        list.push(w);
    }
    1
}

/// 可见、有标题的顶层窗口；filter 不区分大小写地匹配标题。
pub fn list_windows(filter: Option<&str>) -> Vec<Window> {
    let mut list: Vec<Window> = Vec::new();
    unsafe {
        EnumWindows(Some(collect), &mut list as *mut Vec<Window> as LPARAM);
    }
    // 最小化窗口的客户区是 0，仍然列出，方便提示用户还原
    list.retain(|w| w.minimized || (w.width > 0 && w.height > 0));
    if let Some(key) = filter {
        let key = key.to_lowercase();
        list.retain(|w| w.title.to_lowercase().contains(&key));
    }
    list
}

pub fn window_by_handle(hwnd: isize) -> Option<Window> {
    unsafe {
        if IsWindow(hwnd as HWND) == 0 {
            return None;
        }
    }
    describe(hwnd as HWND)
}

/// 句柄（十进制或 0x 十六进制）或标题关键字 → 唯一的窗口。
pub fn pick(spec: &str, windows: &[Window]) -> Result<Window, String> {
    let spec = spec.trim();
    let handle = spec
        .strip_prefix("0x")
        .or_else(|| spec.strip_prefix("0X"))
        .map(|h| isize::from_str_radix(h, 16).ok())
        .unwrap_or_else(|| spec.parse::<isize>().ok());
    if let Some(h) = handle {
        return windows
            .iter()
            .find(|w| w.hwnd == h)
            .cloned()
            .or_else(|| window_by_handle(h))
            .ok_or_else(|| format!("没有句柄为 {spec} 的可见窗口"));
    }
    let key = spec.to_lowercase();
    let found: Vec<&Window> = windows.iter().filter(|w| w.title.to_lowercase().contains(&key)).collect();
    match found.len() {
        0 => Err(format!("没有标题包含“{spec}”的窗口：先运行 showcase windows 看窗口列表")),
        1 => Ok(found[0].clone()),
        _ => Err(format!(
            "标题包含“{spec}”的窗口有 {} 个，请改用句柄：{}",
            found.len(),
            found.iter().map(|w| format!("{}（{}）", w.hwnd, w.title)).collect::<Vec<_>>().join("；")
        )),
    }
}

/// 最小化的窗口不抢焦点地恢复；返回恢复后是否仍是最小化。
pub fn restore(hwnd: isize) -> bool {
    unsafe {
        if IsIconic(hwnd as HWND) == 0 {
            return false;
        }
        ShowWindow(hwnd as HWND, SW_SHOWNOACTIVATE);
        for _ in 0..10 {
            std::thread::sleep(std::time::Duration::from_millis(100));
            if IsIconic(hwnd as HWND) == 0 {
                return false;
            }
        }
        true
    }
}

pub fn process_alive(pid: u32) -> bool {
    unsafe {
        let handle = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid);
        if handle.is_null() {
            return false;
        }
        let mut code = 0u32;
        let ok = GetExitCodeProcess(handle, &mut code);
        CloseHandle(handle);
        ok != 0 && code == STILL_ACTIVE as u32
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn w(hwnd: isize, title: &str) -> Window {
        Window { hwnd, pid: 1, title: title.into(), width: 800, height: 600, minimized: false }
    }

    #[test]
    fn picks_by_keyword_or_handle() {
        let list = vec![w(10, "梦幻西游 ONLINE"), w(20, "POPO"), w(30, "梦幻西游 助手")];
        assert_eq!(pick("popo", &list).unwrap().hwnd, 20);
        assert_eq!(pick("0x14", &list).unwrap().hwnd, 20);
        assert_eq!(pick("ONLINE", &list).unwrap().hwnd, 10);
        assert!(pick("梦幻西游", &list).unwrap_err().contains("有 2 个"));
        assert!(pick("不存在", &list).unwrap_err().contains("showcase windows"));
    }
}
