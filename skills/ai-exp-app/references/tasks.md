# 一次性云端程序

已有命令优先：实验用 `run/batch`，历史清理用 `history/batch`。只有具名 CLI 未覆盖的云端下载、处理或其他操作才写程序，用 `task` 执行。编写这样的程序属于“使用”，无需读取工作台源码。CLI 复用当前工作空间的云端配置，但不启动本地后台服务。

## 选择等待方式

- **有可靠的 bg 完成通知和 agent 唤醒：** 无论长短，统一 `task run ... --background`，保存真实 `task_id`，立即由 bg 执行 `task wait TASK_ID --json`。有独立工作就继续；没有就结束当前回合等唤醒。依赖结果的下一步仍须等 wait 成功；[bg 用法](run-wait.md#pi-的后台唤醒)。
- **没有可靠唤醒：** 使用前台 `task run`；已提交的后台任务用前台 `task wait TASK_ID`。命令持续等待到结果取回，不重跑程序。

`--background` 仍会等待上传和云端接管确认，只是不等待程序完成。bg 登记失败时沿用原 ID 恢复等待，不重新提交任务。

`bg_run.command` 只放一条直接 CLI 调用，如 `ai-experiment task wait TASK_ID --json`；多个 task 各登记一个独立 bg。禁止用 `for`/`while` 串行等待，或通过 `| python`、`| jq`、后续 `echo` 丢失原始 JSON 和退出码。先保存原始输出，收到完成通知后再离线解析。多个平台实验可用一条 `run wait RUN_A RUN_B --json` 汇总等待，见 [等待参考](run-wait.md)。

**铁律：禁止 AI 自行 SSH 查询任务、循环调用状态命令，或用 sleep 等待。** 监控在云端；CLI 通过阻塞连接接收结果，只有连接真正中断时才内部退避重连。工具提前返回本地进程句柄时，使用工具的等待该进程功能，不另开云端查询。

```text
ai-experiment task run -c "import torch; print(torch.cuda.device_count())" --machine h100
ai-experiment task run --sh "df -h /srv/workspace" --machine gpu-a
ai-experiment task run process.py --output ./results
ai-experiment task run process.py --input settings.json --output ./results -- --limit 10
ai-experiment task run check.py --project P --put 'local file.py:/work/proj/module.py' --json
ai-experiment task run process.py --background
ai-experiment task wait TASK_ID --output ./results
ai-experiment task wait TASK_A TASK_B --json
ai-experiment task list --compact
```

短脚本可直接用 `-c/--code`（内联 Python）、`--sh`（内联 Bash）或 `script` 传 `-`（从 stdin 读入），无需先在本地落盘临时文件，内部走相同的 digest 与幂等校验。前台 `task run` 与 `task wait` 结束时默认在返回结果中附带 `log_tail`（`task.log` 末尾最多 2 KiB / 30 行，加 `--no-log-tail` 关闭），失败时无需再单独读日志即可看到报错原因。`task wait` 支持传入多个 ID 并发等待并按 `unknown(3) > failed(6) > all-succeeded(0)` 聚合退出码。保存提交时返回的 `task_id`。`TASK_ID` 是该真实值，不是脚本名或实验 ID。`--output` 是本地结果目录，默认存入当前工作空间数据目录的 `tasks/ID/results`，回执给出绝对路径；不能与云端 `--remote-dir` 混用。脚本参数放在 `--` 后；不要把多条 shell 命令拼成参数字符串。`--machine NAME` 可放在 `--` 之前的任意位置；若漏传 `--machine` 且该 ID 存在于其他已注册机器，CLI 会自动提示对应机器名。

## 程序输入和输出

支持非交互 Python、Shell 程序；其他类型须用 `--interpreter` 指定云端已有解释器，建议绝对路径。只有显式 `--project ID或唯一名称` 才选择已登记项目的 SSH 主机与 Python 环境；省略时仍用工作空间的云端 Python，不采用默认项目。优先级为显式 `--interpreter`、项目 `config.python`、可执行的项目 `.venv/bin/python`、工作空间云端 Python。显式解释器或 `config.python` 无效直接失败；含 `/` 的相对解释器路径以项目目录为基准，裸程序名从云端 PATH 查找。Shell 默认仍用 `bash`。不上传本地 master.env、不安装依赖、不申请 GPU；训练仍走实验命令。

`--project` 同时在启动解释器前应用项目环境，包括 `LD_LIBRARY_PATH`。同名变量的覆盖顺序为：云端继承环境 → `workbench.project.json` 的 `environment`（配置了 `config.integration` 时由其替代）→ 项目 `config.environment` → 重复的 `--env KEY=VALUE`。`config.environment: null` 表示无覆盖；变量值须为字符串，空字符串合法。未声明的库路径不会自动推断。`project schema P --json` 的顶层 `environment` 给出合并后的项目模板，原始 `config` 保留不变。

任务项目环境模板支持 `{project_dir}`（登记的项目目录）、`{run_dir}`（本任务目录）、`{python}`（本次解释器）。任务没有 GPU 分配、续跑和实验参数文件，含这些占位符的变量须用 `--env` 给出具体值；不支持 shell 的 `$VAR` 展开。`--env` 的值是字面量，不展开大括号，重复同名变量以最后一个为准；`AI_EXP_TASK_*` 保留给工具，禁止覆盖。环境随首次提交冻结，同 ID 重连不会重新解析项目或启动程序。

```text
ai-experiment task run check.py --project P --env 'LD_LIBRARY_PATH=/work/runtime/lib' --env 'MODE=check' --json
```

程序必须等待它启动的工作结束再退出，不要自行 `nohup`、`&` 或启动子进程后立即返回；云端以提交程序的退出作为任务完成依据。

`--input PATH` 可重复附带本地文件，按文件名与程序一起上传；它们是随任务清理的临时输入。只上传明确给出的文件，不上传整个目录；同名输入先在本地改为不冲突的名字。

`--put SRC:DEST` 可重复投放持久文件：`SRC` 是本地普通文件，不接受链接；`DEST` 是远端绝对完整文件名，不能含 `..` 或以 `/` 结尾，含空格时给整个参数加引号。自动创建父目录，原子替换已有普通文件；拒绝目标及父路径中的链接、目录目标和任务管理目录。覆盖保留目标的普通权限位，新文件采用源文件的普通权限位。

全部投放成功后才运行程序；多个文件不是事务，失败不回滚已成功项。同 ID 重连接回原任务，不再次投放；回执 `put` 数组包含 `path`、`sha256`、`status`（`pending/writing/done/failed`）。`writing` 不能当作未写入，失败时按逐项回执报告。任务清理不删除投放文件。

程序、`--input` 和 `--put` 文件合计最多 32 MiB；大数据应访问已存在的云端路径，或按用户要求在云端下载。`--put` 指定持久文件目标，`--remote-dir` 指定任务目录，后者仍只允许与 `--keep-remote` 一起使用。

运行环境提供：

| 变量 | 用法 |
|---|---|
| `AI_EXP_TASK_ID` | 当前任务唯一 ID |
| `AI_EXP_TASK_DIR` | 本任务专用云端工作目录 |
| `AI_EXP_TASK_OUTPUT` | 要回传的结果目录，程序把文件写到这里 |

程序的工作目录始终是本任务目录，`--project` 不改变它。Python 最小结果写法：

```python
import json, os
from pathlib import Path

output = Path(os.environ["AI_EXP_TASK_OUTPUT"])
(output / "result.json").write_text(json.dumps({"count": 3}), encoding="utf-8")
print("processed 3 items")
```

CLI 回传 `task.log` 和结果目录内的文件。日志不是结构化结果；后续需要读取的数值应写成 JSON/CSV 等文件。程序操作的其他云端路径不会自动下载或清理，例如下载到正式数据集目录的数据仍留在云端。

## 云端目录与清理

默认是一次性任务：在配置的 `$ROOT/.ai-exp-task-ID` 建立专用目录，禁止指定 `--remote-dir`。这里 `$ROOT` 是 `remote_tasks_root`，未配置则使用 `remote_root`，不是系统 `/`。

只有 `--keep-remote` 允许指定云端保存目录；目标目录必须尚不存在，CLI 自动递归创建缺失的父目录及 `outputs/`，无需先运行 mkdir 任务：

```text
ai-experiment task run process.py --keep-remote --remote-dir /work/saved-task --output ./results
```

一次性程序结束后清理临时输入，结果和日志在本地完整下载、校验并持久保存后才清理。断网、下载损坏或本地写入失败时保留尚未收妥的结果。后台任务也等到 `wait` 收妥后清理。云端保留小体积身份回执，防止重复执行；`--keep-remote` 保留完整任务目录。

## 找回、取消和失败

```text
ai-experiment task list
ai-experiment task show TASK_ID
ai-experiment task cancel TASK_ID --yes
```

`list/show` 只读本地回执，不访问云端；它们不能证明后台任务此刻仍在运行。`list` 按回执文件修改时间从晚到早排列，默认返回前 20 条，可用 `--limit N` 调整；`--json` 不改变排序，排序依据不是提交或结束时间。`--state succeeded`（或别名 `complete`）选成功回执，另支持 `running`、`failed`、`prepared` 等真实状态；`--since 2026-11-08` 按 created_at 筛选（日期为 UTC 零点，完整时间须带时区），先筛选再 limit，不改变排序。要结果就 `wait`，不要反复 `show` 等待。取消只针对该 ID 的任务，确认用户授权后用 `--yes`；取消后仍通过 `wait` 取回日志和结果。

CLI 会保存任务身份并自动处理连接中断。`--reconnect-timeout` 控制断线恢复预算，不是程序运行时限。恢复预算耗尽时保留原 ID，之后用 `task wait ID`；不得生成新 ID 重跑。手动指定 `--task-id ID` 只用于同一程序、文件和参数的幂等重试；不同内容复用 ID 会拒绝。

报告任务 ID、执行结果、输出路径及是否已清理。任务命令退出码：`0` 成功（后台仅表示已接管且尚无已知失败），`2` 输入错误，`3` 连接失败、云端请求失败或结果未取回，`6` 已返回云端执行失败（含启动前解释器、投放失败或程序非零退出，后台也适用），`130` 本地等待被中断但云端继续。`Cloud task error [CODE]` 表示云端返回的错误，`Connection error [TASK_CONNECTION]` 表示连接恢复失败；`[Errno 2]` 表示文件或目录不存在，不是 CLI 退出码，也不等于网络故障。程序非零退出、传输失败、执行状态不明都不能当作成功继续依赖它的步骤。只有文件完整校验后才确认取回；若云端结果已清理且本地文件缺失，应报告无法取回，不能通过重跑假装恢复。
