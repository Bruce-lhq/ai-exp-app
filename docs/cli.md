# CLI 使用说明

CLI、桌面和网页使用同一份工作空间、API 与本地缓存。命令需要服务时会启动或复用自己的 localhost 后台；不要求打开浏览器或桌面窗口。默认路径和隔离方式见 [运行时配置](runtime-configuration.md)。

`task` 与 `run wait` 命令复用工作空间的云端配置，使用短生命周期客户端，不启动本地后台服务。监测在云端，等待通过阻塞连接完成，不经过本地实验监控轮询。

开发版已将参数组、实验配置、监控、历史管理、曲线与表格等业务操作对应为具名命令，见 [完整功能对应表](cli-coverage.md)。统一的 [ai-exp-app skill](../skills/ai-exp-app/SKILL.md) 会按任务选择“使用”或“开发”分支。用户可用自然语言交代任务，以下命令由 Agent 执行。

## Agent 常用入口（开发版）

```bash
ai-experiment project list --compact
ai-experiment preset list PROJECT_ID --compact
ai-experiment run validate PROJECT_ID --preset baseline --gpu-count 1
ai-experiment run queue PROJECT_ID --preset baseline --gpu-count 1 --request-id UNIQUE_ID
ai-experiment run request UNIQUE_ID
ai-experiment run wait RUN_ID --json
ai-experiment run wait RUN_A RUN_B RUN_C --json
ai-experiment monitor snapshot --json
ai-experiment run log RUN_ID --tail --limit 4096 --json
ai-experiment run results RUN_ID --json --output results-snapshot.json
ai-experiment run results RUN_ID --task copa --json
ai-experiment run results RUN_A RUN_B RUN_C --json --output batch-results.json
ai-experiment history list --compact --search NAME --limit 10
ai-experiment history show HISTORY_ID
ai-experiment history metrics HISTORY_ID --summary
ai-experiment history sync HISTORY_ID
ai-experiment history delete HISTORY_ID --scope local --dry-run
```

项目、参数组、运行、历史列表支持 `--compact`、`--search`、`--limit`；运行/历史列表还可按状态筛选。先用短列表找 ID，再读取目标详情，避免把全部参数和文件清单送入 Agent 上下文。`history metrics --summary` 仅返回指标信息和样本总数，细节通过 `--metric`、`--limit` 读取。

`run list/show` 包括 compact 模式均提供 `run_id`，保留 `id` 别名。`run show --json` 的 `training` 提供精确 tokens、目标、step、训练 loss/ppl、ETA、tokens_per_s 和当前 attempt 的 val_count；缺失或不可靠为 null，终态 ETA 为 null，仍属于本地缓存。

`run results RUN_ID --json` 一次读取项目 results.json、metrics.jsonl 最近 50 行（最多 256 KiB）及 run.json。`--task NAME` 只选择 results.json.tasks 中的精确键，保留嵌套结构；`--raw` 返回原文 text，与 task 互斥。每项报告 status、size_bytes、returned_bytes、offset_bytes、truncated 和 sha256；哈希覆盖筛选/解析前读取的原始字节，metrics 只覆盖尾部而非全文件。检查 missing/error 与 changed_during_read；JSON 单文件上限 8 MiB。多个 ID 按主机合并为一次云端批量读取（最多 100 个不同 ID，每主机响应限 32 MiB），返回按输入顺序排列的 items、请求级 complete/error_count；单 ID 保持原结构。缺文件或 task 键返回 status:missing（reason 区分 file_missing/task_missing），退出 0；未知 run ID 退出 2，连接/请求失败退出 3，批量局部成功保留。文件 status:error 仍须调用者检查。保存 --output 后可反复离线分析，详情见 [结果读取](../skills/ai-exp-app/references/results.md)。

CLI 在提交前将请求 ID 打印到 stderr，并在成功结果中返回。连接中断后先用 `run request ID` 查询；重试同一提交使用相同 ID、参数、名称和代码版本，避免重复训练。`run validate` 的校验错误返回非零退出码。`run show/list` 使用本地快照，`monitor refresh` 显式尝试更新；不能将旧缓存当作当前远端状态。

完整监控概况用 `monitor snapshot --json` 主动刷新，或 `monitor snapshot --cached --json` 读取快照。返回连接、GPU、实验、队列、采集错误和近期失败，并提供 `snapshot_at`、`checked_at`、`age_seconds`、`stale`、`complete`；缓存超过 30 秒标记 stale。`collected_at` 与 `snapshot_at` 同为最近完整采集时间，`checked_at` 是最近尝试时间（均为 epoch 秒）；`error_count=len(errors)`。`runs[]` 统一提供 `run_id/display_name/progress/eta_seconds/training`，旧 `id/name/remaining_seconds` 保留，training 与 run show 使用同一计算；部分失败不更新完整采集时间。断线或局部采集失败仍返回 JSON，退出码为 3；已知实验失败记录本身不代表采集失败。

`history sync ID...` 只刷新指定记录，不给 ID 仍刷新全部。`history export ID... --output PATH` 支持多选 ZIP。`history delete --dry-run` 预览路径与大小，不删除文件；`archive/remove` 仅整理记录。具体配置、队列编辑、图表模板和跨设备同步示例见 [按任务查阅的操作参考](../skills/ai-exp-app/references/commands.md)。复杂参数用 JSON 文件或 `--file -` 标准输入传递，无须拼接 curl/SSH 命令。

跨 run 续跑需要补齐前段曲线时，执行 `history attach-metrics SOURCE TARGET --request-id ID`。它核对源已结束、目标真实续接位置及 checkpoint 一致性，将旧指标复制为目标自有的不可变前缀；监控、历史图表、列表与导出均读取完整轨迹，当前训练文件不改写。相同来源重试不会重复追加。时间轴为各段进程运行耗时之和，不计停机等待。确认同步及曲线完整后，再按原有删除预览流程清理旧实验。

## 等待实验完成

提交返回的 `run_id` 可直接用于 `run wait RUN_ID... --json`。多 ID 立即并发建立各自的云端绑定，不串行等待；任一失败或状态不明不影响其余继续等待。最多 100 个不同 ID，按首次出现顺序去重。单 ID 保留原 JSON，多 ID 返回按输入顺序排列的 `runs[]`，包含每个 run 的状态、实验 `exit_code`、本地 `wait_exit_code`、失败原因与逐项回执；顶层有聚合 `exit_code`、`complete`、`counts` 与汇总 `receipt`。`complete` 表示全部结果均已确认，不等同于全部成功。不会自动同步历史或下载 checkpoint。

只有所有实验都 `completed` 且实验退出码为 `0` 时，CLI 才返回 `0`；有任一失败、停止或暂停返回 `6`；有任一连接失败或状态不明返回 `3`，优先级为 `3 > 6 > 0`。不能可靠判断退出结果的外部进程不支持。输入错误仍为 `2`。Ctrl-C 返回 `130` 和部分结果并保留回执，不会停止云端实验；强制 kill 不保证输出最终 JSON，需读取已持久保存的回执。

每个 run 使用一条阻塞通道，由云端监测；断线内部重连接回同一执行尝试，不重新提交。等待与断线恢复默认均无总时限；`--reconnect-timeout unlimited` 可显式指定。单次握手仍会超时，断线后退避重连同一 ID，不重新提交。可选 `--reconnect-timeout 180` 将连接恢复限制为 180 秒；多 ID 共享预算，重叠区间只计一次，全部通道已 accepted 后暂停计费。预算耗尽仅使未连接/恢复项状态不明，已连接项继续等。多 ID JSON 的 `reconnect_budget` 用 null 表示无上限或无剩余上限。AI 不自行 SSH 查询、轮询状态或 sleep。

需要 Pi 唤醒时，`bg_run.command` 必须是一条直接 CLI 调用。整批完成后统一行动用 `ai-experiment run wait ID1 ID2 --json`；逐个完成就行动则登记多个独立、单行 bg。禁止 `for/while` 循环、`| python`/`| jq` 解析管道或追加 `echo` 隐藏原始 JSON/退出码；收到通知后再离线解析。设 `isAgent:false`，保留默认通知和唤醒，不传 timeout 即无时限。`/bg` 命令默认只通知界面，不会自动唤醒。完整用法见 [实验等待与 Pi 后台参考](../skills/ai-exp-app/references/run-wait.md)。

## 参数组批量实验与批量清理（开发版）

在参数组基础上用 `--set` 覆盖几个字段，不会修改原组；单个实验用 `run queue P --preset baseline --set seed=1`。批量用矩阵或案例文件先生成计划：

```bash
ai-experiment batch plan PROJECT_ID --preset baseline --matrix grid.json --output plan.json
ai-experiment batch submit --file plan.json --output receipt.json
ai-experiment batch status --file plan.json
ai-experiment batch select --tag obsolete --status failed --output selection.json
ai-experiment batch delete --file selection.json --scope local --dry-run --output deletion.json
ai-experiment batch delete --file deletion.json --yes --output deleted.json
```

例如 `grid.json` 为 `{"learning_rate":[0.001,0.0003],"seed":[0,1,2]}`，产生 6 个任务，默认排队；参数名取自项目 schema。固定任务计划保留完整参数与请求 ID，断线重试不重新读取参数组。提交前校验整批，执行中错误返回已完成、结果未知和未执行项，并以非零退出码结束。

清理支持按名字、状态、项目、标签、来源、参数值筛选，或明确给定 ID。删除执行消费保存的预览令牌，不重新匹配筛选条件或刷新目标。预览过期、来源变化、截断选择会拒绝执行；批量操作不保证全有全无。只整理列表可用 `batch archive/remove/restore --file selection.json`。完整文件格式与规则见 [批量操作参考](../skills/ai-exp-app/references/batch.md)。

## 云端文件元数据搜索（开发版）

先明确目录范围建立索引，之后在本地按文件名、路径、类型、大小和修改时间查询。多个 root 取并集，再减去 exclude；扫描默认递归，不沿目录符号链接继续扫描，不读取文件内容。

默认会扫描隐藏目录、`.venv` 和 `__pycache__`。查实验产物时建议排除已知的虚拟环境和 Python 字节码缓存，例如 `--exclude /work/projects/demo/.venv`；参数接受云端绝对路径并排除整棵子树，不支持 `.venv` 目录名规则或 `*/.venv` 通配。不同项目需分别给路径；查数据集缓存时保留目标缓存目录。已有索引可在 find 时追加 exclude 离线降噪，无需重扫。

```bash
ai-experiment files index --root /work/projects --root /work/runs --exclude /work/runs/cache --json
ai-experiment files find --root /work/runs --exclude /work/runs/cache --name '*checkpoint*' --type file --json
ai-experiment files find --index SNAPSHOT_ID --path '*/outputs/*.json' --limit 100 --offset 0 --json
ai-experiment files find --root /work/runs --exclude /work/runs/cache --min-size 1048576 --modified-after 2026-11-07T00:00:00+08:00 --json
ai-experiment files find --root /work/runs --exclude /work/runs/cache --name '*checkpoint*' --refresh --json
```

`find` 默认不连接云端，只使用已完整回传的索引；无索引时提示先 index，不自动全盘扫描。默认选择同一云端连接下最新且扫描范围覆盖查询范围的一份索引，不拼接多份；不传 root 时使用最新索引的原范围，`--index` 可以单独指定并固定选择。`--refresh` 要求显式 root，不能与 index 同用，前台扫描和导入完成后再搜索。需要先做其他独立工作时用 `files index --root /work/runs --background`，之后 `files wait TASK_ID` 接回并导入，AI 不自行 SSH 查询或 sleep。首次扫描和刷新耗时取决于目录规模与连接，不能保证秒级完成。

新建/刷新索引默认跳过 `.venv`、`__pycache__`、`.git`、`node_modules` 目录，实际路径列入 `internal_excludes`；`--include-all` 取消这些默认排除，显式 `--exclude` 仍优先。旧索引保留原扫描范围，需重建才应用新默认值。

结果按精确路径升序，默认 limit 为 100；可用 `--limit N` 和 `--offset N` 分页。limit 只影响展示，本地保留全部已索引元数据。大小参数为非负整数 bytes；时间建议使用带时区的完整 ISO 8601，单独日期按 UTC 零点解释。输出包含 `items`、`total`、`truncated`、`scope`、`coverage_complete`、`errors` 及索引身份和时间。查询范围超出覆盖区域会报错，需重建或扩大索引；覆盖不全或扫描错误不能解读为文件不存在。索引也不保证文件此刻仍存在或未变化。完整说明见 [文件检索参考](../skills/ai-exp-app/references/files.md)。

`total` 是当前索引与筛选条件下的匹配总数，不受 limit/offset 影响；`truncated:true` 表示当前页之后仍有结果。分页时固定 snapshot ID 和筛选条件。`items` 记录使用 `size_bytes`（整数字节数）和 `modified_at`（Unix epoch 秒，可含小数），没有 `size` / `mtime` 字段；另有 `modified_iso`（UTC ISO 8601）；modified_at 仍是秒而非毫秒。目录的 size_bytes 不是子树总大小，按文件大小筛选时加 `--type file`。

## 一次性云端程序（开发版）

已有命令未覆盖的云端操作使用 `task`。有可靠 bg 完成通知与 agent 唤醒时，无论长短都后台提交，然后立即以单条 CLI 登记 `task wait`；下一步依赖结果仍须等 wait 完成。没有可靠唤醒时用默认前台模式，命令阻塞到完成并取回结果。后台提交经云端确认接管后本地命令退出，通过原 ID 接回等待：

```bash
ai-experiment task run process.py --output ./results
ai-experiment task run process.py --input settings.json --output ./results -- --limit 10
ai-experiment task run check.py --project P --put 'local file.py:/work/proj/module.py' --json
ai-experiment task run process.py --background
ai-experiment task wait TASK_ID --output ./results
ai-experiment task run process.py --keep-remote --remote-dir /work/saved-task --output ./results
ai-experiment task list
ai-experiment task show TASK_ID
ai-experiment task cancel TASK_ID --yes
```

云端监控进程等待程序退出，通过同一阻塞连接回传结果；本地不定时查询任务。连接中断由 CLI 内部退避后接回原任务，`wait` 不重新执行。Agent 不应自行 SSH 查询、循环检查状态或 sleep。`list/show` 只读本地回执，不连接云端，也不证明当前云端状态。`list` 按回执文件修改时间从晚到早排列，默认返回前 20 条，可用 `--limit N` 调整；`--json` 不改变排序，排序依据不是提交或结束时间。`--state succeeded` 或 `complete` 筛选成功，另支持 running/failed 等状态；`--since` 按创建时间筛选，日期为 UTC 零点或完整带时区时间，先筛选再 limit。中断本地等待不会停止云端程序，停止用 `cancel`。

`--input PATH` 可重复附带临时文件，按文件名上传；脚本参数在 `--` 之后。只有显式 `--project ID或唯一名称` 才选择已登记项目的 SSH 主机与 Python 环境；省略时仍用工作空间的云端 Python，不采用默认项目。优先级为显式 `--interpreter`、项目 `config.python`、可执行的项目 `.venv/bin/python`、工作空间云端 Python；前两项无效直接失败。含 `/` 的相对解释器路径以项目目录为基准，裸程序名从云端 PATH 查找；Shell 默认仍用 bash。不自动安装依赖或上传环境。项目 workbench.project.json 的 environment、注册 config.environment、重复 `--env KEY=VALUE` 依次覆盖并在解释器启动前生效；`project schema` 顶层 environment 显示有效模板，config 中仍保留注册值。未声明的变量不会自动推断；--env 是字面值（含大括号也不展开）。task 项目模板支持 {python}/{project_dir}/{run_dir}，训练专有模板须用 --env 覆盖。

程序始终在任务目录运行，`--project` 不切换工作目录；需要回传的文件写到 `AI_EXP_TASK_OUTPUT`。CLI 下载该目录及 `task.log`，`--output` 是本地结果目录，默认在工作空间数据目录的 `tasks/ID/results`。

`--put SRC:DEST` 可重复，将本地普通文件投放到远端绝对完整文件名；目标不能含 `..` 或以 `/` 结尾。自动创建父目录并原子替换已有普通文件，拒绝源链接、目标及父路径中的链接、目录目标和任务管理目录。覆盖保留目标普通权限位，新文件采用源文件普通权限位。全部投放成功后才执行程序，失败不回滚已成功项；同 ID 重连不再次投放。回执 `put` 中各项含 `path`、`sha256`、`status`，`writing` 不能当作未写入。投放文件在任务清理后保留；它与临时 `--input`、受 `--keep-remote` 限制的任务目录 `--remote-dir` 不同。程序与 input、put 文件合计最多 32 MiB。

一次性任务使用 `$ROOT/.ai-exp-task-ID`，ROOT 为 `remote_tasks_root`（空则 `remote_root`）；只能在 `--keep-remote` 时指定尚不存在的 `--remote-dir`，CLI 自动递归创建缺失的父目录及 `outputs/`，无需先运行 mkdir 任务。临时输入在程序结束后清理，结果在本地校验并持久保存确认后清理；传输失败保留结果，后台任务等 `wait` 收妥再清理。云端保留小体积身份回执防止重放。`--keep-remote` 保留完整任务目录，业务数据目录不在自动清理范围内。完整程序约定和恢复行为见 [任务操作参考](../skills/ai-exp-app/references/tasks.md)。

## 安装与启动

从 Release 下载对应系统／架构的 CLI 压缩包，完整解压。不要只复制可执行文件，旁边的 `_internal` 是运行时依赖。在该目录执行 `./ai-experiment --help`；Windows PowerShell 使用 `.\ai-experiment.exe --help`。下文假设可执行文件已加入 PATH；源码安装使用虚拟环境内同名命令。

```bash
ai-experiment service start
ai-experiment service status --json
ai-experiment config show --json
ai-experiment doctor
```

第一次接入可打开 `service start` 返回的网页设置，也可将自己填写的工作空间设置保存为 JSON 后执行：

```bash
ai-experiment config set --file settings.json
ai-experiment install-agent --read-only
ai-experiment install-agent
ai-experiment doctor --remote
```

普通 `doctor` 只请求本地健康与配置。`doctor --remote` 发起独立远端探测，报告本次检查结果，不覆盖 App 的连接状态或监控快照；监控正在刷新时会跳过探测。只想读取 App 已知的连接状态时，用 `monitor status --json`。缓存出图和表格无需连接云端。首次完整接入仍建议让 Agent 按 [SKILL](../skills/experiment-workbench-setup/SKILL.md) 检查训练代码与项目声明。

## 导入与离线导出

```bash
ai-experiment history import --source local --path /path/to/run --name "Example run" --json
ai-experiment history list --json
ai-experiment plot HISTORY_ID --metric accuracy --axis step --output comparison.png
ai-experiment table HISTORY_ID --output comparison.md
ai-experiment history export HISTORY_ID --output experiment.zip
```

用真实历史 ID 替换 `HISTORY_ID`，多个 ID 用空格分开。选 token 横轴时 `--axis tokens`，图中按 B 显示；PPL 默认对数纵轴。缺失指标会警告，并跳过该实验，其他指标仍可用。没有任何可画样本时返回错误。PNG 和 Markdown 都从缓存生成；远端数据更新使用 `history sync HISTORY_ID`，本地源更新使用相同命令。

已有输出文件默认不覆盖；明确覆盖时加 `--force`。表格不指定 `--output` 时打印 Markdown，便于复制或重定向。

`--request-file` 可给 `plot` 或 `table` 传完整 API JSON，包含坐标范围、图例顺序／名字／配色或表格列、baseline 和格式。参数格式分别对应 `/api/analysis/series` 与 `/api/analysis/table`。PNG 使用同一缓存解析和样式原则，由服务端 Matplotlib 渲染；与浏览器 Chart.js 在字体和排版上可能有细微差异。

图的请求文件示例：

```json
{
  "metric": "accuracy",
  "x_axis": "step",
  "title": "Validation accuracy",
  "settings": {"yScale": "linear", "width": 1536, "height": 1044},
  "appearance": {
    "HISTORY_ID": {"name": "Baseline", "color": "#4c78a8", "order": 0}
  }
}
```

CLI 用命令行历史 ID 设置比较对象，传入请求文件中的 `history_ids` 不会覆盖该选择。

## 项目、运行与队列

```bash
ai-experiment project list --json
ai-experiment run list --json
ai-experiment queue list --json
ai-experiment history list --json
```

各级 `--help` 列出参数和必填项，例如 `ai-experiment run start --help`。启动与队列需要项目 ID 和参数 JSON；严格续跑走项目验证后的历史续跑入口，同样使用远端验证凭据，不能通过 CLI 绕过。已有数据的超参数和指标只读，允许补填缺失字段。

暂停／停止、永久删除等需要确认；自动脚本必须明确给 `--yes`。非交互输入不会默认确认。命令参数以 argv 传递，不展开 shell；不要把密码、私钥或 token 写入请求文件。

## 退出与脚本集成

```bash
ai-experiment service stop --yes
```

它停止自己的本地后台，打开的网页／窗口会暂时失去服务；远端实验和队列继续。重复启动会复用现有工作空间服务；其他工作空间占据相同端口时会报错，避免连接错数据。可使用 `AI_EXP_PORT` 为独立工作空间指定其他端口。

标准输入、输出和导出的文本均使用 UTF-8。`--json` 提供机器可读结果；PNG／ZIP 导出仍写指定文件。退出码：`0` 成功，`2` 输入错误，`3` 连接／服务错误，`4` API 错误，`5` 缺少确认或取消。`task` 与 `run wait` 另外使用 `6` 表示已确认执行未成功、`130` 表示本地等待中断。task 的 `6` 包括启动前解释器、投放失败或程序非零退出，后台也适用；后台返回 `0` 仅代表已接管且尚无已知失败。`run wait` 的 `6` 包括实验失败、停止或暂停。高级 `api` 子命令只接受 localhost 地址，沿用会话和同源校验。

## 物理 GPU 换卡

```text
ai-experiment run reconfigure R --gpu-ids 3 --dry-run --json
ai-experiment run reconfigure R --gpu-ids 3 --yes --request-id UNIQUE_ID --json
ai-experiment run reconfigure-status UNIQUE_ID --json
ai-experiment run reconfigure-wait UNIQUE_ID --json
```

`--gpu-ids` 使用物理 GPU 编号（多卡用逗号分隔），这一版要求卡数不变。换卡保持同一 run ID、名称、参数、目录及历史记录，并创建新的执行 attempt；不需要 `attach-metrics`、重命名或删除旧 run。调度层不限定项目名称或训练框架。能够无损继续的范围由项目的严格 checkpoint 验证器或已登记的 `reconfigure` 恢复声明核验；没有可靠恢复方式时，预检拒绝且不停止原任务。评估等可重复计算任务可声明项目验证过的重启恢复，不能把这种模式称为完整训练状态恢复。

默认保持源代码快照；只有明确需要项目恢复支持的新代码时使用 `--refresh-code`，从同一登记项目创建独立新快照，保留原快照和 attempt 供审计，并校验原参数。此选项不是任意更改模型或数据的许可。恢复 hook 和解释器只取自正式登记项目，CLI/API 不接受临时传入恢复命令。

执行默认等待换卡达到 `ready`、`failed` 或 `source_completed`；等待发生在云端，一条阻塞调用回传结果，不由本地轮询。`--background` 在云端接受持久操作后返回，返回 0 只代表接管；随后使用 `reconfigure-wait` 等待。`ready` 表示目标 GPU 的新 attempt 已建立真实进程身份，项目进度和结果仍需另行验收；`source_completed` 表示原任务已自然完成、无需再次启动。`--wait-timeout` 默认 1800 秒，范围 1–86400；超时返回 3，明确失败返回 6，Ctrl-C 返回 130，三者都不会因停止本地等待而取消云端迁移。

提交前 CLI 输出操作 ID；断线或结果未知时，使用同一 ID 的 `reconfigure-status` / `reconfigure-wait`，不要创建新 ID 重跑。相同 ID 的相同请求复用首次冻结的项目恢复声明；修改 GPU 或 `--refresh-code` 会被拒绝。目标 GPU 冲突、保存/恢复校验失败都不会被伪装为成功。增加/减少 GPU 数量以及修改 eval/save 间隔尚未包含在此命令中，不能用物理换卡选项绕过这些限制。

## Google Colab 临时运行时（实验性）

```bash
ai-experiment colab status
ai-experiment colab up smoke --gpu T4
ai-experiment colab attach existing
ai-experiment colab down smoke --yes
```

通过官方 `colab` CLI（`google-colab-cli`）与 OpenSSH `ProxyCommand` 将临时 Colab 运行时注册为工作台机器 `colab-<session>`，使用独立 `<fleet_root>/colab/ssh_config`（不修改 `~/.ssh/config`），并开启连接复用以遵守 5 个并发 SSH 会话限制。需先由人工在终端运行 `colab sessions` 完成一次浏览器授权，且需付费方案或计算单元余额（Colab 服务条款限制）。临时运行时释放后远端文件将全部丢失，使用完毕请及时执行 `colab down` 停止计费；详情见 [Colab 接入参考](../skills/ai-exp-app/references/colab.md)。
