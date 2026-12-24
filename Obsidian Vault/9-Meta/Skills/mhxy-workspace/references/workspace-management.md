# 工作区管理

本文件是以下内容的唯一说明：配置、密码、入口文件、需求索引、Claude Code hook 和个人目录清理。其他文档只引用这里。`<skill>` 指本 skill 的安装目录，`<项目>` 指项目根目录。

## 配置

- 用户级：`~/.mhxy-workspace/config.json`，所有工作区共用。
- 工作区级：`<项目>/.mhxy-workspace/config.json`，可选。按键覆盖用户级（包括显式 null），未提供的键继承用户级。账号和密码不能放在这里。

| 键 | 含义 | 取值 |
| --- | --- | --- |
| `pc_client_dir`／`ht_client_dir`（必填） | PC／互通客户端运行根目录（启动程序和 `Log/`） | 绝对路径 |
| `engine_dir`（必填） | 引擎源码目录，用于查 API 和底层实现，不是运行目录 | 绝对路径 |
| `global_resources_dir`（必填） | 全局共享资源（UI、造型等） | 绝对路径 |
| `design_config_dir`（必填） | 策划配置源目录（导表输入） | 绝对路径 |
| `openid_username` | OpenID 账号，工单查询、覆盖率、提测、提 CR、绑定美术资源登录用（见 `corp-login.md`）。修改它会清掉旧密码 | CORP 邮箱（`@corp.netease.com`） |
| `openid_password` | OpenID 密码，只存在用户级 | 只能隐藏输入（见「密码」）；输出里显示为 `***` |
| `coder_name` | 覆盖率开发者名，用于 diff 过滤 | 邮箱前缀；为 null 时取 `openid_username` 的前缀 |
| `default_devid` | 按 IP 查找不到调试设备时的兜底，见 game-debugging.md「选择设备」 | 设备 ID |
| `branches_root` | 开发分支总目录，创建或检出分支时使用，见 branch.md | 绝对路径 |
| `login_accounts` | 自动启动客户端用的游戏账号池，只存在用户级，见「账号池」 | 只能用 `login-account` 维护 |
| `login_server` | 自动启动客户端登录的服务器，一般放工作区级，见「账号池」 | 单行服务器名；为 null 时按分支取默认 |
| `client_idle_minutes` | 自动启动的客户端空闲多久后关闭，见 game-debugging.md「自动启动客户端」 | 1–9999 的整数分钟，默认 30 |
| `patch_template` | 本分支的 Sunshine 打包模板名，打 patch 和提测共用，放工作区级；`patch.py` 自动记录，见 patch.md | 1–64 字符的单行文本 |
| `work_issue` | 本分支默认的制作单，登记工时、推进度用，放工作区级；用户指定时自动记录，见 task-tracking.md「约定：制作单」。和提单平台任务里的 bug 子单（`popo_bug.py task` 的 `subtickets`）是两回事，不要互相核对或替换 | 正整数工单号 |
| `skill_libraries` | 技能库目录：用户点名的技能不在会话列表里时，`workspace.py skill-find` 在这里查找（只读，不安装）。初始化时不询问 | 用分号隔开的绝对路径 |
| `lessons_dir` | 经验库目录，里面有 `_index.md`，见 session.md「经验沉淀」，放用户级。skill 文件里不写它的具体路径 | 绝对路径 |

所有项都可以是 null，表示明确不配置；用到时再请用户补齐。只有标“必填”的五个路径在初始化时要用户确认。

```text
python "<skill>/scripts/workspace.py" sync    --root "<项目>" [--set-global "键=值"]... [--set-local "键=值"]... [--apply]
python "<skill>/scripts/workspace.py" config  --set-global "键=值"... [--prompt-password] [--apply]
python "<skill>/scripts/workspace.py" config  --root "<项目>" --set-local "键=值"... [--apply]
python "<skill>/scripts/workspace.py" context --root "<项目>"
```

- `sync` 初始化或更新工作区，可同时设置配置；`config` 只改配置，不碰入口文件。两者默认只预览，加 `--apply` 才写入。`键=null` 表示不配置。
- `context` 查看合并后的配置（已脱敏）、追踪工单和索引状态，同时修复 skill 链接、更新落后的入口规则。
- 配置文件只由脚本写入：不要手写 JSON，也不要直接输出配置原文。
- 发现的路径只作建议，由用户确认。脚本报告目录不可用时请用户核实，不要自动替换。

## 密码

密码不能出现在命令行参数里，只能在交互终端隐藏输入：

```text
python "<skill>/scripts/workspace.py" config --set-global "openid_username=<CORP邮箱>" --prompt-password --apply
```

agent 的命令工具通常没有交互终端，脚本会直接报错。此时：
- **Claude Code 桌面版**：用 `run_in_terminal` 启动命令，请用户在 Terminal 面板里输入密码。
- **其他情况**：把完整命令交给用户在自己的终端运行，完成后再继续。

不要用其他方式绕过。工单查询和覆盖率脚本没有已存密码时，处理方式相同。清空密码用 `config --set-global "openid_password=null" --apply`。

## 账号池

自动启动客户端按顺序选第一个空闲账号，登录第一个角色。密码输入方式同「密码」：

```text
python "<skill>/scripts/workspace.py" login-account --account <游戏账号> --apply                    # 新增（排在最后）或更新密码
python "<skill>/scripts/workspace.py" login-account --account <游戏账号> --remove-account --apply   # 移除
```

**服务器**：外测分支（`test_` 开头的周期分支）默认 `模拟15`，trunk 默认 `模拟14`。用户要用别的，或其他分支需要时，由用户说出服务器名，用 `config --set-local "login_server=<服务器名>"` 保存到当前工作区。

- **写法**有三种：`模拟<编号>`；内服服务器列表里的名字（如 `王卓为-trunk`）；不在列表里的写选服界面上的 `大区名-服务器名`，要写全（如 `孙锐贤-test_branch`）。
- “模拟服”是类别，不是服务器名：用户只说“模拟服”时问具体编号，不要替用户编，也不要当选项。
- 账号池的账号要在这台服务器上有角色，否则只会等到超时。换服务器前先确认，或沿用其他工作区已经能登录的服务器。

## skill 链接自检

本 skill 和同级的其他 skill 放在共享目录里，用目录联接（junction）链接进 `~/.claude/skills` 和 `~/.codex/skills`。每次 `context` 都检查，缺失、失效或指向别处的自动补建，不碰目标目录；也可以单独运行 `scripts/skill_links.py`。

- `skill_links_repaired` 不为空时告诉用户补建了哪些。Claude Code 在会话中途就能发现，Codex 要到新会话才加载。
- 同名的普通目录或文件不替换，记入 `problems`，由用户处理。

## sync 做什么

- **AGENTS.md**（Codex 读取）：写入完整规则区段，模板是 `assets/managed-block.md`。**CLAUDE.md**（Claude Code 读取）：只写元数据和一行 `@AGENTS.md`。区段外的内容、编码和换行都保留；不是 UTF-8 时 `warnings` 会提示，由用户决定是否转换。
- **Claude Code hooks**：在 `<项目>/.claude/settings.local.json` 登记 SessionStart（自动加载 `context`）和 PostToolUse（写入 spec 后立即收录），不动其他设置。
- **需求索引**：没有收录名单时新建，然后刷新。
- **防止误提交**：把受版本控制的 `AGENTS.md`、`CLAUDE.md` 放进 `ignore-on-commit` 变更列表，TortoiseSVN 提交时默认不勾选；真要提交团队规范的修改，手动勾选即可。已在用户自己建的变更列表里的不移动，只警告。
- **不修改**业务代码和 spec，不执行其他 SVN 操作。
- `entry_rules_changed` 表示规则内容是否变化，单纯升级版本号不算。
- **报错时**：目标文件只读、标记异常、结构版本未知或版本降级都会停止且不写入，按报错处理原因，不要删除标记来绕过。进程被杀或断电可能留下不一致，重跑时先处理报出的问题。
- **必须先初始化**：`context`、`index`、`track`／`untrack`、`coverage-task` 和 `precommit.py --mark-reviewed` 要求 `--root` 已经 sync 过，否则报错，避免从子目录运行时另建一个 `.mhxy-workspace/`。
- **合并时不要手工还原入口文件**：`svn_merge.py` 会自动暂存和放回（见 [svn-merge.md](svn-merge.md)）。合并停在冲突上时，`context` 等命令会提示“有一次合并停在半路”，处理完就恢复，不要因此重新初始化。

## 入口规则自动更新

skill 升级后不需要逐个工作区 sync：`context` 发现受管区段的发布版本低于 skill，就自动重写 AGENTS.md 和 CLAUDE.md 的受管区段。

- 版本相同但内容不同（安装路径变了、手工改过）、hook 命令的路径变了，或结构版本不同时不会自动更新，要重新 `sync`。
- 更新过时输出 `entry_rules_updated`。`rules_changed` 为 true 时照 `notice` 重新读取受管区段，并向用户说明变化。
- 失败只记入 `problems`，不写入任何文件；按提示处理后重跑，或用 `sync` 查看完整报错。`context --no-entry-update` 本次不更新。

## 需求索引

`spec/` 是团队共用的，索引只收录**你在这个工作区里新建或修改的 spec**，不收录他人的或历史的。起点时间和名单记在 `.mhxy-workspace/index-state.json`；首次初始化或清理之后以当前时间为起点，旧 spec 不收录。

- **自动收录**：Claude Code 写入 `spec/` 下的 `.md` 后立即收录；每次 `sync`、`context`、`index` 还会把起点之后修改过、且 svn 显示有本地改动的加入。
- **合并未提交时**（输出中 `svn` 为 `merge_pending`）：分不清是不是自己的改动，暂停按 svn 收录。这段时间自己改的 spec 靠 hook 或 `index --add` 收录，提交后恢复。
- **名单只增不减**，提交后仍保留；文件删除或改名后旧路径自动移出。`--add` 不受起点限制；`--remove` 移出的不再自动收录，除非再次 `--add`。
- **index.md** 每次重新生成，手工修改会被覆盖。它取每篇的第一个标题和第一行正文，想更准确就改 spec 的标题和开头一句。

查询：`python "<skill>/scripts/workspace.py" index --root "<项目>" [--query 关键词]... [--add 路径]... [--remove 路径]...`，所有关键词都要命中，最多返回 50 条。

## 清理个人目录

只在用户明确要求清理 `.mhxy-workspace/` 的全部内容时执行；“清理业务工作副本”不是这个动作。先预览，确认范围符合要求后再加 `--apply`；授权已经明确时不重复询问。

唯一的例外是复用目录检出：用户确认复用某个目录（`branch.py checkout --reuse`）即包含清理，由脚本自动执行，见 [branch.md](branch.md)「复用时清理个人目录」。预览阶段要把清理这一步和其中的条目告诉用户。

```text
python "<skill>/scripts/workspace.py" clean --root "<项目>" [--apply]
```

- **会删除**目录内的全部内容，无法撤销，预览的 `entries` 列出有哪些。其中这几样删了会丢东西，预览时提醒用户：工作区级配置、工单追踪和覆盖率登记、用例和通过记录 `cases/`、会话交接 `handoff/`、处理报告 `reports/`、交互稿拆分和验收结果 `figma/`、SVN 更新的备份 `backups/`（确认里面的 patch 不再需要）、CR 上传记录 `applied.json`（之后不再能拦截同一工单的重复上传）。
- **不会修改** spec、业务代码、AGENTS.md、CLAUDE.md、用户级配置、经验库和远端任务。
- **拒绝清理**：`codex-cli/` 有任务未结束、未 release 或状态未知时报错并列出，不删除任何内容。先等结束、取消或 release；没有 `state.json` 的目录核实后由用户手动删除。
- 遇到符号链接或目录联接会整体停止：请用户先核实处理，不要用递归删除绕过。不要在其他程序正在修改这个目录时清理。
- 清理后不需要重新初始化，下次 `context` 会以当时为新起点建立空索引。
