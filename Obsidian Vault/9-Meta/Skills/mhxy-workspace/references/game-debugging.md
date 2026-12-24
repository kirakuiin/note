# 游戏 MCP 调试

在用户或内部流程需要 Mock、调试、debug、运行时探测或自测时先读取本文件。仅分析或生成代码时不操作游戏；实际执行要遵循任务授权。测试执行者和自己操作客户端的主线程都遵守。

要实际操作客户端的测试（真机自检、临时要求的 Mock／跑测／自测、覆盖率跑测）默认委派执行（见 [cli.md](cli.md)）。以下情况主线程可以直接做：

- 只调用一次、只读的探测（如读一个变量、确认客户端状态）；
- 用「用例执行器」跑已有的或新写的用例：`codex_cli.py lock` 加锁 → 运行 → 核对报告和 `restoration` → `release --restored`。出现以下任一情况就转委派，任务说明里写上已有的用例文件、报告路径和已排除的原因：
  - 要逐步手动调工具；
  - 改过一次再跑仍未通过（断线、超时等与用例无关的失败，核对客户端状态后重跑，不计入）；
  - 要改用例结构（增删步骤、换取证方式、换 Mock 方案），而不只是改参数或断言里的值；
  - 需要执行器步骤之外的手段：不在 `exec` 的客户端代码里自己加截图、录制、定时器或监听；确实需要时转委派，或先按「候选原语」扩展执行器。

## 选择设备

设备由主会话确定，不需要用户确认，也不需要用户打开客户端：

1. 用户指定了 `devid`（包括 Hunter 链接参数）就用它；不可用时报告，不要擅自换角色。
2. 未指定时按 spec 和本次改动决定测哪几端：只有 PC 走得到的（如 `win32/`）测 `pc`，只有互通走得到的（如 `mobile/`）测 `ht`，两端都走到或判断不了时都测。每一端各运行一次 `client_launch.py select --platform <pc|ht>`（用 Bash 工具的 `run_in_background`），各得一台设备，分别委派。
3. `select` 取第一台类型相符、加载当前工作区源码、已登录且没有设备锁的在线设备，没有就自动启动一台。输出 `devid`、`how` 和 `skipped`（跳过的设备和原因，交付时说明）。`--dry-run` 只扫描，不启动。
4. `select` 报 `mcp_error`（按 IP 查找本身失败）时，才用配置里的 `default_devid`，并用 `C_app.get_platform()`（`win32` 为 PC，`mobile` 为互通）确认类型。它离线、未连接或 Hunter 初始化失败时，依次试同一 ID 加 `_i1`、`_i2`；都不行或没有配置时问用户要设备 ID。
5. 同一任务一直用同一台设备；遇到代码异常、业务状态问题或普通超时不要换。唯一例外是客户端没加载到最新代码，见 `exec-check.md`「准备客户端」。
6. 每个新的客户端操作任务或切换设备时调用一次 `init_client`。它会清除旧事件，同一任务内不要重复调用。

## 自动启动客户端

只由主会话执行，测试执行者不启动客户端。用户装过一次计划任务后不再弹 UAC：

```text
python -X utf8 "<skill>/scripts/client_launch.py" <select|launch> --root "<项目>" [--platform pc|ht] [--server <服务器名>] [--dry-run]
python -X utf8 "<skill>/scripts/client_launch.py" doctor --root "<项目>"
python -X utf8 "<skill>/scripts/client_launch.py" close --root "<项目>" (--mine | --devid <devid> | --pid <进程号>) [--dry-run]
```

- **会等很久**：全机一次只启动一台，排队最多 30 分钟，等空闲账号最多 40 分钟。用 `run_in_background` 等它自己结束，不要中途杀掉重试或另想办法启动，也不要用 mh-patch-mcp 的 `control_aluba_client` 代替（不能指定 workspace 和账号）。
- **失败**按输出的 `advice` 处理，不要重试或换方式启动；`device_timeout` 的 `diagnosis` 是从日志查出的原因。
- **服务器**：`--server`（只覆盖本次）> 工作区配置 `login_server` > 分支默认（`test_` 开头的外测分支 `模拟15`，trunk `模拟14`）。用户说只这次用就传 `--server`，以后都用就按 workspace-management.md 保存；报 `need_server` 时问用户。名字写 `模拟<编号>`、内服服务器列表里的名字或 `大区名-服务器名`，不能截短。账号要在该服务器上有角色，客户端版本也要匹配。
- **客户端类型**由客户端目录当前同步的版本决定，与 `xy1.ini`、分辨率无关；`doctor` 列出每个目录的实际类型。
- **跳过版本检查**（日志报版本不匹配时）：只在内服测试客户端上做，首次需用户同意。备份客户端目录的 `xy1.ini`，按字节只把 `[Net] no_anywhere` 的值改成 0（`inner_test` 不为 0 才生效），保持原编码和换行；再把 `<Sunshine>/SunshineStarter/Plugins/Aluba/_Res/toClient/mhedit.wdf` 复制到客户端根目录（MD5 一致就不用动），重新启动。PC 和互通目录分别检查。
- **只走老登录流程**：`xy1.ini` 的 `[Setting] loginseq` 应为 `2`，不是时请用户在登录界面取消勾选“新登录启动”；同意后也可以按上面的方法只改这一项。
- **关闭**：整个流程结束时关，同一流程的多轮测试复用同一台。交互开发在提交成功或用户放弃改动后，由主会话运行 `close --mine`；无人值守由调用方关，会话自己不关。只会关本脚本启动、没有设备锁的客户端，用户自己开的不动；`outcome` 为 `failed` 时看 `error`。
- **空闲兜底**：`select`／`launch` 开始前自动关掉空闲超过 `client_idle_minutes`（默认 30 分钟）的登记客户端，规则见 `specs/2026-11-12-client-auto-close.md`。
- **部署**（新电脑或重装后）：用户在管理员 PowerShell 运行 `client_launch.py install`，再按 workspace-management.md 录入账号池；`doctor` 列出还缺什么。客户端目录变化或 skill 更新启动器后要重新 `install`。

## 找到并调用工具

- **先看实际工具定义，不要猜参数。** Claude Code 的工具名形如 `mcp__mh-game-mcp__execute_code`，可能延迟加载：先用 ToolSearch 搜索 `execute_code` 和 `init_client`，搜不到才算未接入。
- **优先用专用工具**，覆盖不了的探测、函数调用和 Mock 才用 `execute_code`：
  - UI：`get_ui_navigation` → `get_top_panel` → `get_panel_interactive_widgets`；改控件前先看 `get_ui_control_docs`，再 `set_ui_data`。
  - NPC：`goto_npc`／`click_npc` → `get_npc_chat` → `click_option`／`answer_question`。
  - 移动：`walk_to` 是异步的，用 `get_distance` 验证到达；`goto` 是跳转，不等于普通寻路。
  - 游戏指令：`execute_command`；不确定时先 `search_chat_cmd`。
- **缺测试条件时先查指令补齐**：门派、等级、技能、道具、锦衣栏、血量、战斗场景等不满足时，用 `search_chat_cmd` 查现成的 GM 指令执行（例：切门派 `$at cs 门派号|人物等级|技能等级`，开锦衣栏 `$at jinyi/get_yigui`），查不到或执行后仍不满足才停下上报。不要因为“角色不对、没有道具”直接放弃，也不要走付费弹窗。
- **测试账号的数据可以随意修改**，不需要另行确认；只有 `$halt` 之类影响整个服务器或其他玩家的指令仍需授权。
- 客户端代码不要发给 MOS2 服务端工具。
- **`execute_code` 的写法**：传 `devid`、多行 `code` 和 `need_loginfo: true`，最后一行用裸表达式取返回值，只返回精简数据。先核对目标函数、参数和前置状态，按客户端的 Python 版本编写。顶层定义的名字（包括 import）在函数里看不到：import 写在函数内，共用的逻辑放进同一个外层函数或作为参数传入。局部变量不能跨调用保留；不要阻塞主线程，没有依据不要 reload。

## HTTP 保底脚本

MCP 工具没有接入时使用（第二条是 Bash 语法，其他 shell 用等价的 UTF-8 文件输入）：

```text
python -X utf8 "<skill>/scripts/game-debugging/mcp_eval.py" "<UTF-8代码文件.py>" "<devid>"
python -X utf8 "<skill>/scripts/game-debugging/mcp_call.py" <工具名> < "<UTF-8参数.json>"
```

- `mcp_eval.py` 调用 `execute_code`，`mcp_call.py` 用于其他工具，参数如 `{"devid":"<devid>","command":"$at ..."}`。脚本的握手不能代替 `init_client`。
- 退出码 0 只说明取到了工具的 `result`，业务是否成功按下一节检查。网络故障或结果不明时，不要换另一个通道重复执行。
- 接入 MCP：入口 `https://mh-game-mcp.eros.nie.netease.com/mcp`。Codex 写在 `~/.codex/config.toml` 的 `[mcp_servers.mh-game-mcp]`；Claude Code 运行 `claude mcp add --transport http --scope user mh-game-mcp <入口>`，新会话生效。

## 读取结果与处理失败

- 先检查 MCP 或工具本身是否报错。成功时优先取 `structuredContent`，没有就解析 `content` 里的 JSON 文本；业务载荷的 `result` 中 `ret` 是返回值，`error` 是异常（保留完整堆栈），`loginfo` 是打印输出。
- `ret: null` 可能是正常返回；整个响应为 null 或无法解析时不代表成功，不要盲目重放。
- 超时、断线和部分异常可能发生在操作已经生效之后：先核对状态，确认未执行或可以安全重复后再重试。只针对明确的错误修正，通常最多 1–2 次。
- 优先用返回中已带的 `client_event`；`get_client_event` 读取后会清空，不要反复读取。不要让多个代理并行操作同一台设备。

## 收集客户端报错

`execute_code` 的 `error` 只包含这次调用当场抛出的异常；移动、点击、回包后的刷新、定时器和事件回调里的报错都在之后的帧。用例执行器会自动收集；手动操作时用模板 `scripts/game-debugging/error_watch.py`：

1. **开始**：操作前发送该文件全文，最后一行写 `error_watch_start()`。返回的 `stale` 不为空，说明上次的收集没有正常结束，其中的记录单独说明，不算本次。
2. **操作**：照常调用工具或 `execute_code`。
3. **结束**：操作后等 2～3 秒，再发送该文件全文，最后一行写 `error_watch_finish()`。无论操作是否成功都要执行。

- **判断**：逐条区分与本次有关和无关的报错，无关的也要列出并说明理由。`dropped` 大于 0 说明报错超过 50 条，需要先处理。
- **收集不到的**：引擎层崩溃、`except: pass` 吞掉的异常、其他线程的错误、收集结束后才执行的回调；这些要用断言检查状态。`except: traceback.print_exc()` 打出的能收到。
- 客户端 `Log/` 下的日志只作补充，不一定及时刷新。文件名带进程号（`log_<pid>.txt`、`errorlog_<pid>.txt`），先用 `os.getpid()` 确认是哪个，只看操作前后的内容。

## 用例执行器

所有玩法的测试（含战斗）都优先写成 JSON 用例，一次跑完，不要逐步手动调用工具：

```text
python -X utf8 "<skill>/scripts/game-debugging/case_runner.py" run --root "<项目>" --devid "<devid>" [--no-init] [--settle 秒] <用例.json | spec.md> ...
python -X utf8 "<skill>/scripts/game-debugging/case_runner.py" search --root "<项目>" [--issue <工单号>] [--file <被测文件>]... [--changed] [关键词 ...]
```

**先找再写**：
1. 先 `search --issue`、`--file` 或 `--changed` 查工作区已有的用例，条件可以组合。`changed_since_pass` 为真表示通过后用例改过；`problems` 里是读不了或缺归属字段的，先修好。
2. 有命中的先跑，有缺口时在原文件里补或在同目录加文件，不重写。
3. 没有命中再按关键词 `search` 查模板（`<skill>/assets/cases/`）；模板也没有时会按技能名给出战斗用例骨架。在模板或骨架上改，不要从头写。

**归属**：放在 `.mhxy-workspace/cases/<工单号或功能名>/*.json`（覆盖率用例放覆盖率任务目录，见 `coverage.md`），写归属字段 `issue`（工单号字符串或 `null`）、`spec`（相对项目根的路径或 `null`）、`targets`（被测文件、以 `/` 结尾的目录或模块名）、`keywords`（检索词）。周期内一直保留。要跨周期保存的：有 spec 的功能，真机自检通过后由主会话写进 spec 的「测试用例」一节（json 代码块，`spec` 字段指向该 spec），以后直接用 spec 路径重跑；能通用的提升为模板。

**骨架**：清场（自动，其余前置状态用 `assert`／`wait_for` 确认）→ 造局（`setup`、`gm`、`mocks`、`exec`）→ 执行（异步结果用 `wait_for`）→ `assert`，需要时加 `exec_check` → `finally` 里恢复 GM 造出的状态（如 `$at kill` 后 `wait_for` `war_out`）。Mock 和报错收集由执行器自动恢复。

**字段**（写错时执行器会在连接客户端前指出；完整说明见 `specs/2026-11-05-case-runner.md`）：
- `mocks`：`{"name", "patch": "模块.属性", "value": "表达式，可用 orig"}`，自动备份和还原；其他情况用 `{"name", "install", "restore"}`，`restore` 最后一行返回核对结果 `True`。`sdata.xxx` 上的 Mock 只改代理对象，直接读 `xxx_sd` 模块的代码看不到。
- `setup`：`school: [门派, 流派]`（不一致时必须写 `allow_destructive: true`，转门派会清空经脉）、`teji`（特技名）、`items`、`gm`。
- `steps` 每步一个类型：`exec`（可 `save_as`）、`gm`、`mcp`（工具名 + `args`，可 `save_as`）、`wait_for`（`expr` 或 `preset`，`timeout` 默认 30 秒）、`assert`（可 `message`）、`exec_check`（`cases` 为定义 `CASES` 的代码，`files` 可选，规则同 `exec-check.md`）、`war_act`、`pump`、`screenshot`。
- `finally`：步骤列表，`steps` 无论成败都执行，在还原 Mock 之前；失败也判用例失败。
- `clean_ui`（默认 `true`）：开局关掉签到、推送、NPC 对话框和道具、任务、商城等常见界面。被测内容就是这些界面时写 `false`。清单外的弹窗不会关，在 `clean_ui.visible` 里能看到。
- `ignore_errors`：正则列表，只写已确认与被测内容无关的既有报错（如退出战斗时的 `NSRank 的size不对`），正则要具体，并在汇报里说明。
- 占位符 `{devid}`、`{root}`、`{vars.名字}`、`{args.名字}`；代码里 vars 以 `repr()` 代入。
- 战斗等待预设：`war_in`、`war_out`、`war_turn`（`args.n`）、`war_idle`、`war_action`（`args.magic_id`、`args.n`：该技能已播完的出手次数，需要 `frames: true`）。
- `war_act`（前置 `war_idle`）：`{"role": {"act", "id", "target", "item"}, "pet": {...}, "wait": true, "timeout": 90}`。人物 `act`：`attack`、`magic`（法术编号）、`sp`（特技编号）、`guard`、`protect`（必须写 `target`）、`item`（道具名或造型编号）、`fabao`（法宝造型编号）；召唤兽没有 `sp`、`fabao`，不写 `pet` 时全部防御。目标写 `e0`（敌方）、`f0`（其他友方）、`self`、`pet` 或 wid。默认等到下一回合可下指令或战斗结束。不支持身外化身、奇袭召唤兽等额外单位。
- `pump`（前置 `war_idle`）：在真实战斗里直接播放技能表现，不经服务端结算。`{"perform": {"magic_id", "attacker", "victims", "hp_chg", "hits", "life", "status", "addons"}, "timeout": 15}`，只有 `magic_id` 必填；逐条写事件用 `events`，见上述 spec。超时后要 `$at kill`；技能较长时先用 GM 关回合倒计时。

**录像和截图**（按需开，文件路径在报告的 `media`，拿不到只记 `unverified`）：
- `record: true` 录整个用例的 mp4，从游戏外录客户端窗口，30 帧，锁屏或被遮挡也能录。`media.video_source` 为 `engine` 时是退回了客户端自带录像：约 13 帧，帧数驱动的效果会快一倍，不能用来判断时长。
- `screenshot` 步骤（值为说明）截当前画面。截图会让画面闪烁，**同一个用例只用录像或截图之一**：连续的表现（技能、受击、特效、回合流程）一律录像，几张图以内能确定的才截图。不在客户端代码里自己调 `utils.screenshot` 或 `C_app.start_record_screen`。
- 看录像内容：用 `case_runner.find_ffmpeg()` 返回的 ffmpeg 在本机抽帧（找不到就告诉用户，不要搜索磁盘），先拼总览图（如 `-vf "fps=1,scale=240:-1,tile=8x5" -frames:v 1`），再细看某段。给策划、美术的报告按 `showcase-report.md`。
- `frames: true` 导出本场战斗的帧数据 JSON，用例开始时不能在战斗中。

**判读**：报告在 stdout 和 `.mhxy-workspace/cases/reports/`。`status` 只是初判，逐条看 `errors`（区分有关和无关）、`unverified` 和 `restoration`；`unknown` 时按「Mock 与验证」检查残留。返回值显示为 `{"clipped", "length", "file"}` 时，完整内容在 `file`。用例本身写错时修正后重跑；业务缺陷带报告返回。

**候选原语**：写用例时自己写的、可能复用的等待条件、弹窗关闭方式、造局步骤、整段用例或新步骤类型，由测试执行者在 test 结果的 `candidates` 里上报，注明真机跑通的次数（格式见 `cli.md`「读取结果」）。执行者不改 skill；主会话汇总后经用户一次确认，再加进 `PRESETS`、`_case_clean_ui`、`assets/cases/` 或新步骤类型，并补单元测试。

## Mock 与验证

- 手动 Mock 时，替换前保存原来的函数、属性、模块和监听状态。同步 Mock 用 `try/finally` 恢复：原先不存在的属性要删除，新增的监听要解除。跨调用或异步的，明确保存位置、完成条件和恢复步骤，观察完成后再恢复；中断后检查残留，无法恢复时如实报告。
- 控件 ID、物品位置、NPC 序号都从当前状态获取。异步的移动、UI 操作和服务端指令，通过后续状态来验证。
- 沿 `get_parent()` 向上遍历控件时，必须同时设最大步数（如 32）和按 `get_instance()` 去重，遇到 `None`、实例为 0、已访问或超过步数就停止，并返回停止原因：部分 UI 的父链在顶层成环（见于 HT 奇袭召唤兽面板），会死循环卡死客户端。其他 `while` 循环同样要设上限。
- 交付时分别说明代码是否成功、客户端表现是否正确、服务端是否生效，以及证据、未验证的范围和临时状态的恢复结果。用户要求保留的状态，按任务目标处理。

## 服务端指令

- 前缀：普通服 `$`，战斗服 `$%`，客户端 `$$`。服务端 `$call 文件->函数(...)` 中的 `$id` 是自己 uid 的占位符，不能改写成客户端 `$$call`。不要给已有前缀的指令重复拼接，也不要凭前缀猜执行权限。
- 指令回显在聊天的 254 频道（`RECV_SYSTEM_MSG`）。
- 改运行期变量（run_conf）：`$call 文件->wizcmd($id, "ls 变量")`／`"set 变量 值"`／`"reset_conf 变量"`。改之前记下原值和是否已被覆盖，测试结束恢复：原来是默认值就 `reset_conf`，原来有覆盖值就设回原值。update 不会清掉覆盖值，只有重启才恢复默认。

## 战斗测试

- 开始：`$at fightN <敌方单位数量>`。结束：`$at kill`，不要用 `$halt`（可能导致崩溃）。
- `fightN` 造出的敌方机器人没有武器层等装备层。测造型分层（武器、锦衣等）的表现时，观察对象要包含主角或指定造型。
- 每回合人物和在场召唤兽都要下指令。`$at ka` 会让回合超时失效，只给人物下指令时服务端会一直等召唤兽；卡住时用 `$at ka 0` 解除，或给召唤兽下防御、攻击指令。
