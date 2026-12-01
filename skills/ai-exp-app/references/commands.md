# 日常操作参考

只读当前任务需要的一节。下列 `P`、`R`、`H`、`T` 分别代表查询得到的项目、运行、历史、模板 ID，不是可直接执行的真实值。复杂内容写到 UTF-8 JSON 文件；支持 `--file -` 的命令也可直接接受标准输入。用户只需描述任务，Agent 执行命令。

## 配置实验与参数组

```text
ai-experiment project list --compact
ai-experiment project schema P --cached
ai-experiment parameters initial P --output parameters.json
ai-experiment parameters preview P --file parameters.json
ai-experiment preset list P --compact
ai-experiment preset show P PRESET_ID
ai-experiment preset save P --name baseline --file parameters.json
ai-experiment preset rename P PRESET_ID 新名称
ai-experiment preset export P PRESET_ID --output preset.json
ai-experiment preset import P --file preset.json
ai-experiment parameters display P --output display.json
ai-experiment parameters display-set P --file display.json
```

`schema --cached` 优先缓存，无可用缓存时仍可能访问远端。`parameters initial` 是源码默认值或最近运行参数，不代表尚未保存的浏览器编辑草稿。参数对象使用 `{"training":{"项目参数":值},"runtime":{"gpu_count":1}}`；参数名、choices、逐层列表、条件选项以项目 schema 为准。`parameters preview` 校验输入并计算项目声明的参数量、可训练参数量、自动值和派生值；未提供预览或无法计算时返回空值及说明，不执行训练代码。保存参数组不会启动训练。用 `preset save --id PRESET_ID` 更新已有组；`preset delete P PRESET_ID --yes` 删除指定组。

参数显示设置对象为 `{"aliases":{},"stars":[],"tags":{},"order":[]}`，先读取当前值再修改；写入会替换所给显示设置。项目管理使用 `project add --name NAME --path /remote/code`、`project inspect P`、`project update P --file project.json`、`project remove P --yes`；默认项目通过 update 的 `{"is_default":true}` 设置。第一次接入交给独立 setup skill。

## 校验、提交、监控与恢复

```text
ai-experiment fleet [--cached]
ai-experiment monitor overview
ai-experiment matrix overview [--cached] [--problems] [--full]
ai-experiment run retry R --set learning_rate=0.0003 [--to-machine a100] [--start|--queue] [--dry-run]
ai-experiment run validate P --preset baseline --set learning_rate=0.001 --gpu-count 1
ai-experiment run queue P --preset baseline --set learning_rate=0.001 --gpu-count 1 --name trial --request-id UNIQUE_ID
ai-experiment run request UNIQUE_ID
ai-experiment monitor snapshot --json
ai-experiment monitor snapshot --cached --json
ai-experiment run list --compact --status running
ai-experiment run show R --compact
ai-experiment run log R --tail --limit 4096 --json
ai-experiment queue list
ai-experiment monitor notifications --unread
```

`learning_rate` 仅示范语法，必须换成实际字段。`--parameters parameters.json` 可替代 `--preset`；重复 `--set key=value` 可调整多个训练参数，JSON 数组/布尔/数字须保持为一个 argv 值。`--ref REF` 选择代码版本。`run start` 请求立即启动；`run queue` 排队。请求 ID 为每次新实验创建一个唯一值，重试同一提交保持原 ID、参数、名称、代码版本不变。未显式传 ID 时 CLI 会生成并在提交前输出它。

提交超时或连接断开不能证明失败。先 `run request ID` 查询；若结果未知，保留 ID，恢复连接后再查。不要用新 ID 重跑。`run show`、`run list`、`queue list` 是本地快照；`monitor status` 给连接检查时间，`monitor refresh` 尝试刷新。`monitor gpus` 仅返回已有 GPU 清单，可能为空。

需要完整监控概况时用 `monitor snapshot --json` 主动刷新，返回 `source`（实际云端连接）、`connection`、`gpus`、活跃及排队的 `runs`、`queue`、`errors`、最近 10 条 `recent_failures`，同时给出 `snapshot_at`、`checked_at`、`age_seconds`、`stale`、`complete`。GPU 显存单位 MiB、利用率为百分比；实验的 `remaining_seconds` 缺少可靠进度时为 null，不编造剩余时间。`--cached` 读取已有快照，超过 30 秒标记 stale；切换云端后不复用其他来源的缓存。断线或局部采集失败仍返回结构化结果，但退出码为 3，应说明缺失部分。已知实验失败记录本身不算采集失败。不要用重复调用 snapshot 代替云端任务的 `task wait`。

`run resume H --queue --request-id UNIQUE_ID` 通过历史来源的严格 checkpoint 验证后创建续跑。`history resume H --output resume.json` 只获取恢复参数/验证票据，不提交。`run pause R --yes` 或 `run stop R --yes` 控制指定进程；必要时加 `--pause-queue`。`run adopt R` 仅接管后端验证过的外部进程。`run remove R --yes` 隐藏已结束监控记录，不等于删除实验文件。

队列：`queue pause` / `queue resume`、`queue order R1 R2 ...`（包含全部队列 ID）、`queue remove R --yes`。

编辑等待任务：

1. `queue edit-begin R --owner AGENT_ID` 返回任务、锁 token 和 revision。
2. 将目标草稿保存为 JSON，包含 `display_name` 和完整 `parameters`。
3. `queue edit-update R --owner AGENT_ID --token TOKEN --revision N --file draft.json` 保存草稿；每次采用新返回的 revision。
4. `queue edit-save R --owner AGENT_ID --token TOKEN --revision N --file draft.json` 校验并提交修改。
5. 放弃用 `queue edit-cancel R --owner AGENT_ID`，任务恢复原参数/位置。取消别人的锁需要明确授权和 `--yes`。

编辑期间队列会暂缓此任务，不可留下遗忘的锁。冲突时重新读取状态，不覆盖他人的修改。

## 查找云端文件

```text
ai-experiment files index --root /work/projects --root /work/runs --exclude /work/runs/cache --json
ai-experiment files find --root /work/runs --exclude /work/runs/cache --name '*checkpoint*' --type file --limit 100 --json
ai-experiment files find --root /work/runs --exclude /work/runs/cache --name '*checkpoint*' --refresh --json
```

只搜索元数据，不搜索内容。默认 find 使用完整回传的本地索引；无索引先 index，不自动全盘扫描。`--refresh` 必须给 root，前台重扫再搜索。`--limit` 只限制展示，可扩大或用 `--offset` 翻页；报告 `total`、`truncated`、索引时间、覆盖范围与错误，不能将旧索引当成实时文件状态。后台扫描、排除范围和详细筛选见 [文件检索参考](files.md)。

默认会扫描 `.venv` / `__pycache__`；查实验产物时建议用 `--exclude` 排除已知的云端绝对目录路径（不支持 glob），已有索引可在 find 时离线追加排除。`items` 大小字段为 `size_bytes`（字节），修改时间为 `modified_at`（Unix epoch 秒，可含小数），不是 `size` / `mtime`。

## 历史管理与提取

```text
ai-experiment history list --compact --search trial --limit 10
ai-experiment history show H
ai-experiment history metrics H --summary
ai-experiment history metrics H --metric loss --limit 20
ai-experiment history sync H
ai-experiment history import --source remote --path /remote/run --alias HOST
ai-experiment history import --source local --path /local/run
ai-experiment history export H1 H2 --output experiments.zip
ai-experiment history storage
```

`history sync` 不给 ID 时同步全部合适的历史；`history sync-running` 导入/更新正在运行的实验。查看同步 warnings，不能将“命令返回”视为所有来源均已更新。`--all` 包含隐藏/跟踪记录；`--visibility archived` 查看归档。`history order H1 H2 ...` 传当前历史列表全部 ID。

重命名用 `history rename H 新名称`；备注/标签用 `history update H --file notes.json`，例如 `{"notes":"对照组","tags":["baseline"]}`。`history annotate H FIELD VALUE` 仅补填缺失参数，原始参数/指标保持只读。

跨 run 的完整指标接续：`history attach-metrics SOURCE TARGET --request-id ID`。先核对指定源与目标；后端要求源已结束、目标记录了真实 continuation 边界，且来源 checkpoint 一致。旧指标保存到目标自有的不可变前缀，监控、历史曲线和列表读取同一轨迹；不会停止训练或直接删除源。相同来源可幂等重试。确认同步、0 点与边界完整后，才按既有删除预览/执行流程清理旧记录。累计 elapsed 表示各段进程运行耗时之和，不含停机等待。

## 画图与表格

```text
ai-experiment analysis series H1 H2 --metric loss --axis tokens --limit 100
ai-experiment analysis series --live R --metric loss --axis tokens --limit 100
ai-experiment plot H1 H2 --metric loss --axis tokens --output comparison.png
ai-experiment template list
ai-experiment template show T --output template.json
ai-experiment template save --file template.json --name 对比模板
ai-experiment table H1 H2 --template T --baseline H1 --output comparison.md
ai-experiment table H1 H2 --template T --differences --output differences.md
ai-experiment view show --output view.json
ai-experiment view save --file view.json
```

指标名从 `history metrics H --summary` 发现。横轴可选 `tokens`、`step`、`elapsed_s`、`layer`（L）、`layer_tick`（L&T），数据必须包含相应样本。`analysis series` 默认限制每条曲线输出点数；`--offset` 翻页，`--limit 0` 明确获取全部。`plot` 从缓存导出完整 PNG，不会因上述输出截断而丢点。实时曲线通过 `analysis series --live` 读取；需要保存实时实验图片时先导入/同步历史再画图。

`plot --request-file chart.json` 支持标题、坐标范围、刻度、尺寸及图例样式，例如：

```json
{"settings":{"yScale":"logarithmic","width":1200,"height":800},"appearance":{"H1":{"name":"基线","color":"#3366cc","order":0}}}
```

将 H1 换成真实 ID。`view save` 保存的对象仅为 `settings` 与 `appearance`，供界面共享，包含显式设置的坐标范围；不会控制浏览器临时选中的实验。CLI 出图必须显式传样式文件，不会自动读取浏览器状态。PNG 与网页使用不同绘图引擎，字体布局可能略有差异。

模板文件包含 `name` 和 `columns`，可用 `template show` 导出后编辑。创建或替换（`template save --id T`）会保存列顺序/标题/数值格式。支持 `name`、`notes`、`parameter`、`parameter_count`、`metric`、`metric_delta`、`parameter_delta` 列；指标聚合为 `min`、`max`、`final`。例如：

```json
{"name":"Loss","columns":[{"id":"name","kind":"name","title":"实验"},{"id":"loss","kind":"metric","field":"loss","aggregate":"final","title":"最终 loss"},{"id":"delta","kind":"metric_delta","parent_id":"loss","title":"差值"}]}
```

`table --request-file table.json` 可直接传 `columns`、`baseline_id` 等；CLI 指定的历史 ID 始终为比较对象。不指定 `--output` 时表格输出 Markdown，`--json` 返回结构化结果和 warnings。导出 Markdown 文件时用 `--output comparison.md`，不要加 `--json`，否则文件内容也是 JSON。文件已存在时需换名字或明确 `--force`。

## 清理

```text
ai-experiment history archive H
ai-experiment history restore H
ai-experiment history remove H
ai-experiment history delete H --scope local --dry-run
```

归档和隐藏保留文件。永久删除可选 local（工作台缓存）、remote（远端实验目录）、both；远端来源删除会先保存可同步的最终记录。预览返回路径、字节数和范围，核对用户授权后执行同一目标/范围并加 `--yes`。实际删除会再次取得后端预览和文件指纹，变化或过期则拒绝。不会用原始 `rm` 替代。

## 连接与跨设备

`doctor` 检查本地服务；`monitor status --json` 读取 App 上次的连接状态，不主动发起远端请求。`doctor --remote` 独立探测，不写入监控状态；需要实际刷新 App 状态时用 `monitor refresh`。SSH 网关拒绝后等待退避，不并行重试、不更改 SSH 心跳以求“更快”。服务重启用 `service stop --yes` 再 `service start`，远端实验不因此停止，但正在使用的本地窗口会暂时断开。

```text
ai-experiment workspace status
ai-experiment workspace configure --mode client --port 8765
ai-experiment workspace sync
ai-experiment workspace resolve CONFLICT_ID --choice local
ai-experiment browse local --path /local/root
ai-experiment browse remote --path /remote/root
```

sync 的 mode 是 off / hub（云端共享中心）/ client（设备客户端）。保持现有模式，除非任务要求改变；冲突选择 local / remote 会决定保留哪一版。跨设备同步只同步元数据，实验文件使用 `history sync`。目录浏览的 local 指后台所在主机。

退出码：0 成功，2 输入错误，3 本机连接/服务错误，4 API/校验错误，5 缺少确认或取消。部分业务结果包含 warnings 或 connected=false，必须检查。`api` 仅用于尚未命令化的特殊诊断，不作为日常工作流入口。

同卡数物理换卡：`run reconfigure R --gpu-ids 3 --dry-run` 预检，执行加 `--yes --request-id ID`；默认云端阻塞等待迁移结束，`--background` 后用 `run reconfigure-wait ID`。保留同一实验身份；支持范围、项目恢复声明和显式 `--refresh-code` 见 [物理换卡参考](reconfigure.md)。
