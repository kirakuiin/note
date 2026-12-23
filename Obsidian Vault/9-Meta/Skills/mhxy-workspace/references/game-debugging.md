# 游戏 MCP 调试

在用户或内部流程需要 Mock、调试、debug、运行时探测或自测时先读取本文件。仅分析或生成代码时不操作游戏；实际执行要遵循任务授权。

要实际操作客户端的测试——第 5 步真机自检、用户临时要求的 Mock／跑测／自测、覆盖率跑测——默认委派执行（见 [cli.md](cli.md)）。以下情况主线程可以直接做：
- 只调用一次、只读的探测（如读一个变量、确认客户端状态）；
- 用「用例执行器」跑用例，包括重跑 spec「测试用例」一节里已有的用例做回归，也包括主线程自己新写的用例：`codex_cli.py lock` 加锁 → 运行 → 核对报告和 `restoration` → `release --restored`。出现以下任一情况就停下来转委派，不继续自己试：
  - 逐步手动调工具的跑测；
  - 同一批用例第二次运行仍未通过。第一次失败后只允许改一次再跑；断线、超时这类与用例无关的失败，核对客户端状态后重跑不计入；
  - 要改的是用例结构（增删步骤、换取证方式、换 Mock 方案），而不只是改参数或断言里的值；
  - 需要执行器步骤之外的手段：主线程写的用例只用执行器提供的步骤类型，不在 `exec` 的客户端代码里自己加截图、录制、定时器或监听。确实需要时转委派，或先按「候选原语」扩展执行器。

  转委派时把已有的用例文件、报告路径和已排除的原因写进任务说明，执行者接着做，不从头来。

本文件是客户端操作和恢复规范，测试执行者和例外情况下的主线程都遵守。

## 选择设备

设备由主会话确定，不需要用户确认，也不需要用户打开客户端：

1. 用户指定了 `devid`（包括 Hunter 链接参数）就用它；不可用时报告，不要擅自换角色。
2. 未指定时，先按 spec 和本次改动决定测哪几端，不问用户：只有 PC 走得到的改动（如 `win32/` 下的文件）测 `pc`；只有互通走得到的（如 `mobile/` 下的文件）测 `ht`；PC 与互通两端都会走到的公共逻辑，或判断不了时，两端都测。每一端各运行一次 `client_launch.py select --root "<项目>" --platform <pc|ht>`（用 Bash 工具的 `run_in_background`），各得一台设备（启动会自动排队，见「自动启动客户端」）；两端分别委派 test 任务，一台设备一个执行者（见 cli.md「设备锁」）。
3. `select` 在本机在线设备（`get_devices_by_ip`，同机多开的实例也会列出）中，按顺序取第一台**类型相符**（`C_app.get_platform()`：`win32` 为 PC，`mobile` 为互通）、**加载当前工作区源码**（`mainmenu.__file__` 在项目根目录下）、已登录且没有设备锁的；没有就按「自动启动客户端」启动一台。输出 `devid` 和 `how`（`online` 或 `launched`），跳过的设备和原因在 `skipped` 里，交付时一并说明。加载其他工作区或打包脚本的设备测不到本次改动，不选用。加 `--dry-run` 只扫描，给出会选用的设备或启动计划（`how` 为 `would_launch`），不启动客户端。
4. `select` 报 `mcp_error`、按 IP 查找本身失败（例如网络环境导致匹配不到）时，才用配置里的 `default_devid`，并用 `C_app.get_platform()` 确认类型相符。它明确离线、未连接或 Hunter 初始化失败时，依次尝试同一 ID 加 `_i1`、`_i2`（同机多开的实例）。都失败或没有配置时，向用户报告并询问设备 ID。其他失败按「自动启动客户端」的 `code` 处理。
5. 同一任务一直用同一台成功的设备；遇到代码异常、业务状态问题或普通超时，不要换设备。唯一例外是客户端没加载到最新代码，处理见 `exec-check.md`「准备客户端」。
6. 设备确定后，每个新的客户端操作任务或切换设备时调用一次 `init_client`。它会清除旧事件，同一任务内不要重复调用。

## 自动启动客户端

客户端以管理员身份运行，由用户安装一次的计划任务代为启动，之后不再弹 UAC。只由主会话执行（测试执行者不启动客户端），用 `scripts/client_launch.py`：

```text
python -X utf8 "<skill>/scripts/client_launch.py" select --root "<项目>" [--platform pc|ht] [--server <服务器名>] [--dry-run]
python -X utf8 "<skill>/scripts/client_launch.py" launch --root "<项目>" [--platform pc|ht] [--server <服务器名>] [--dry-run]
python -X utf8 "<skill>/scripts/client_launch.py" doctor --root "<项目>"
python -X utf8 "<skill>/scripts/client_launch.py" close --root "<项目>" (--mine | --devid <devid> | --pid <进程号>) [--dry-run]
python -X utf8 "<skill>/scripts/client_launch.py" reap --root "<项目>" [--idle-minutes <分钟>] [--dry-run]
```

- **launch 做什么**：确认客户端目录的类型与 `--platform` 相符；用项目根的上一级作为 workspace（加载当前工作副本的 `mhimage/` 和 `_test/`）；查本机在线设备当前登录的账号（`loginenter.Account`），选账号池中第一个空闲账号；触发计划任务启动 `mhmain.exe` 并自动登录第一个角色；等新设备以该账号上线、并确认加载的是当前工作区源码后输出 `devid`。默认等 240 秒，用 Bash 工具的 `run_in_background` 运行。
- **排队和等账号**（用户 2026-12-23 定，账号池里哪个空闲用哪个，全程自动）：全机一次只启动一台，别的会话同时启动时自动排队，最多等 30 分钟（`launch_busy`）。账号都被占用时自动等别的测试释放，最多 40 分钟，期间照常跑空闲兜底。所以 `select`／`launch` 可能运行很久，等它自己结束，不要中途杀掉重试或另想办法启动。
- **客户端类型（PC／互通）**：由客户端目录当前同步的版本决定，与 `xy1.ini` 的 `mobile_user`、分辨率无关。两个目录里的 `mhmain.exe` 是同一个启动壳，引擎是否按互通运行在编译期就定了（`C_app.get_platform()` 返回 `mobile` 还是 `win32`）。按约定 `pc_client_dir`（一般是 `mhxy_dev`）是 PC，`ht_client_dir`（一般是 `mhxy_mini`）是互通；但目录一旦放了指向 `xyq_ht` 的 `cloud_inner.json` 再同步，就会变成互通版。`launch` 启动前读该目录 `update.ini` 的 `[Setting]`（PC 有 `Arch = X64`／`X86`，互通有 `Platform = HT`），只读不改；`doctor` 在 `clients` 中列出每个客户端目录的实际类型，与配置项不符时列为问题。
- **服务器**：优先级为 `--server`（用户本次说明的服务器，只覆盖本次，`launch`、`select` 都可用）> 工作区配置 `login_server` > 分支默认：外测分支（`test_` 开头的周期分支）用 `模拟15`，trunk 用 `模拟14`，其他分支没有默认值。实际采用的来源在输出的 `server_source`（`cli`／`config`／`branch_default`）。用户说要用别的服务器时，只这次用就传 `--server`，以后都用就保存到 `login_server`。名字以“模拟”开头时按模拟服处理：大区 `刘强98服` → 服务器 `模拟<编号>`（如 `模拟15`），必须带编号；“模拟服”“模拟”这类不带编号的名字不是服务器名，脚本报 `server_invalid`，向用户问具体编号，不要替用户编。其他名字依次匹配：内服服务器列表（`serverlist.txt`）中的名字精确匹配；客户端目录 `common/server.ini`（选服界面的大区和服务器，优先 `--platform` 对应的客户端目录）中按 `大区名-服务器名` 精确匹配，如 `孙锐贤-test_branch` → 大区 `孙锐贤`、服务器 `test_branch`（大区名本身可以含 `-`，按已知大区名切分；同一大区下 `test` 和 `test_branch` 是不同的服务器，不能截短）；最后在内服服务器列表中做唯一的模糊匹配。账号池的账号要在该服务器上有角色，客户端版本也要与该服务器匹配，否则只会超时报 `device_timeout`，原因查日志（见 workspace-management.md「账号池」）。没配置且分支没有默认值（`need_server`）时问用户这个分支用哪个服务器，按 workspace-management.md 保存到工作区配置；有多个候选（`server_ambiguous`）时把候选给用户选。
- **其他失败**按输出的 `code` 处理，不要重试或换方式启动：
  - `platform_mismatch`：客户端目录的实际类型（`detected`）与要求不符。报告用户，不要改 ini 硬切；把目录同步回 PC 版按 mhxy-client-sync-launch 处理，需要用户确认。`platform_unknown`：`update.ini` 读不出类型，请用户检查该目录是否完整同步。
  - `launch_busy`：排队超时，报告用户。`all_occupied`：等了 40 分钟账号仍都被本机客户端占用，报告各账号所在设备，请用户关掉一个或添加账号。
  - `need_accounts`、`task_failed`、`task_no_result`、`launcher_error`：运行 `doctor`，把其中的 `fix` 交给用户（`install` 和录入密码要用户在管理员终端或交互终端执行）。
  - `bad_workspace`：例如 workspace 的 `_test/mhimage.wdf` 存在，客户端会加载打包脚本而不是源码。告诉用户，由用户决定是否移走，不要自行删除。
  - `device_timeout`：客户端已启动但没等到登录。查对应客户端目录 `Log/log_<pid>.txt` 里的 `CDlgError`、`S_LOGIN_ERROR`、`S_MOBILE_ERROR` 定位原因，按下表处理；表里没有的报告用户。收集完日志后用 `close --pid <进程号>` 关闭；报告里仍写进程号和日志位置。

    | 日志 | 原因 | 处理 |
    | --- | --- | --- |
    | `CDlgError:服务器信息不正确` | `login_server` 不是真实的服务器名（如写成“模拟服”） | 问用户具体服务器名，重设 `login_server` |
    | `S_LOGIN_ERROR 9`、`CDlgError:版本号不匹配` | 客户端版本与服务器不符，且没打开跳过版本检查 | 见下方「跳过版本检查」 |
    | 握手成功（`S_HANDSHAKE_OK`、`auth_and_get_roles`）后几分钟无进展，最后 `S_MOBILE_ERROR:105` 断线 | 未查清；可能是账号在该服务器上没有角色 | 问用户该服务器上哪个账号有角色，或换用已能登录的服务器 |

- **跳过版本检查**（同 Sunshine 登录页“高级设置”的“跳过版本检查”和“覆盖标准 mhedit.wdf”）：
  - 原理：客户端 `xlogin/login.py` 在 `xy1.ini` 的 `[Net] inner_test` 不为 0 时调用 `wizard/anyversion.py` 的 `LoginAnywhere()`；其中 `[Net] no_anywhere` 为 0 时把脚本、引擎和 exe 版本号改成万能版本，服务器就不再报版本不匹配。`no_anywhere = 1` 时不跳过。
  - 标准 `mhedit.wdf`：来源是 `<Sunshine>/SunshineStarter/Plugins/Aluba/_Res/toClient/mhedit.wdf`（本机常见 `D:/sunshine/...`），复制到客户端根目录；先比对 MD5，一致就不用动。
  - 操作：只在内服测试客户端上做，首次需用户同意。改之前备份 `xy1.ini`，只把 `no_anywhere` 的值改成 0（按字节替换，保持原编码和换行），其他键不动；改完重新运行 `select`／`launch`。PC 和互通目录各有自己的 `xy1.ini`，分别检查。
- **不用“新登录启动”**：测试客户端一律走老登录流程，即客户端登录界面的“新登录启动”不勾选。它对应客户端目录 `xy1.ini` 的 `[Setting] loginseq`：`2` 为老登录（不勾），`1` 为新登录（勾选，代码默认值见 `westworld/sdata/setting_sd.py`，分支判断见 `xlogin/mainmenu.py`、`xlogin/loginenter.py`）。用户要求自动登录统一用老流程；2026-12-08 曾出现客户端停在登录前（`device_timeout`、设备报“未登录游戏服”），用户随后把该项改回不勾，两者的因果尚未单独验证。启动或排查 `device_timeout` 前先看 `loginseq`，不是 `2` 时告诉用户，由用户在登录界面取消勾选（或同意后按字节只改这一项，改前备份）；PC 和互通目录各自检查。
- 只查得到本机的设备；账号在其他机器上登录时会被顶下线或登录失败。读不出账号的设备列在 `unknown_devices` 中。
- **登记**：`launch`（含 `select` 触发的启动）把自己启动的客户端登记在 `%LOCALAPPDATA%\mhxy-cli-testing\clients\`（devid、进程号和创建时间、类型、账号、启动它的项目根、发起方）。发起方取 `--owner` 或环境变量 `MHXY_CLIENT_OWNER`（popo-agent-service 给工单会话设为 `issue:<工单号>`，交互会话为空）。`close`／`reap` 只处理登记过的客户端：用户自己开的、别的工具开的一律不动；有设备锁（正在测试或待恢复）的也不关，不管是谁开的。关闭前用进程号和创建时间核对，原进程已退出（进程号被复用）时只删除登记。
- **关闭时机**：整个流程结束时关，不在每轮测试后关；同一流程里多轮测试（修完 review 意见再测、回归）复用同一台。交互开发在提交成功后（`svn_commit.py` 的 `next_steps` 会提示），或用户放弃本次改动时，由主会话运行 `close --mine`；无人值守由调用方在工单会话结束后关闭，会话自己不关。`--mine` 只关登记中项目根与 `--root` 相同、发起方与本次相同的客户端。
- **关闭方式**：有 devid 时先经 `execute_code` 让客户端自己退出（客户端内先核对进程号，再 `C_app.quit_game(1)`），30 秒内没退出或没有 devid 时由计划任务以管理员权限结束进程；核对进程确已退出后删除登记。输出每台的 `outcome`：`closed`（`method` 为 `mcp`／`task`）、`gone`（已不在，删登记）、`locked`（有锁，不关）、`would_close`（`--dry-run`）、`failed`（保留登记，见 `error`；提示启动器版本过旧时请用户在管理员 PowerShell 重新 `install`）。
- **空闲兜底**：会话崩溃或被关时没人关客户端。`select`／`launch` 开始前自动 `reap` 一次（结果在输出的 `reap` 字段，兜底出错只记在 `reap.error`，不影响选设备）：关闭登记中空闲超过 `client_idle_minutes`（默认 30 分钟）且没有设备锁的客户端。空闲从登记的 `last_used` 算起：启动、`select` 选中复用、`codex_cli.py` 释放锁时（先刷新再删锁）刷新。关闭期间 `close` 自己占用设备锁，被杀后残留的这种锁会在下次加锁时回收。也可以单独运行 `reap`。
- 不要用打包服务（mh-patch-mcp 的 `control_aluba_client`）代替自动启动：它拉起的是 aluba 自我验证循环，不能指定 workspace 和账号。
- **部署**（新电脑或重装后）：先把 skill 链接到位，再在管理员 PowerShell 运行 `client_launch.py install`（全机一次，与工作区无关，可重复执行；客户端目录变化或 skill 更新启动器后要重新运行，`doctor` 会提示启动器版本不一致），然后按 workspace-management.md 录入账号池。`doctor` 列出还缺什么；`uninstall` 删除计划任务。

## 找到并调用工具

- **先看实际工具定义，不要猜参数。**
- **Claude Code**：MCP 工具名形如 `mcp__mh-game-mcp__execute_code`，可能是延迟加载的，不在初始工具列表里。判断“未接入”之前，先用 ToolSearch 搜索 `execute_code` 和 `init_client` 并加载定义，搜不到才算未接入。
- **选工具**：
  - 状态、UI、NPC、移动、背包等，优先用专用工具：
    - UI：`get_ui_navigation` → `get_top_panel` → `get_panel_interactive_widgets`；改控件前先看 `get_ui_control_docs`，再 `set_ui_data`。
    - NPC：`goto_npc`／`click_npc` → `get_npc_chat` → `click_option`／`answer_question`。
    - 移动：`walk_to` 是异步的，用 `get_distance` 验证到达；`goto` 是跳转，不等于普通寻路。
  - 游戏指令用 `execute_command`；不确定指令时先用 `search_chat_cmd`。
  - **缺测试条件时先查指令库补齐**：门派、等级、技能、道具、锦衣栏、血量、战斗场景等不满足测试要求时，先用 `search_chat_cmd` 查现成的 GM 指令并执行补齐（例：切门派 `$at cs 门派号|人物等级|技能等级`，开锦衣栏 `$at jinyi/get_yigui`），查不到或执行后仍不满足才停下上报。不要因为“角色不对、没有道具”直接放弃，也不要走付费弹窗。
  - **测试账号的数据可以随意修改**：账号池里的都是测试账号，改门派、等级、技能、道具、货币等角色数据不需要另行确认，按测试需要直接改；只有 `$halt` 之类影响整个服务器或其他玩家的指令仍需授权。
  - 专用工具覆盖不了的探测、函数调用和 Mock，用 `execute_code`。
  - 客户端代码不要发给 MOS2 服务端工具。
- **`execute_code` 的写法**：传 `devid`、多行 `code` 字符串和 `need_loginfo: true`。先核对目标函数、参数和前置状态，按客户端的 Python 版本编写。封装成函数时把 import 放在函数内，最后一行用裸表达式取返回值。代码用分开的 globals／locals 执行，顶层定义的名字在函数里看不到：函数不能引用其他顶层函数或变量，需要共用的逻辑放进同一个外层函数，或作为参数传入。只返回精简数据；不要假设局部变量能跨调用保留，不要阻塞主线程，没有依据不要 reload。

## HTTP 保底脚本

MCP 工具没有接入时，使用本 skill 的两个保底脚本：

```text
python -X utf8 "<skill>/scripts/game-debugging/mcp_eval.py" "<UTF-8代码文件.py>" "<devid>"
python -X utf8 "<skill>/scripts/game-debugging/mcp_call.py" <工具名> < "<UTF-8参数.json>"
```

- `mcp_eval.py` 调用 `execute_code`；`mcp_call.py` 用于其他工具，如 `init_client`、`execute_command`、`get_devices_by_ip`。参数 JSON 示例：`{"devid":"<devid>","command":"$at ..."}`。
- 第二条命令是 Bash 语法（stdin 重定向）。其他 shell 用等价的 UTF-8 文件输入，避免手拼引号和美元符号。
- 脚本的握手不能代替 `init_client`。
- 脚本从普通 JSON 或 SSE 响应中取出与请求 id 对应的结果；返回 JSON-RPC error 或找不到结果时以非 0 退出，后者会打印原始响应。退出码 0 只说明取到了工具的 `result`，业务是否成功仍按「读取结果与处理失败」检查。
- 网络故障或执行结果不明时，不要换另一个通道重复执行。

服务入口是 `https://mh-game-mcp.eros.nie.netease.com/mcp`，配置连接时使用这个完整地址：
- Codex：`~/.codex/config.toml` 中的 `[mcp_servers.mh-game-mcp]`。
- Claude Code：`claude mcp add --transport http --scope user mh-game-mcp <入口>`，新会话生效。

## 读取结果与处理失败

- 先检查 MCP 或工具本身是否报错。成功时优先取 `structuredContent`，没有就解析 `content` 里的 JSON 文本。客户端结果在业务载荷的 `result` 中：`ret` 是返回值，`error` 是异常，`loginfo` 是打印输出。
- `error` 不为空时保留完整堆栈。`ret: null` 可能是正常返回；但整个响应为 null 或无法解析时不代表成功，要先检查实际响应，不要盲目重放。
- 超时、断线和部分异常可能发生在操作已经生效之后。先核对状态，确认未执行或可以安全重复后再重试。只针对明确的错误修正，通常最多自动修正 1–2 次。
- 优先使用工具返回中已带的 `client_event`。`get_client_event` 读取后会清空，不要反复读取；也不要让多个代理并行操作同一台设备或争抢事件。

## 收集客户端报错

`execute_code` 的 `error` 只包含这次调用当场抛出的异常。移动、点击 NPC、操作界面、服务端指令回包后的刷新，以及定时器和事件回调里的报错，都发生在之后的帧，不会出现在返回里；日志文件也不一定及时刷新。需要确认一段操作没有报错时，用报错收集模板 `scripts/game-debugging/error_watch.py`：

1. **开始**：操作前发送该文件全文，最后一行写 `error_watch_start()`。它会在客户端 `log.py` 的 `MHXY` logger 上挂一个内存 handler，收集 ERROR 级别的记录（含堆栈）。客户端把 stderr 转给 `log.error_by_hooker` 写进这个 logger（`log.py`），所以代码自己 `except: traceback.print_exc()` 打出的异常也能收到（PC 真机验证）。返回的 `stale` 不为空，说明上次的收集没有正常结束，其中的记录要单独说明，不能算在本次操作里。
2. **操作**：照常调用工具或 `execute_code`。
3. **结束**：操作完成后，再等 2～3 秒让延迟执行的代码跑完；然后发送该文件全文，最后一行写 `error_watch_finish()`。它返回这段时间的记录，并卸载 handler。开始之后无论操作是否成功，都要执行这一步。

- **判断**：逐条区分与本次操作有关的报错和无关的报错，无关的也要列出并说明理由。最多保留 50 条，`dropped` 大于 0 时说明报错过多，需要先处理。
- **收集不到的**：引擎层崩溃、不经过 Python logger 也不写 stderr 的错误（如 `except: pass`）、其他线程中的错误、收集结束之后才执行的回调里的错误。异常被吞掉后状态是否正确，要用断言覆盖。
- **使用范围**：Mock 与自测、覆盖率跑测（`coverage.md`）和改动执行检查（`exec-check.md`）都用这套方法，各文档只引用本节。

## 用例执行器

测试优先写成 JSON 用例文件，用 `scripts/game-debugging/case_runner.py` 一次跑完，不要逐步手动调用工具。适用于所有玩法，战斗也一样。设计和完整格式见 `specs/2026-11-05-case-runner.md`。

```text
python -X utf8 "<skill>/scripts/game-debugging/case_runner.py" run --root "<项目>" --devid "<devid>" [--no-init] [--settle 秒] <用例.json | spec.md> ...
python -X utf8 "<skill>/scripts/game-debugging/case_runner.py" search --root "<项目>" [--issue <工单号>] [--file <被测文件>]... [--changed] [关键词 ...]
```

**先找再写**：工作区的用例在一个制作或维护周期内一直保留（周期边界清理个人目录时才删），重新测试时复用，不重写。
1. 写用例前先查已有的：`search --issue <工单号>`、`--file <被测文件>` 或 `--changed`（与当前未提交改动的文件相关的），条件可以组合。结果 `workspace` 给出路径、归属字段、`last_status`、`last_passed`；`changed_since_pass` 为真表示通过后用例改过。`problems` 里是读不了或缺归属字段的用例文件，先修好。
2. 重新测试先跑命中的已有用例；有缺口时在原文件里补用例或在同目录加文件，不重写已有的。
3. 没有可复用的工作区用例，再按关键词 `search` 查模板（`<skill>/assets/cases/`：战斗普攻、技能出手 + 帧数据 + 录像、通用属性 + Mock、覆盖率一轮跑测；全部关键词命中名字、说明或关键词才算）；工作区用例和模板都没有命中时按技能名查导表，返回技能编号和战斗用例骨架。在模板或骨架上改，不要从头写。

**归属与归档**：工作区用例放在 `.mhxy-workspace/cases/<工单号或功能名>/*.json`（覆盖率用例放覆盖率任务目录，见 `coverage.md`）。每个用例写归属字段：`issue`（工单号字符串，没有写 `null`）、`spec`（相对项目根的 spec 路径，小改动没有写 `null`）、`targets`（测的文件、以 `/` 结尾的目录或模块名，不能留模板里的 `<被测文件或模块>`）、`keywords`（玩法、界面、现象等检索词）。缺字段或直接放在 `cases/` 下时执行器 blocked。每次运行后执行器把各用例的结果记进 `cases/runs.json`（上次状态、通过时间、报告路径），`search` 和会话开始的 `context`（`cases`：追踪工单的用例数、通过数、最近通过时间和文件）都读它。

**标准骨架**：每个用例按 清场 → 造局 → 执行 → 收集证据 → 恢复 组织。
- 清场：执行器每个用例开始时自动开局整理（`clean_ui`，见下），关掉签到等遮挡场景的窗口；其余前置状态（不在战斗中、目标界面没开等）用 `assert` 或 `wait_for` 确认。
- 造局：`gm` 指令、`mocks`、`exec` 构造数据。
- 执行：调用被测函数或操作（`exec`／`mcp`），异步结果用 `wait_for` 等到。
- 收集证据：`assert` 检查结果；需要改动执行检查时加 `exec_check`。被测代码自己 `except: traceback.print_exc()` 吞掉的异常会经 stderr 进报错收集，`except: pass` 之类收不到，吞掉后状态是否正确要用断言覆盖。
- 恢复：Mock 和报错收集由执行器在收尾自动处理；GM 造出的状态（如战斗）写在 `finally` 里（`$at kill` 后 `wait_for` `war_out`），步骤失败也会执行，下一轮不会因为还在战斗中而失败。

**格式要点**：
- `mocks`：`{"name", "patch": "模块.属性", "value": "表达式，可用 orig"}` 由执行器备份和还原，按属性来源还原：对象自己的写回原值，类上继承的删除覆盖，原本没有的删除，`sdata.*` 这类代理提供的值和类上数据描述符（sdata 的 `Property`）写回原值（安装后读回不是新值时报错，改用下一种）；注意 `sdata.xxx` 上的 Mock 只改代理对象，直接读 `xxx_sd` 模块的代码看不到；其他情况用 `{"name", "install", "restore"}`，`restore` 最后一行返回核对结果 `True`。
- `finally`（可选，步骤列表）：`steps` 结束后无论成败都执行，在还原 Mock 之前；报告单独列在 `finally`，失败写 `finally_failure` 并判用例失败。退战、关掉测试中打开的界面等清理写在这里。
- `clean_ui`（可选，默认 `true`）：开局整理，在开始报错收集前按清单关闭签到（含取消延迟弹出）、推送面板、NPC 对话框和游戏引导清场覆盖的 16 类界面（道具、属性、任务、日历、商城、精灵等）。结果在用例报告的 `clean_ui`：`closed` 关掉的、`visible` 整理后仍可见的单例窗口（含常驻 UI，用来发现新的遮挡窗口）、`errors` 失败项（只记 `unverified`）。被测内容就是这些界面、需要保留开局状态时写 `false`。清单外的弹窗不会关，遇到时在真机确认关闭方式后加进 `_case_clean_ui`。
- `steps` 每步一个类型：`exec`（可 `save_as`）、`gm`、`mcp`（工具名 + `args`，可 `save_as`）、`wait_for`（`expr` 或 `preset`，`timeout` 默认 30 秒）、`assert`（可 `message`）、`exec_check`（`cases` 为定义 `CASES` 的代码，`files` 可选，规则同 `exec-check.md`）。
- `ignore_errors`（可选，正则列表）：已确认与被测内容无关的客户端既有报错（如退出战斗时的 `NSRank 的size不对`），命中的报错移到 `ignored_errors`，不判失败。正则要具体，先确认无关再加，加了要在汇报里说明。
- 占位符：`{devid}`、`{root}`、`{vars.名字}`、`{args.名字}`；代码里 vars 以 `repr()` 代入。客户端代码写法同「找到并调用工具」的 `execute_code`。
- 等待预设（`case_runner.py` 的 `PRESETS`）：战斗 `war_in`、`war_out`、`war_turn`（`args.n`）、`war_idle`、`war_action`（`args.magic_id`、`args.n`：该技能已播完的出手次数，需要 `frames: true`）。缺少的判断先用 `expr` 写，跑通后作为候选原语上报（见「候选原语」），真机验证可靠后再加进预设表。
- `war_act`（战斗回合指令）：`{"role": {"act", "id", "target", "item"}, "pet": {...}, "wait": true, "timeout": 90}`，前置是 `war_idle`。人物 `act`：`attack`、`magic`（`id` 为法术编号）、`sp`（`id` 为特技编号）、`guard`、`protect`（必须写 `target`）、`item`（`item` 写道具名或造型编号）、`fabao`（`id` 为法宝造型编号）；召唤兽 `act`：`attack`、`magic`、`guard`、`protect`、`item`，不写 `pet` 时所有在场召唤兽防御。目标写 `e0`/`e1`（敌方按站位）、`f0`（其他友方）、`self`、`pet` 或 wid。一次调用发完所有指令并收起指令面板，默认等到下一回合可下指令或战斗结束，不用再干等回合超时。步骤记录附场面映射 `roster`（label、wid、名字、阵营、主人、站位、`sid`、血量百分比）。身外化身、奇袭召唤兽等额外单位不支持，遇到时步骤失败。
- `pump`（在真实战斗里注入技能表现，不经服务端结算，用于反复看技能表现）：前置是 `war_idle`。写 `{"perform": {"magic_id", "attacker", "victims", "hp_chg", "hits", "life", "status", "addons"}, "timeout": 15}`（只有 `magic_id` 必填，自动展开为出手、受击、分段、血条、Buff、行动结束），或 `{"events": [{"op", "data"}]}` 逐条写（`op`：`perform`、`attack`、`wstate`、`wstate_split`、`status`、`addon`、`action_end`）。单位写 `e0`/`self`/`pet` 或 wid。播完才进入下一步；超时判失败并记录队列，随后要 `$at kill`。技能较长时先用 GM 关回合倒计时，避免服务端回合协议插进来。可配合 `frames: true` 和 `war_action` 取帧数据。
- `setup`（用例字段，步骤前执行）：`school: [门派, 流派]`（已一致就跳过；不一致时必须写 `allow_destructive: true`，转门派会清空经脉）、`teji`（特技名）、`items`（背包已有就跳过）、`gm`（其他造局指令）。
- 证据（按需开，默认不做）：`record: true` 录整个用例的 mp4：执行器在本机用 ffmpeg 从游戏外录客户端窗口（30 帧，不经过客户端，锁屏或被遮挡时也能录；最小化的窗口先不抢焦点地恢复，录完再最小化回去），ffmpeg 依次取环境变量 `MHXY_FFMPEG`、`PATH`、POPO 自带的那份；客户端不在本机或本机没有可用的 ffmpeg 时，退回客户端自带录像并记入 `unverified`，报告 `media.video_source` 标明 `window` 还是 `engine`。客户端自带录像是逐帧截图且隔帧丢帧，只有约 13 帧，还会让帧数驱动的效果（如转场波纹）快一倍，判断表现时长以窗口录制为准，也不要在客户端代码里自己调 `C_app.start_record_screen`（设计见 `specs/2026-12-07-window-recording.md`）；`frames: true` 开帧采集（必须在用例开始时不在战斗中），收尾导出本场帧数据 JSON；`screenshot` 步骤（值为说明）截当前画面。文件在 `.mhxy-workspace/cases/reports/<运行编号>/`，路径写在用例报告的 `media` 里。录像和截图互相冲突，同一个用例只用一种：截图会让画面卡顿、闪烁，录像期间截图会把闪烁录进去。连续的表现（技能表现、受击、特效、回合流程）一律录像，不要用连续截图代替，也不要在录像的用例里加 `screenshot` 步骤或在客户端代码里自己调 `utils.screenshot`；只有几张图以内就能确定效果的才截图。主会话要看录像内容时，在本机用同一个 ffmpeg（`case_runner.find_ffmpeg()` 返回的路径，找不到就告诉用户，不要递归搜索磁盘）从 mp4 抽帧，不在客户端截图：先拼总览图（如 `-vf "fps=1,scale=240:-1,tile=8x5" -frames:v 1`），要细看某段再提高 `fps`。录像要整理成给策划、美术看的报告时，用 `showcase-report.md` 的模板。录像、帧数据拿不到只记入 `unverified`，不判失败。

**执行器负责**：校验全部用例（不合法时 blocked，不连接客户端）→ `init_client` 一次 → 每个用例自动开局整理、开始报错收集、记录监听基线、安装 Mock → 依次执行步骤，失败即停 → 执行 `finally` 步骤 → 等待 `settle`、逆序还原 Mock、核对监听、结束报错收集。报告在 stdout 和 `.mhxy-workspace/cases/reports/`，字段即 test 结果字段加 `results`（步骤明细，含用例来源）、`executed`（实际下发的调用，用于复现）和 `sources`（用例来源文件，处理报告据此拷贝用例）。步骤返回值序列化后超过 2000 字符时，完整内容另存为 `reports/<运行编号>/<用例>_step<序号>_<字段>.json`，报告里是 `{"clipped", "length", "file"}`，逐项核对时读 `file`。

**判读**：`status` 只是初判。逐条看 `errors`（区分有关和无关）、`unverified`（监听增加、执行检查未覆盖的行等）、`restoration`；`unknown` 时按「Mock 与验证」检查残留。用例文件本身写错时修正后重跑；业务缺陷带报告返回。

**留档**：工作区里的用例文件保留到周期结束。跨周期长期保存：有 spec 的功能，真机自检通过后主会话把用例 JSON 写进 spec 的「测试用例」一节（json 代码块，`spec` 字段指向该 spec），迭代时直接用 spec 路径重跑；能通用的提升为模板（见「候选原语」）。

**候选原语**：写用例时自己写的、可能复用的内容——等待条件表达式、新弹窗的关闭方式、造局步骤或整段用例、值得做成新步骤类型的操作——由测试执行者在 test 结果的 `candidates` 里上报，注明在真机上跑通的次数（格式见 `cli.md`「读取结果」）。执行者不改 skill；主会话汇总后经用户一次确认，再加进 `PRESETS`、`_case_clean_ui`、`assets/cases/` 模板或新步骤类型，并补单元测试。

## Mock 与验证

- 替换前保存原来的函数、属性、模块和监听状态。同步 Mock 用 `try/finally` 恢复：原先不存在的属性要删除，新增的监听要解除。跨调用或异步的 Mock，要明确保存位置、完成条件和恢复步骤，观察完成后再恢复；中断后检查残留，无法恢复时如实报告。
- 控件 ID、物品位置、NPC 序号都从当前状态获取。异步的移动、UI 操作和服务端指令，通过后续状态来验证。
- 沿 `get_parent()` 向上遍历控件（找顶层对话框、判断实际显隐等）时，必须同时设最大步数（如 32）和按 `get_instance()` 去重的已访问集合，遇到 `None`、实例为 0、已访问或超过步数就停止，并在返回值中标明停止原因。部分 UI 的父链在顶层会成环（已见于 HT 奇袭召唤兽面板），没有保护的遍历会死循环，可能导致客户端无响应。其他 `while` 循环同样要设上限。
- 判断操作是否报错，以「收集客户端报错」的结果为主，日志文件只作补充。日志在对应客户端（`pc_client_dir` 或 `ht_client_dir`）的 `Log/` 下，文件名带进程号（`log_<pid>.txt`、`errorlog_<pid>.txt`）。同机多开时，几个客户端共用这个目录，先用 `execute_code` 取 `os.getpid()` 确认是哪个文件，只看操作前后的内容。
- 交付时分别说明代码是否成功、客户端表现是否正确、服务端是否生效，并说明证据、未验证的范围和临时状态的恢复结果。用户明确要求保留的状态，按任务目标处理。

## 服务端指令

- 前缀：普通服 `$`，战斗服 `$%`，客户端 `$$`。服务端 `$call 文件->函数(...)` 中的 `$id` 是自己 uid 的占位符，不能改写成客户端 `$$call`。不要给已有前缀的指令重复拼接，也不要凭前缀猜执行权限。
- 指令回显在聊天的 254 频道（`RECV_SYSTEM_MSG`）。
- 改运行期变量（run_conf）：`$call 文件->wizcmd($id, "ls 变量")`／`"set 变量 值"`／`"reset_conf 变量"`。改之前记下原值和是否已被覆盖，测试结束恢复：原来是默认值就 `reset_conf`，原来有覆盖值就设回原值。update 不会清掉覆盖值，只有重启才恢复默认。

## 战斗测试

- 开始：`$at fightN <敌方单位数量>` 进入机器人测试战斗。结束：`$at kill`，不要用 `$halt`（可能导致崩溃）。
- `fightN` 造出的敌方机器人没有武器层等装备层。测造型分层（武器、锦衣等）的表现时，观察对象要包含主角或指定造型，不能只看敌方。
- 每回合人物和在场召唤兽都要下指令。`$at ka` 会让回合超时失效，只给人物下指令时服务端会一直等召唤兽；卡住时用 `$at ka 0` 解除，或给召唤兽下防御、攻击指令。
