# 等待结果与后台唤醒

实验提交成功只表示已接收。后续步骤依赖训练结果时，用返回的真实 `run_id`：

```text
ai-experiment run wait RUN_ID --json
ai-experiment run wait RUN_A RUN_B RUN_C --json
```

命令在本地持续运行，覆盖排队、启动和训练，直到该次实验结束；不重新提交实验。新版代理上，一次多 ID 等待按远端来源共享 SSH 通道，各实验仍同时登记，并独立跟踪同一执行尝试、游标和终态。单个实验失败或状态不明不取消其余等待。不要拆成大量并行命令以免重新占满会话。不会自动同步历史、下载 checkpoint 或完整日志；需要时另用 `history`、`run log` 等命令。

单 ID 保留原 JSON 结构与恢复行为。多 ID 最多接受 100 个不同 ID，按首次出现顺序去重；结束后返回汇总 JSON：`runs[]` 按该顺序列出 `run_id/status/exit_code/success/wait_complete/wait_exit_code/receipt` 、`failure_reason` 和可选的 `error`。其中 `exit_code` 是云端实验退出码，`wait_exit_code` 是这一次本地等待的退出码，二者不能混用。顶层 `exit_code` 是聚合退出码；`complete` 表示所有结果均已确认，已确认的实验失败也算确认完成；`counts` 包含 `total/succeeded/failed/unknown/interrupted/pending`（进行中的汇总含 pending，最终为 0）。`receipt` 指向汇总回执，`reconnect_budget` 给出 `limit_seconds/consumed_seconds/remaining_seconds`。不要通过 shell 循环拼接结果，也不要把前一个完成当成整批完成。

只有 `completed` 且程序退出码为 `0` 才算成功；失败、停止或暂停不能当作成功继续下一步。无法可靠取得退出结果的外部进程不支持此等待。

以下退出码专用于 `run wait`；读取文件的 `run results` 语义见 [results.md](results.md)。

| CLI 退出码 | 含义 |
|---|---|
| `0` | 所有实验都已确认成功完成 |
| `6` | 至少一个实验失败、停止或暂停，且没有状态不明的实验 |
| `3` | 至少一个实验连接失败、状态不明或云端请求失败；优先于 6，不等于所有实验失败 |
| `2` | 命令输入错误 |
| `130` | 本地等待被中断；云端实验继续 |

等待和断线恢复默认无总时限，可以显式传 `--reconnect-timeout unlimited`。单次握手仍有超时；掉线后 CLI 退避连接回同一实验和执行尝试，不重新提交。只有显式使用秒数时才设恢复预算；多 ID 共享该墙钟预算，覆盖首次绑定、重连和退避，重叠只计一次，全部通道均已连接时暂停计费。有限预算耗尽才会将未恢复项标为状态不明；健康通道继续。多 ID 的回执中，预算及剩余上限为 null 表示不限。停止本地等待不会停止实验。

返回的 `receipt` 是本地回执路径，可离线重读。一次等待完成后，再调用 `run wait` 会绑定当时的当前或下一次尝试；只想重看旧结果时读取回执，不重新等待。

Ctrl-C 返回退出码 130 和已取得的部分结果，保留逐 run 与汇总回执；强制 kill 不保证来得及输出最终 JSON，只保证此前已经持久保存的回执可读。不要用“bg 被停止”推断实验失败或云端已停止。

**不要自行 SSH 查询、循环调用状态命令或 sleep 等待。** 普通工具提前返回本地进程句柄时，继续等待该进程；不要再启动另一个状态查询。

## 按 agent 能力选择等待方式

有可靠的后台完成通知和 agent 唤醒时，所有长短 task/run 统一采用“提交 → 保存真实 ID → 立即登记 bg 等待”，不按时长或是否有独立工作分支：

| 类型 | 提交命令 | 交给 bg 的命令 |
|---|---|---|
| 一次性程序 | `task run ... --background` | `task wait TASK_ID --json` |
| 平台实验 | `run start ...` / `run queue ...` | `run wait RUN_ID... --json` |

表中命令均以 `ai-experiment` 开头。提交仍需等待上传、校验和云端确认；提交成功不等于执行成功。短 task 会多一次连接和通知开销，但采用同一流程。bg 登记失败时沿用原 ID 恢复等待，不重新提交云端工作。

没有可靠唤醒能力时，task 使用前台 `task run` 或 `task wait`，实验提交后使用前台 `run wait`。wait 在本地持续运行；具备 bg 时只是把这个本地进程交给 bg 管理，云端监测机制不变。

## 各 Agent 宿主的后台唤醒映射

| 宿主环境 | 后台登记方式 | 注意事项 |
|---|---|---|
| **Antigravity** | 使用命令工具以较短同步等待时间（如 `WaitMsBeforeAsync: 500`）直接运行 `ai-experiment [--machine NAME] run wait RUN_ID... --json` | 任务自动转入后台并在进程退出时唤醒当前会话；禁止轮询状态或启动 `sleep` |
| **Codex** | `codex-bg start --notify-terminal --thread "$CODEX_THREAD_ID" ... -- ai-experiment ...` | 仅适用于原生 Codex 会话 ID |
| **Pi** | 调用 `bg_run` 工具（`isAgent: false`）执行单条 `ai-experiment ...` | 禁止套 shell 循环或解析管道 |

## Codex 子会话的终态通知

在有真实原生 Codex 会话 ID 的子任务中，用本机 `codex-bg` 的终态模式；正常结束和异常退出都把结果排入拥有该任务的会话。分别登记需要独立通知的实验，不重复登记已经有等待器的同一个 ID：

```sh
codex-bg start --notify-terminal --thread "$CODEX_THREAD_ID" --name wait-my-run --log /tmp/wait-my-run.json -- ai-experiment --machine gpu-a run wait RUN_ID --json
```

后台云程序使用相同包装，命令换成 `ai-experiment --machine gpu-a task wait TASK_ID --json`。回调后核对终态回执；本地等待进程退出、连接中断或退出码 3 不代表云端任务已结束。只在核实云端成功、失败或确实需要处理的阻碍时报告，不做模型轮询。该队列只接受原生 Codex 会话，不适用于 Dot 聊天 ID；Dot 工作线程使用其自己的完成事件或一次有界的核验兜底，不能把本地队列接受当成 Dot 私聊送达。

## Pi 的后台唤醒

让 Pi agent 调用 **`bg_run` 工具**，直接运行等待命令，无需 `task` 脚本包装：

```json
{
  "name": "等待实验结果",
  "command": "ai-experiment run wait RUN_A RUN_B RUN_C --json",
  "isAgent": false
}
```

将示例 ID 换成真实实验 ID。需要整批结束后统一行动，用一个多 ID `run wait`，bg 完成通知只在整条命令结束时触发。需要每个实验完成就单独唤醒，登记多个独立 bg，每个只执行一条 `run wait RUN_ID --json`。这两种方式都会及时建立所有云端绑定；不要对同一 run 同时登记两种等待。

**`bg_run.command` 必须是一条直接 CLI 调用。** 不套 `for`/`while` 循环，不接 `| python`、`| jq` 等解析管道，也不追加 `echo` 或其他命令覆盖退出码。串行循环会让后面的 run 在前一个结束前根本没有登记；管道可能吞掉原始 JSON、掩盖 CLI 退出码，bg 被终止后难以恢复判断。先完整保留 CLI 原始输出，完成通知后再离线解析输出或回执。

对于 task，`command` 使用 `ai-experiment task wait TASK_ID --json`，不能混用两种 wait；多个 task 分别登记独立 bg。若 Pi 的 PATH 没有 CLI，使用 `local-install.md` 中的绝对入口。`bg_run` 默认 `notifyOnCompletion:true`、`triggerOnCompletion:true`；不传 `timeoutSeconds` 即无等待时限。不要关闭通知或唤醒，也不要给长实验随意设置短超时。

启动后继续独立工作；没有独立工作就结束当前回合，让完成通知唤醒 agent。收到 `<background-task-notification>` 后，按需一次 `bg_logs` 读取最终 JSON，确认结果后才执行依赖它的下一步；不要轮询 `bg_status` 或 `bg_logs`。`bg` 自己的 `failed/killed` 也可能只是本地等待失败或被结束，须结合 CLI 退出码和结果判断。

用户输入的 **`/bg` 命令默认仅界面通知，不自动唤醒 agent**；自动续接用上面的 `bg_run`。Pi 退出或本地等待被结束不代表实验已停止，重新等待原实验即可。
