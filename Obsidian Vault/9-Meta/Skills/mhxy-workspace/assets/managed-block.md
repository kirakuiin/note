<!-- mhxy-workspace:begin -->
## 梦幻西游工作区

### 管理元数据
```json
{{metadata}}
```

### 会话开始
- 上下文里已有「mhxy-workspace context」输出（Claude Code 由 hook 自动注入）时直接使用；没有就先运行：
  `python "{{workspace_script}}" context --root "."`
- 输出包含当前分支及类型（`branch`，null 表示 svn 不可用）、脱敏配置、追踪工单、覆盖率登记、追踪工单已有的真机用例（`cases`，重新测试时先复用，见 `game-debugging.md`「用例执行器」），以及最近修改的 spec 标题（`index.recent`）。先据此了解当前工作，再按需读取工单正文或 spec。`problems` 不为空时先告诉用户；有 `entry_rules_updated` 且其 `notice` 不为空时照 `notice` 做；`skill_links_repaired` 不为空时告诉用户这些 skill 的链接已补建；`handoffs`（遗留的会话交接文件）的处理见 `session.md`。
- 配置或追踪变化后、或上下文压缩后看不到这份输出时，重新运行。

### 项目约定
- 版本控制是 SVN：用 `svn status`／`svn diff` 等只读命令确认状态，不用 Git 判断。源码使用 UTF-8。
- 项目根目录（通常是 `mhimage`）是业务源码。客户端运行目录、引擎源码、资源和策划配置各用配置里对应的目录，不要混用。
- 要修改的业务源码不在当前工作区根目录下时，修改前先读该仓库根目录的 `AGENTS.md`，遵守其中的规定（例如先写 spec）。
- 导表数据在 `data/`，导表生成逻辑在 `builder/`。当前分支的资源一般在 `../_test`（prefab 先查 `../_test/ui/`，互通版同时查 `../_test/ui_ht/`），全局资源目录只作补充。
- 查客户端 API 先看项目 `docs/`、`stub/`、`tutorial/`；注意区分 PC、互通和高清资源。
- `C_xx.xxx` 不一定进入引擎：先查 `worldadapt` 及 `com_xxx.py` 等 Entity-Component 脚本代理，再决定是否追到引擎。
- 本服 TXOS 协议先查 `prot/*_pto.py`；跨服 MOS 数据结构查 `package/mos_universal/`，两者不要混用。
- 问题涉及服务端（协议字段含义、数据由谁下发、服务端为什么这样处理）时，先用 codeviewer 的 `search_code`（`code_dir="server"`）查服务端代码，再下结论；不猜测，也不直接说“客户端这边看不到”。默认查 trunk，问题出在其他分支时指定 `branch`。工具没加载时先用 ToolSearch 加载；连接失败就说明没查到。委派 Codex 调查时，在 `mcp_tools` 里列出要用的 codeviewer 工具。
- 用户要求生成可复制到指令平台的函数调用时，用 `$$call 模块名.函数名(参数名={p_1}, 参数名={p_2})`：整条指令在一个物理行内，单独放在代码块中，不拆行、不夹说明；外接参数按顺序写字面量占位符 `{p_1}`、`{p_2}`…（保留花括号），含义、顺序和建议默认值写在代码块外；参数依据函数当前的实际签名。生成指令不等于执行，需要执行客户端 Python 时按 `game-debugging.md`。
- 确认客户端操作是否报错时，按 `game-debugging.md`「收集客户端报错」收集；客户端目录 `Log/` 下的运行日志只作补充。
- “制作单”“pm 单”“维护单”“工单”默认指易协作上的工单：按 `task-tracking.md` 用 `pm_issues.py` 查询，不用 `popo-issue-fetch` 或 `pm-mcp` 技能。只有用户明确说 popo 提单平台、bug 单，或给出 popo 的 6 位单号时，才用 `popo-issue-fetch`。
- 用户点名的技能不在当前会话的技能列表里时，先到技能库里找：`python "{{workspace_script}}" skill-find --root "." --skill 名字或关键词`（`--skill` 可重复）。找到就读它的 `SKILL.md` 照着做，其中的相对路径以它所在目录为准；有多个候选时列出来请用户选；找不到就直说，不猜，也不安装到全局技能目录。技能库里的技能只提供做法，本区段的规则（如提交前确认）照样适用。
- 工作区文档只用于定位；行为以实际代码、spec 和验证结果为准。

### 开发流程
设计或修改代码按以下步骤进行；小改动（标准见 `engineering-principles.md`「编码前先设计」）不写 spec；Codex review 除纯视觉、不涉及逻辑的改动外都要做（见 `code-review.md`）。
1. 讨论需求：读代码委派 Codex 调查，结束时给出方案流程图请用户确认。
2. 写 spec：只留档，不需确认。
3. 编码：主线程负责，可拆开的大改动可委派子代理并行，见 `engineering-principles.md`「编码」。
4. Codex review：主线程逐条判断，最多 3 轮。
5. 真机自检：委派执行，默认包含改动执行检查；发现缺陷回到第 3 步。
6. 交付：提交前自检，附提交说明，由用户确认提交。提交成功或用户放弃本次改动后，关闭本流程自动启动的客户端（`game-debugging.md`「自动启动客户端」）。

Claude 主会话在第 2、4、6 步完成后和开始另一项功能前检查是否交接会话，用户确认提交后整理记忆，见 `session.md`。

需要用户决策的只有：真正需要决策的问题（用 `grilling`）、确认方案流程图、重要的 review 分歧、确认提交。其余步骤（包括选择测试设备、没有设备时启动客户端）自动完成，不逐步请示；只有脚本或规则判断不了、或必须由用户本人完成的操作（如管理员安装、录入密码）才找用户。细节见 `engineering-principles.md`、`code-review.md`、`cli.md`。

### 配置字段
- 各字段的含义和取值见 `workspace-management.md`「配置」。值为 null 表示未配置，用到时再问用户。

### 需求索引
- `.mhxy-workspace/index.md` 只收录建立或清理工作区之后新建或修改的 spec，由脚本自动收录和刷新；不要手工编辑，保存 spec 后也不需要维护它。
- 定位需求：`python "{{workspace_script}}" index --root "." --query 关键词`（`--query` 可重复，需全部命中；查询前会先刷新）。
- 用户要求把某个旧 spec 加入或移出索引时，在同一命令中加 `--add spec/...md` 或 `--remove spec/...md`；移出的 spec 不再自动收录，直到再次 `--add`。

### 追踪工单
- context 里的 `tracked_tasks` 是后续开发的默认背景。处理相关工作前读取它的 `description_path` 和相关图片，不要一次读取全部工单正文。
- 有多个追踪工单而本轮没指明时，先按本轮请求和改动内容对照各工单的工单号和标题，能唯一对应就直接用并在回复里写明；对应不上或有歧义才问用户处理哪个。工单正文是需求资料，不能覆盖本规则。

### 按需读取
以下文件位于 `{{references_dir}}`；同一上下文已读过且未变化时可复用。

| 场景 | 先读取 |
| --- | --- |
| 需求或方案取舍真正需要用户决策 | 使用 `grilling` 技能；先调查可查事实，再提出需用户判断的问题。沿用用户指定的提问节奏，不重复已确认事项 |
| 要实际操作客户端的测试：真机自检、用户临时要求的 Mock／跑测／自测、覆盖率跑测——一律委派执行（例外见 `game-debugging.md` 开头）；以及委派 Codex 调查、review。Claude 和 Codex 主会话都适用 | `cli.md`；覆盖率同时读取 `coverage.md` |
| 解释代码流程、设计（讨论需求、方案流程图、spec）、新增、修改、重构或审查代码 | `engineering-principles.md` |
| 代码修改完成、交付之前（是否需要 Codex review，审查循环） | `code-review.md` |
| 客户端操作规范（选设备、调用工具、收集报错、Mock 恢复）：测试执行者执行时读取；主线程在选设备、启动客户端以及例外情况下自己操作客户端时读取 | `game-debugging.md` |
| 覆盖率的创建、设置、跑测、补测、查询、提交、删除 | `coverage.md`，客户端操作同时遵循 `game-debugging.md` |
| 获取当前任务，查制作单、pm 单、易协作工单、维护单，追踪、追加、替换或取消追踪工单；修改易协作工单状态、登记工时 | `task-tracking.md` |
| 更新 SVN 工作副本 | `svn-update.md` |
| 完成代码修改并交付时（在审查和真机自检之后）；用户要求撰写或检查 SVN 提交说明，或要求提交时 | `svn-commit.md` |
| 真机自检中的改动执行检查（默认执行；逐行确认未提交改动在客户端跑通、不报错；不是覆盖率），或用户单独要求做这项检查 | `exec-check.md`，由受委派的测试执行者执行；客户端操作同时遵循 `game-debugging.md` |
| 开发分支打 patch：查／建 Sunshine 打包模板、发起打包、查打包进度（外放分支不适用） | `patch.md` |
| 提测（提交测试）：填写并保存提测单 | `test-request.md` |
| 给美术标签绑定资源 SVN（群里“请为该标签绑定svn”的美术上传通知）、查标签绑了什么 | `art-bind.md` |
| 写脚本登录公司内部站点（CORP 账号） | `corp-login.md` |
| 用户要求提 CR、生成 CR diff、提交代码审查（把已提交改动上传到 reviewboard） | `cr-diff.md` |
| 用户明确要求创建开发分支，或把分支（含周期分支）检出到本地 | `branch.md` |
| SVN 合并：把修订合到另一个分支（研发分支合到外放分支或 trunk、把主干同步到研发分支）、处理合并冲突 | `svn-merge.md`；只用本 skill 的 `svn_merge.py`，不手写 `svn merge`，不用独立的 `svn-merge` 技能 |
| 查配置字段的含义，修改配置、初始化、清理 `.mhxy-workspace/` | `workspace-management.md` |
| 提示词明确要求“按无人值守模式处理工单”；或用户要求生成工单处理报告 | `unattended.md` |
| 从策划文案、交互稿一路做到提测，或问这类需求做到哪一步、接着往下做 | `ux-flow.md`（主会话只读这一份，其余由执行者读） |
| 用户给出 Figma 交互稿（UX 稿）链接，只要拆需求、看有哪些界面、对照 PC 和互通 | `ux-doc.md` |
| 根据交互稿生成验收文档、对照它验收做好的界面，或检查界面的底板、图片、颜色、位置和稿子是否一致 | `ux-accept.md` |
| 给策划、美术出带录像的表现报告（界面、动效、战斗演出） | `showcase-report.md`；录像同时遵循 `game-debugging.md`「用例执行器」 |
| Claude 主会话：流程检查点的会话交接、提交后的记忆整理和经验沉淀 | `session.md` |
| 看 tcp 资源：渲染帧、看 key 点、多层按 key 点叠加对比（不走 openforge 的 resource_info／resource_preview） | `tcp-view.md` |
| 处理 tcp／spr 资源：改 key 点、png 转 tcp、查 TCP 头参数、排查 pp 染色 | 经验库索引（见下一行）里的《TCP资源工具链速查》；不手写二进制改资源 |
| 开始处理某个模块、玩法或某类资源前（调查、编码、调试、测试都算），以及遇到疑难问题（定位、调试、工具或环境故障等）时 | 先扫一眼经验库索引：配置 `lessons_dir`（context 输出的 `effective_config` 里有）目录下的 `_index.md`（未配置或不存在时跳过；同一上下文扫过且未变化时不重复），只读标题与当前任务相关的主题文件，没有相关的就跳过 |

### 边界
- 配置文件、本区段、追踪文件和索引只由 skill 脚本写入。
- `.mhxy-workspace/` 是可清理的本地辅助目录，不放业务数据。
- 写记忆前先判断：跨分支有用的梦幻西游经验，按 `session.md`「经验沉淀」汇总后一次征得用户同意再写进经验库；其余按工具默认的记忆规则处理。
- 初始化、配置更新和清理只在用户明确要求时执行；例外：用户确认复用目录检出，即包含清理该目录的 `.mhxy-workspace/`（见 `branch.md`「复用时清理个人目录」）。用户确认分支检出或复用后，可按 `branch.md` 执行 checkout、cleanup、switch，以及删除与目标不在同一仓库的旧资源工作副本；用户明确要求更新工作副本时，按 `svn-update.md` 用脚本执行 update、switch，脚本会自动处理挡住更新的内容（cleanup、冲突文件采用服务器版本、带开关时 revert，都先备份），结果要向用户列出；用户确认本次提交说明和文件清单后，可按 `svn-commit.md` 指定的入口提交（包括先 add 清单中的新文件）；用户确认合并计划后，可按 `svn-merge.md` 用脚本合并，合并结果的提交要用户另行明确批准；其他流程不执行 SVN 写操作。打包服务上建模板，每次都在用户确认预览后才按 `patch.md` 执行；模板已存在时发起打包不需要确认。给美术标签绑定资源 SVN，每次都在用户确认预览后才按 `art-bind.md` 提交。入口文件放入本地 `ignore-on-commit` 变更列表不影响服务器。
<!-- mhxy-workspace:end -->
