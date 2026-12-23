# 表现报告

给策划、美术看玩法表现（界面、动效、战斗演出）时，统一用 `showcase-report` 技能的工具生成带录像的单页 HTML，不要自己写剪辑和拼页面的脚本。工具是技能库里 `showcase-report/bin/showcase.exe`（与本技能同在 `9-Meta/Skills` 下，即 `<skill>/../showcase-report/bin/showcase.exe`）；用法、`showcase.json` 字段和写作要求以该技能的 `SKILL.md`、`references/format.md` 为准，本文只写本工作区的不同之处。设计见 `showcase-report/specs/2026-12-07-showcase-tool.md`。

## 与通用流程的不同

1. **录像**：用用例执行器跑用例并开 `record: true`（见 `game-debugging.md`「用例执行器」），不用 `showcase record`：执行器能在录像期间用 Mock 隐藏挡画面的面板（如性能数据）、按步骤精确控制演示。一段表现一个用例，录像在 `.mhxy-workspace/cases/reports/<运行编号>/case<序号>.mp4`。
2. **报告目录**：`<项目>/.mhxy-workspace/reports/<名字>/`。录像不来自用例执行器时拷进其中的 `raw/`，方便以后重新生成。
3. **视频路径**：用例执行器的录像写相对项目根的路径（如 `.mhxy-workspace/cases/reports/20261207-102642/case1.mp4`），生成时带 `--root`：

   ```
   "<skill>/../showcase-report/bin/showcase.exe" build --root "<项目>" "<报告目录>/showcase.json"
   ```

4. **定剪辑区间**：用 `showcase.exe sheet` 拼总览图。ffmpeg 由工具自己定位（配置 → `SHOWCASE_FFMPEG` → `PATH` → POPO 默认安装路径 → 注册表里 POPO 的安装目录）；`ok` 为 false 时把 `error` 告诉用户，不要递归搜索磁盘找 ffmpeg，全盘搜索会让机器明显卡顿。
5. **交付**：告诉用户报告路径和待确认项数；用户要求时用资源管理器打开目录。
