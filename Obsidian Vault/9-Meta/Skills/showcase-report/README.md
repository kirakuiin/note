# 表现报告技能 showcase-report

让你的 AI 录游戏窗口、剪辑录像，生成带视频的单页 HTML 报告，用来同步制作进度、审阅效果。

## 安装

1. 需要已安装 POPO（工具用 POPO 自带的 ffmpeg 处理视频），不需要装别的软件。
2. 把整个 `showcase-report` 文件夹解压到你的 AI 的技能目录：
   - CodeMaker：`%USERPROFILE%\.codemaker\skills\`
   - Claude Code：`%USERPROFILE%\.claude\skills\`
   - Codex：`%USERPROFILE%\.codex\skills\`
3. 重新打开 AI 会话，说“帮我出一份 XX 的表现报告”即可。第一次使用时 AI 会先运行初始化，找到 POPO 的 ffmpeg。

## 用法示例

- “帮我录一下现在游戏里的抽签界面，录完做成表现报告”
- “把 raw 里的三段录像整理成报告，待确认项有：……”
- “报告里第 2 段的说明改成……，重新生成”

报告目录里的 `showcase.json` 是报告内容，改文字只需要改它再让 AI 重新生成，不用重录。
