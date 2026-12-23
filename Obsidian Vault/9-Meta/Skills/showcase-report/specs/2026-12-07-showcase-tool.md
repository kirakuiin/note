# 表现报告工具 showcase.exe

日期：2026-12-07　版本：0.1.0

## 目标

让没有开发环境的策划、美术，在自己的本地 AI（CodeMaker、Claude Code、Codex 等能执行命令的 Agent）里生成和程序同一版式的表现报告：录游戏窗口 → AI 写内容描述 → 工具剪辑、截封面、把视频嵌进单个 HTML。

- 不依赖 Python、Node 等运行时：用 Rust 编译成单个 `showcase.exe`，随技能一起分发（zip 发 POPO）。
- 视频处理用每个人都有的 POPO 自带 ffmpeg（`POPORecorder\ffmpeg.exe`，n7.0.2，带 gdigrab 和 libx264）。
- mhxy-workspace 的表现报告也改用这个工具，只维护一套实现，两边版式一致。

## 命令

所有命令的 stdout 都是一个 JSON 对象，`ok` 表示成败，失败时 `error` 写原因（中文）；退出码 0 成功、1 失败。AI 只读 JSON，不解析其他输出。

| 命令 | 作用 |
| --- | --- |
| `init [--ffmpeg <路径>]` | 定位 ffmpeg 并检查支持 gdigrab 和 libx264，写配置 `%APPDATA%\showcase\config.json`。查找顺序：参数 → 环境变量 `SHOWCASE_FFMPEG` → `PATH` → POPO 默认安装路径（Program Files、Program Files (x86)、`%LOCALAPPDATA%`）→ 注册表卸载信息里 POPO 的安装目录 |
| `windows [--filter <关键字>]` | 列出可见的顶层窗口：句柄、进程号、标题、客户区尺寸、是否最小化，供 AI 选游戏窗口 |
| `record start --window <句柄或标题关键字> --out <mp4> [--fps 30] [--max 600]` | 后台开始录制窗口，立即返回。关键字匹配到多个窗口时报错并列出候选 |
| `record stop` | 停止录制，等文件写完，返回 mp4 路径、时长 |
| `record status` | 是否在录、录了多久、输出路径 |
| `probe <视频>` | 时长、尺寸、帧率 |
| `sheet <视频> --out <png> [--fps 1] [--from 秒] [--to 秒] [--cols 6]` | 拼总览图，每格标注秒数，供 AI 看图定剪辑区间 |
| `check <showcase.json>` | 只校验内容描述，不剪辑 |
| `build <showcase.json> [--root <目录>]` | 剪辑、截封面、生成 HTML |

不需要 `init` 的命令遇到没有配置时自动按同样的顺序查找一次，不写配置。

## 录制

- `ffmpeg -f gdigrab -draw_mouse 0 -framerate 30 -i "hwnd=<句柄> "`（句柄后的空格不能省，见 mhxy-workspace `specs/2026-12-07-window-recording.md`），H.264 `crf 18`、`yuv420p`，尺寸裁成偶数。抓窗口自己的画面，被遮挡、锁屏时也能录。
- 录制先写 `.mkv`（进程被强制结束时文件也能用），停止后无损转成 `.mp4`（`-c copy -movflags +faststart`）并删掉 `.mkv`。
- `record start` 启动一个后台监护进程（同一个 exe 的隐藏子命令）：它持有 ffmpeg 的标准输入，轮询停止标记文件；`record stop` 写停止标记并等待监护进程结束。监护进程到 `--max` 秒（默认 600）自动停止，防止忘记停止。状态文件在 `%APPDATA%\showcase\recording.json`，同一时间只允许一个录制。
- 窗口最小化时录不到画面：先尝试不抢焦点地恢复（`SW_SHOWNOACTIVATE`），仍是最小化就报错请用户手动还原（游戏以管理员身份运行时普通进程改不了它的窗口）。

## 内容描述 showcase.json

与 mhxy-workspace 0.3.61 的格式一致，去掉只适用于用例执行器的 `{"run", "case"}` 写法：`video` 只写路径，相对路径先按 `showcase.json` 所在目录、再按 `--root` 找。字段、校验规则、版式（场景 → 带编号的待确认表 → 文字小节 → 附件）、行内标记（`**加粗**`、`` `代码` ``）、`embed` 两种输出都不变。

## 分发

技能目录 `showcase-report/`：`SKILL.md`、`references/`、`bin/showcase.exe`（发布版）、`tool/`（Rust 源码，不进 zip）、`specs/`（不进 zip）。`pack.ps1` 重新编译并打 zip，策划解压到 AI 的技能目录（CodeMaker 是 `%USERPROFILE%\.codemaker\skills\`）。

## 验证

- Rust 单元测试：字段校验、HTML 转义和行内标记、待确认表编号、窗口关键字匹配。
- 实测：`init` 找到 POPO 的 ffmpeg；录当前打开的客户端窗口 10 秒左右，`record stop` 得到可播放的 30 帧 mp4；用 869788 的 `showcase.json` 生成报告，与 Python 版输出一致；`--max` 自动停止。
