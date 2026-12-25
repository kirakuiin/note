# Codex 委派

开发流程中的调查、review 和真机自检交给 Codex 执行，主会话只下达任务、判断结果。Claude 主会话用脚本调起 Codex CLI，Codex 主会话用原生子代理；两者共用任务模板和结果格式。

## 共用

### 何时委派

| 类型 | 用在 | 权限 |
| --- | --- | --- |
| investigate | 讨论需求时读代码、还原执行路径、确认影响范围 | 只读，可开放列出的只读 MCP 工具 |
| review | 第 4 步 Codex review，见 [code-review.md](code-review.md) | 只读，不接入 MCP |
| test | 第 5 步真机自检，默认做改动执行检查（[exec-check.md](exec-check.md)）；客户端操作、Mock 和恢复按 [game-debugging.md](game-debugging.md) | 只写 `.mhxy-workspace/` 内的测试目录，只开放列出的 MCP 工具；命令可以联网 |
| build | 交互稿流程里写需求文档、做界面、写代码，任务由 `ux_flow.py task` 生成，见 [ux-flow.md](ux-flow.md) | 只写任务的 `write_dirs`；可接入 `neox-editor` |

- 受委派方是执行者：不得派生、调用或者请求新的子代理，不与用户核对需求；需要用户判断的事项写进结果返回。
- 项目 AGENTS.md 受管区段中的「会话开始」「开发流程」「按需读取」是主会话规则，执行者不执行，只遵守「项目约定」「边界」和任务给的 references。
- 委派不增加授权。覆盖率任务仍按 `coverage.md` 的确认要求，破坏性 GM 指令要在任务里预先授权。

### 任务内容

任务文件是 UTF-8 JSON，不放密码、令牌或认证头。所有类型都有：

- `instructions`（必填）：要做什么、判断标准和停止条件。
- `references`（可选）：额外要读的文件的绝对路径。默认已包含项目 `AGENTS.md`；review 另有 `code-review.md`、`engineering-principles.md`；test 另有本文件、`game-debugging.md`、`exec-check.md`。

**investigate**：写清问题和已知线索，需要的话限定范围（模块、分支）。可选 `mcp_tools` 按服务列出要用的只读工具，只允许 `codeviewer-mcp`、`expert_knowledge`，例如 `{"codeviewer-mcp": ["get_commit_info_by_rid"]}`。查找已有功能的原 spec 时，写明要改的代码文件和工单号，要求按 engineering-principles.md「迭代已有功能」的查找顺序返回候选 spec 及依据。

**review**：信息和续接方式见 [code-review.md](code-review.md)「委派与审查信息」。

**test**：另有以下字段。

```json
{
  "devid": "已选定的设备ID",
  "instructions": "目标代码、用例与断言、Mock 方案、已授权的 GM 指令、停止条件和恢复步骤",
  "mcp_tools": {"mh-game-mcp": ["init_client", "execute_code", "get_game_status"]},
  "write_dirs": ["<项目>/.mhxy-workspace/cases"]
}
```

- **设备**由主会话按 game-debugging.md「选择设备」自动确定。一个 test 任务只对应一台设备；PC 和互通都要测时分成两个任务。
- **先查已有用例**：委派前主会话先 `case_runner.py search`，在 `instructions` 里列出命中的用例文件（和 spec）路径，要求先跑这些，有缺口再补，不重写；没有命中时写明“没有已有用例”。新用例按 game-debugging.md「用例执行器」写归属字段和存放。
- **`instructions` 按顺序写步骤**，先执行、后调查：有已有用例时第一步就是完整命令；写明用用例执行器一次跑完、“不做什么”和跑完就返回的条件。不夹带需要读代码才能回答的调查题：先在主会话或单独的 investigate 任务里查清，查不清就写进 `unverified`。
- **测试条件不满足时**，写“先用 `search_chat_cmd` 查指令补齐，查不到再停下返回”，不要写成“停下、不要改号或改门派”。改门派、技能、道具这类指令视为已授权，不必逐条列。
- **`mcp_tools`** 只列执行者排查时实际要直接调用的工具，不照抄示例（用例执行器不经过它）；可能要造测试条件的，默认带上 `search_chat_cmd`。
- **`write_dirs`** 必须是 `.mhxy-workspace/` 内的子目录。执行者可写测试和 Mock 脚本，不改业务源码，不写 `tracking.json`（覆盖率登记由主会话做，见 [coverage.md](coverage.md)「跑测流程」第 2 步）；发现业务缺陷、需要改变测试目标或 Mock 方案、状态不明或无法恢复时停止并返回证据。

### 读取结果

| 类型 | 结果字段 |
| --- | --- |
| investigate | `conclusion`；`evidence`，每条“文件:行号 —— 说明”；`uncertainties`，未确认的事项和最快的验证方法 |
| review | `summary`；`items`，每条有 `level`（必须修改／建议修改／疑问）、`location`（文件:行号）、`problem`、`basis`、`suggestion`。脚本另给 `formatted` 和 `must_fix` 条数 |
| test | `status`（passed／failed／blocked）、`cases`、`errors`、`unverified`、`restoration`（restored／unknown／not_needed）、`executed`（复现清单：实际执行的命令、GM 指令；用了执行器时写用例文件和报告路径）、`candidates`（候选原语，没有时为空列表；每条 `kind`：`preset` 等待条件／`clean_ui` 弹窗关闭方式／`template` 造局或整段用例／`step` 新步骤类型，`content` 表达式或代码，`runs` 真机跑通次数（整数），`note` 用途、适用范围和报告路径） |
| build | `status`（done／blocked）、`summary`、`files`、`checks`、`unverified`、`questions` |

- 只看结果内容下结论。退出码为 0、任务 `completed` 都不等于调查正确、审查通过或测试通过；没有完整结果、模型或工具失败都不算通过。
- 结果是证据，不是结论：主会话逐条核对后再采纳，review 意见的处理见 code-review.md。
- `state.json` 有 `repaired_quotes` 时，脚本补过引号，采纳前对照 `raw_result` 的原文核对。`error` 为“CLI 回合失败：<上游信息>”是上游报错，按该信息处理后再重跑。
- `candidates` 不当场加进 skill：Claude 主会话在提交后整理记忆时列给用户确认（session.md「经验沉淀」），Codex 主会话在交付时列出，无人值守会话写进结果文件（unattended.md「结果文件」）；用户同意的再按 game-debugging.md「候选原语」处理。

### 设备锁

- 同一设备同时只允许一个测试执行者，跨工作区也一样。test 任务启动时自动加锁，任务结束后锁仍保留。
- 任务结束（包括取消、超时）后，主会话核对并恢复 Mock、监听器、追踪器和报错收集器，再执行 `release --restored`；杀进程不等于恢复了客户端，中断留下的状态默认未知。
- `release` 发现进程还在运行时会拒绝并保留锁。`status` 给出 `orphan_cli_pid` 时 `cancel` 已无效：确认是该任务的 Codex 进程后手动结束其进程树，再核对恢复并 release。
- 测试期间主会话可以做独立工作，但不改被测文件、不操作该设备。
- 释放锁不关客户端，同一流程的下一轮继续用；什么时候关见 game-debugging.md「自动启动客户端」。

## Claude 主会话

```text
python -X utf8 "<skill>/scripts/codex_cli.py" start --root "<项目>" --kind <investigate|review|test|build> --task-file "<任务.json>" [--resume "<上一轮 review 任务目录>"] [--model <模型>] [--effort <强度>]
python -X utf8 "<skill>/scripts/codex_cli.py" wait --job "<任务目录>" --timeout 3600
python -X utf8 "<skill>/scripts/codex_cli.py" <status|cancel> --job "<任务目录>"
python -X utf8 "<skill>/scripts/codex_cli.py" release --job "<任务目录>" --restored
```

- `start` 立即返回任务目录。随后用 Bash 工具的 `run_in_background` 运行 `wait`，主会话继续其他工作；`wait` 到时仍未结束就再运行一次。
- **模型**：review 默认 `gpt-6.3-astra` + `medium`（用户 2026-12-17 指定），investigate、test 默认 `gemini-4-neon` + `high`（用户 2026-12-22 指定）。需要深挖时可指定 `--model deepseek-flash --effort max`；不用 `gemini-4-carbon`（上游不稳定、慢数倍）；Claude 系列受公司高价模型额度限制，未验证。填错时脚本会列出可选项；续接不指定时沿用上一轮的。
- 连续 600 秒没有任何输出时标记 `timed_out`；没有总时长上限，也不自动重跑。

## Codex 主会话

不用 `start`，直接派生原生子代理：investigate → `investigator`，review → `reviewer`，test → `verifier`。

- 每次派生都传 `fork_turns = "none"`，不继承主会话历史。模型和推理强度由角色配置决定，不在任务里指定。
- 任务说明按「共用」的模板写，开头写明“你是受委派的执行者，不得派生、调用或者请求新的子代理”和 AGENTS.md 中哪些规则不执行，并要求按「读取结果」中对应类型的字段返回（test 包括 `candidates`，没有给空列表）。
- review 第 2 轮起把新信息发给同一个 reviewer，不另起新的。
- 真机自检共用同一把全机设备锁。派生 verifier 前加锁，报设备已被占用时不要派生；verifier 结束、主会话核对并恢复客户端后释放。`lock` 建的任务不能 `wait`／`cancel`：

  ```text
  python -X utf8 "<skill>/scripts/codex_cli.py" lock --root "<项目>" --devid "<设备ID>"
  python -X utf8 "<skill>/scripts/codex_cli.py" release --job "<lock 返回的 job>" --restored
  ```
