# 界面操作与 Agent 命令对照

实验业务命令连接桌面／网页使用的同一个后台，复用会话校验、参数验证、队列锁与删除预览。一次性云端 `task` 与实验 `run wait` 复用配置和云端执行器，不启动本地轮询服务。下表省略命令前缀 `ai-experiment`；`P`、`R`、`H` 分别是实际项目、运行和历史 ID，`T` 是表格模板 ID。所有 JSON 输入文件均可用 `-` 从标准输入读取。先读 [日常操作 SKILL](../skills/ai-exp-app/SKILL.md)，需要具体功能时再查此页，不必通读源码或 API。

## 工作空间与连接

| 界面操作 | 命令 | 说明 |
| --- | --- | --- |
| 打开桌面／网页 | `desktop` / `service start` | 后者返回本机网页地址 |
| 开发期一键重装 macOS 桌面应用 | `dev reinstall [--skip-web] [--with-dmg] [--no-restart] [--dry-run]` | 自动构建 `AI Experiment.app`、安全停止旧桌面壳与本机服务、覆盖安装到 `~/Applications/`、清理 `.local/` 临时目录并重启（不影响 `run wait` / `task wait`） |
| 查看版本与后台健康 | `doctor` / `service status` | 普通 doctor 只请求本地；`doctor --remote` 单独探测，不更新 App 连接状态 |
| 查看／修改工作空间设置 | `config show` / `config set --file settings.json` | 使用 `local_settings` 内的设置对象；合并提供的字段 |
| 查看／切换实验范式模式（预训练／后训练／自定义） | `config mode` / `config mode --set pretrain` / `config mode --file modes.json` | 控制侧边栏页面组合与监控默认布局重心（连续轨迹曲线 vs 阶段评测与队列） |
| 管理多台 GPU 服务器工作空间 | `machine list` / `machine show NAME` / `machine save NAME --ssh-alias ALIAS --runs-root /path` / `machine remove NAME --yes` | 保存在本机忽略的 `machines.json` 与独立子目录，自动分配本地端口与缓存，与界面「新增 GPU 服务器」完全同构 |
| Google Colab 临时运行时接入（实验性） | `colab status` / `colab up SESSION [--gpu T4\|L4\|G4\|H100\|A100] [--high-mem]` / `colab attach SESSION` / `colab down SESSION [--force] --yes` | 调用官方 `colab` CLI 并在 `<fleet_root>/colab/ssh_config` 生成独立复用配置，与舰队总览 `Colab` 弹窗与「释放运行时」同构；需付费方案或 CU 余额 |
| 首页舰队总览（GPU 剩余 GiB + 托管/外部卡 + 异常） | `fleet [--cached]`（AI 紧凑总览）/ `monitor fleet [--cached] --json`（原始 JSON） | 一行查看全部机器的空闲卡数、每张卡剩余/总 GiB、外部占用与连接报错 |
| 全舰队运行与失败诊断总览 | `monitor overview [--failures-limit N]` / `monitor fleet-runs --json` | 置顶最近失败实验并自动提取尾部日志报错原因，同时展示运行中与排队任务 |
| Matrix 多维全局透视与异常诊断 | `matrix overview [--cached] [--problems] [--full]` | 自动展开所有维度与得分，置顶 `FAIL/STOP/STALE/NO_STAR/MISS_TEST/WARN`，避免转储数百 KB 原始 JSON |
| 失败/历史实验增量重跑 | `run retry R [--set k=v ...] [--gpu-count N] [--to-machine M] [--start\|--queue] [--dry-run]` | 继承原实验完整配置与代码版本，仅传改动项或目标机器即可校验/提交 |
| AI 失败分级自动修复（本机 / 远程 Mac Mini） | `heal status` / `heal config --enable --command CMD` / `heal list` / `heal trigger MACHINE RUN_ID` | 两阶段分级自愈（只读 Triage → 保守运维 `ops` / 高自治代码修复 `code_fix` / 升级人工 `escalate`） |
| 首次部署／检查代理 | `install-agent --read-only` / `install-agent` | 首次接入完整流程见 setup SKILL |
| 查看连接／重新连接 | `monitor status` / `monitor refresh` | status 读取缓存；refresh 失败返回非零退出码 |
| 读取完整监控概况 | `monitor snapshot --json` / `monitor snapshot --cached --json` | 默认主动刷新；cached 超过 30 秒标 stale；断线或局部采集失败保留 JSON、退出 3 |
| 查看 GPU 缓存 | `monitor gpus` | 额外诊断入口；后台常规轮询不采集完整 GPU 清单，可能为空 |
| 浏览本地／远端目录 | `browse local --path /directory` / `browse remote --path /directory --alias gpu` | “本地”指后台所在主机 |
| 查看／已读实验通知（单机或全舰队） | `monitor notifications [--all-machines] --unread` / `monitor read [MACHINE:]NOTICE_ID` | 后续查看运行使用 `[--machine MACHINE] run show R` |
| 同步方式与端口 | `workspace configure --mode client --port 8765` | 模式为 `off`、`hub` 或 `client`；省略 port 保留原值 |
| 同步状态／立即同步 | `workspace status` / `workspace sync` | 同步项目、参数组、历史元数据、模板、共享图表设置；实验文件另用 history sync |
| 选择冲突版本 | `workspace resolve CONFLICT_ID --choice local` | `remote` 保留云端版本；ID 和两个版本取自 status |

工作空间配置字段均为字符串，可只写需修改的字段，例如：

```json
{"ssh_alias":"gpu","remote_projects_root":"/work/projects","remote_runs_root":"/work/runs"}
```

界面中的其他路径字段同名：`remote_root`、`remote_data_root`、`local_import_root`、`remote_agent`、`remote_python`、`remote_state_dir`、`remote_groups_root`、`remote_import_root`；`connection_mode` 为 `ssh` 或 `local`。在 GPU 本机运行的 local 模式要求 Python、代理和状态目录为绝对路径，并复用现有代理状态。

运行监控与 `run list` 在取得当前远端清单后，不再将清单外缓存的活动记录当作实时任务；原记录仍保留，断线或重启时沿用同一来源最后确认的清单。

## 配置实验

| 界面操作 | 命令 |
| --- | --- |
| 列出／搜索项目 | `project list --compact --search TEXT --limit 20` |
| 加入代码目录 | `project add --name NAME --path /remote/code [--alias gpu] [--config-file integration.json]` |
| 项目重命名／设为默认／更新接入配置 | `project update P --file project.json`，例如 `{"name":"New name","is_default":true}` |
| 从常用区移除项目 | `project remove P --yes`，保留远端代码 |
| 查看 Git 分支、提交与工作区 | `project inspect P` |
| 切换分支／标签／commit／工作树 | `project schema P --ref REF` / `project schema P --working-tree` |
| 读取已有参数定义 | `project schema P --cached`，无匹配缓存时仍需访问远端 |
| 恢复上次运行参数或默认值 | `parameters initial P --output parameters.json` |
| 编辑参数、卡数、逐层／吸引子列表、多选项 | 编辑参数 JSON；`run validate P --parameters parameters.json`；局部覆盖可用 `--set KEY=VALUE --gpu-count N` |
| 参数合法性验证 | `parameters validate P --file parameters.json`，错误返回非零退出码 |
| 参数量、可训练参数量、自动值与派生值预览 | `parameters preview P --file parameters.json`；只计算项目声明的公式，未声明的数值保持缺失 |
| 参数备注／分类／星标／排序 | `parameters display P --output display.json`，编辑后 `parameters display-set P --file display.json` |
| 列出／载入参数组 | `preset list P --compact` / `preset show P PRESET_ID` |
| 保存为新参数组／覆盖原组 | `preset save P --name NAME --file parameters.json [--id PRESET_ID]` |
| 参数组重命名／删除 | `preset rename P PRESET_ID NAME` / `preset delete P PRESET_ID --yes` |
| 参数组 JSON 导入／JSON 或 Markdown 导出 | `preset import P --file group.json` / `preset export P PRESET_ID --format json --output group.json` |
| 立即启动／加入队列 | `run start P --parameters parameters.json --name NAME --request-id REQUEST_ID` / `run queue P ...` |
| 选择参数组后启动 | `run start P --preset PRESET_ID --set learning_rate=0.001 --request-id REQUEST_ID` |

参数文件支持训练参数对象，或显式区分训练参数与运行资源：

```json
{"training":{"learning_rate":0.001,"seed":0},"runtime":{"gpu_count":1}}
```

参数名和合法值以该项目 schema 为准，不套用示例字段。逐层值使用 JSON 数组，多选值使用 schema 声明的表示。预览返回 `parameter_count`、`trainable_parameter_count`、`derived`、`resolved_training`、`warnings`、`validation_warnings`；它不改写参数文件、不启动训练，不能代替实际训练验收。

参数显示文件示例（整体替换，先导出再编辑）：

```json
{"aliases":{"learning_rate":"学习率"},"tags":{"learning_rate":"优化器"},"stars":["learning_rate"],"order":["learning_rate","seed"]}
```

## 运行监控与队列

| 界面操作 | 命令 | 说明 |
| --- | --- | --- |
| 查看任务列表／状态与详情 | `run list --compact --status running --limit 20` / `run show R` | 列表可用 `--project P`、`--search TEXT` |
| 提交后网络超时，确认是否成功 | `run request REQUEST_ID` | 记录原请求 ID；相同任务重试复用 ID，不换新 ID 盲目提交 |
| 等待单个／多个实验以继续行动 | `run wait R1 R2 R3 --json` | 并发建立云端绑定，全部结束后汇总；任一失败不取消其余。聚合优先级未知 3 > 失败／停止／暂停 6 > 全成功 0；最多 100 个不同 ID；多 ID 共享握手/恢复预算，健康训练不限时，不下载 checkpoint/history |
| Pi 后台等待完成并唤醒 Agent | 将一条 `run wait R1 R2 --json` 交给 `bg_run`，`isAgent:false` | 整批完成通知一次；要逐个通知则多个独立单行 bg。command 禁止循环/解析管道/追加 echo，保留原始 JSON/退出码；默认通知唤醒且不设 timeout，见 [等待参考](../skills/ai-exp-app/references/run-wait.md) |
| 项目自定义结果／精确训练摘要 | `run results R... [--task NAME或--raw] --json [--output snapshot.json]` / `run show R --json` | results 保留项目结构和源字节哈希，多 ID 按主机一次读取，missing 文件/键正常返回；training 含 tokens、step、loss、ppl、速率、验证次数和预估剩余时间。TRACE 可按本轮训练与回测的阶段耗时估算，见 [结果参考](../skills/ai-exp-app/references/results.md) |
| 查看日志尾部／增量日志 | `run log R --tail --limit 16384 --json` / `run log R --offset OFFSET --limit 16384 --json` | JSON 包含下次读取所需的游标信息 |
| 所选实验的训练、校准及逐任务回测曲线 | `run log R --tail --limit 262144 --json` 和 `run results R --json` | 学后曲线按训练顺序显示任务名，同次实验同色。默认沿用任务主指标，也可选严格准确率或完全匹配率。阶段均值等权计入全部已学任务，缺测留空。进行中可使用项目保存的顺序和阶段矩阵。 |
| 实时曲线与历史对比 | `analysis series H --live R --metric val_ppl --axis tokens` | 活跃 run 以 `--live` 明确指定，可能访问 SSH |
| 暂停／停止运行 | `run pause R --yes` / `run stop R --yes` | 可加 `--pause-queue` 同时暂停调度；按服务端确认与进程身份检查执行 |
| 接管识别到的外部进程 | `run adopt R` | 仅限服务端验证过的进程 |
| 从监控移除单条／批量清理已结束记录 | `run remove R --yes` / `run clear-finished [--status STATUS] --yes` | 仅隐藏监控列表中的已结束记录，保留历史与实验文件 |
| 查看／暂停／恢复队列 | `queue list` / `queue pause` / `queue resume` | 暂停调度不停止已运行任务 |
| 拖动、上移、下移、置顶、置底 | `queue order R1 R2 R3` | 传全部等待任务的新顺序；自动使用当前 revision |
| 队列换卡（移到另一台服务器排队） | `queue move R1 [R2 ...] --to TARGET [--from SOURCE] [--head] [--project PID]` | 先在目标机校验参数，再从原队列移出并在目标机排队；自动匹配 Matrix target 或同名项目 |
| 指定 GPU 立即启动排队任务（支持同卡并跑） | `queue start R --gpu 0 [1 ...]` | 显式指定目标 GPU 编号，将排队任务直接启动到对应卡上（允许与已有任务共享显存富余的卡） |
| 删除等待任务 | `queue remove R --yes` | 从队列移除 |
| 打开等待任务编辑器 | `queue edit-begin R --owner AGENT_SESSION` | 返回冻结草稿、token 与 revision；编辑期间保留队列位置 |
| 保存中间草稿 | `queue edit-update R --owner AGENT_SESSION --token TOKEN --revision N --file draft.json` | 后续调用使用响应中的新 revision |
| 应用修改并恢复等待 | `queue edit-save R --owner AGENT_SESSION --token TOKEN --revision N --file draft.json` | 草稿包含 `display_name`、`parameters`；复用冻结代码快照 |
| 取消自己的编辑／明确取消他人的编辑 | `queue edit-cancel R --owner AGENT_SESSION` / 加 `--yes` | 不改变任务原参数和原位置 |

`analysis series` 默认每条曲线输出前 200 个点，保留准确原始样本；`--offset N --limit N` 分页，`--limit 0 --output series.json` 导出全部。返回 `total_points` 和 `pagination`，不能把截取页当成完整曲线。`--file request.json` 可读取完整 series 请求，命令行的 ID、metric、axis 覆盖对应字段；`--live` 合并到选择中。例如：

```json
{"history_ids":["HISTORY_ID","RUN_ID"],"live_ids":["RUN_ID"],"metric":"val_ppl","x_axis":"tokens"}
```

## 历史与清理

| 界面操作 | 命令 |
| --- | --- |
| 列出／搜索／归档筛选 | `history list --compact --search TEXT --limit 20` / `history list --visibility archived` |
| 查看一条记录、原参数与同步情况 | `history show H` |
| 导入本地／远端实验 | `history import --source local --path /run` / `history import --source remote --path /run --alias gpu` |
| 同步全部／选择的历史缓存 | `history sync` / `history sync H1 H2` |
| 导入或刷新正在运行的实验 | `history sync-running` |
| 查看／刷新存储统计 | `history storage` / `history storage --refresh`；异步统计完成前查看返回状态 |
| 编辑备注名、备注、标签 | `history rename H NAME` / `history update H --file metadata.json`，例如 `{"notes":"控制组","tags":["baseline"]}` |
| 补填原记录缺失的参数 | `history annotate H FIELD VALUE`；已有原始参数不可覆盖 |
| 拖动历史顺序 | `history order H1 H2 H3`，传全部可见与归档记录 |
| 归档／恢复／从列表移除 | `history archive H` / `history restore H` / `history remove H`，保留文件 |
| 找回已移除记录 | `history list --all --visibility removed` 后 `history restore H` |
| 读取指标名称与统计／抽取样本 | `history metrics H --summary` / `history metrics H --metric val_ppl --limit 20` |
| 接续旧实验的完整指标 | `history attach-metrics SOURCE TARGET --request-id ID`；核对真实续跑边界与 checkpoint 后，将旧指标独立保存在目标目录，不停止训练或删除源 |
| 载入历史参数编辑／严格续跑 | `history resume H --output resume.json` / `run resume H [--queue] --request-id REQUEST_ID` |
| 导出一个或多个实验 | `history export H1 H2 --output experiments.zip` |
| 预览清理范围与大小 | `history delete H --scope local --dry-run` |
| 执行已核对的清理 | `history delete H --scope local --yes`；`remote` 为远端源文件，`both` 为两端 |

删除命令再次向后台取预览并使用确认令牌，继续执行服务端的目标身份与活跃任务检查。`local` 仅清理工作台缓存，不删除本地导入的原始目录。缺失缓存可从保留的原始来源重新导入。历史续跑依赖云端 checkpoint 与项目恢复能力验证，不把本地缓存当作 checkpoint。

## 结果矩阵

| 操作 | 命令 |
| --- | --- |
| 查看 Matrix 当前数据或导出快照 | `ai-experiment matrix show --json [--output matrix.json]` |
| 离线读取本机保存的矩阵与保存时间 | `ai-experiment matrix cached --json` |
| 给具体学习率标星或取消 | `matrix star FILE` 和 `matrix unstar FILE` |
| 列出各设备可提交的 Matrix 配方 | `matrix targets --json` |
| 为已注册的设备项目声明支持的配方 | `matrix configure-target MACHINE PROJECT_ID --capabilities FILE` |
| 从某行追加单个／批量学习率或完整测试组合并查询回执 | `matrix submit FILE`（支持单项或 `{"items":[...]}`）和 `matrix request REQUEST_ID` |
| 发布项目汇总的完整快照 | `ai-experiment matrix import matrix.json`，支持自定义 `metrics`/`seeds`，也可用 `-` 从标准输入读取 |

Matrix 使用主工作台的本地数据，切换 GPU 主机仍展示同一份快照。横纵轴、排序和筛选在界面内即时生效。`matrix show` 同时返回已绑定运行的最新状态、最近确认时间及项目声明的不适用原因。数据协议与选参口径见[项目结果说明](../skills/ai-exp-app/references/results.md#result-matrix)。

## 曲线、表格与导出

| 界面操作 | 命令或请求字段 |
| --- | --- |
| 选择／取消选择实验及行顺序（支持跨机器 `MACHINE:HISTORY_ID`） | `plot H1 M2:H2 ...` / `table H1 M2:H2 ...` 的 ID 列表；不改浏览器选择 |
| 指标与横轴切换 | `analysis series H --metric METRIC --axis AXIS` / `plot H --metric METRIC --axis AXIS --output plot.png` |
| token、步数、时间、层 L、层与时间 L&T | axis 为 `tokens`、`step`、`elapsed_s`、`layer`、`layer_tick` |
| 图标题、前缀／单指标覆盖、尺寸、轴范围、线性／对数坐标 | `view show --output view.json` → 编辑 settings → `view save --file view.json` |
| 图例改名、配色、拖动顺序 | 共享 view 的 `appearance`，或 plot 请求文件中同名对象 |
| PNG 导出 | `plot H1 H2 --request-file plot.json --output comparison.png`；明确覆盖加 `--force` |
| 表格模板切换／读取 | `template list` / `template show T --output template.json` / `table H1 H2 --template T` |
| 增删、重排、重命名列；参数／指标／参数量／备注；格式和统计方式 | 编辑模板 `columns` 后 `template save --id T --file template.json`，或 `table --request-file table.json` |
| 另存为新模板 | `template save --name NAME --file template.json`，不传 id |
| 指标 min/max/final 与对应 token 位置 | metric 列的 `aggregate`；位置由缓存指标推导，缺失时保留警告 |
| baseline 差值／参数量百分比 | `table H1 H2 --baseline H1`，模板使用 `metric_delta` / `parameter_delta` |
| 表格只显示值不同的参数列 | `table H1 H2 --differences`；保留其他列，按所选实验过滤相同值的参数列 |
| Markdown 导出／复制 | `table H1 H2 --output comparison.md` / 不传 output 时直接输出 Markdown |
| 表格中编辑备注／补填缺失参数 | `history update H --file metadata.json` / `history annotate H FIELD VALUE` |

共享 view 仅存 `settings` 与 `appearance`，保存是整体替换。建议先导出当前值，保留其他样式字段再编辑。完整形状示例：

```json
{
  "settings": {
    "metric":"val_ppl", "xAxis":"tokens", "title":"Validation PPL",
    "titlePrefix":"Validation", "titleOverrides":{},
    "xLabel":"Trained tokens (B)", "yLabel":"val_ppl",
    "xScale":"linear", "yScale":"logarithmic",
    "width":1536, "height":1044, "pixelRatio":1.5
  },
  "appearance":{"HISTORY_ID":{"name":"Baseline","color":"#4c78a8","order":0}}
}
```

可选 `xMin`、`xMax`、`yMin`、`yMax` 放在 settings；tokens 横轴范围按图上 B 单位填写。保存 view 控制浏览器共享样式；CLI 导出显式使用 plot 请求文件，最小例子为：

```json
{"metric":"val_ppl","x_axis":"tokens","settings":{"title":"Validation PPL","yScale":"logarithmic","width":1536,"height":1044},"appearance":{"HISTORY_ID":{"name":"Baseline","color":"#4c78a8","order":0}}}
```

表格模板文件示例；数组顺序就是列顺序。`format.type` 可用 `fixed`（小数位）、`compact`（有效位）或 `scientific`（科学计数），`digits` 控制精度；差值列用 `parent_id` 引用指标列：

```json
{
  "name":"PPL comparison",
  "columns":[
    {"id":"name","kind":"name","title":"实验"},
    {"id":"lr","kind":"parameter","field":"learning_rate","title":"LR","format":{"type":"scientific","digits":3}},
    {"id":"ppl","kind":"metric","field":"val_ppl","aggregate":"min","title":"Best PPL","format":{"type":"fixed","digits":2}},
    {"id":"delta","kind":"metric_delta","parent_id":"ppl","title":"Δ PPL"},
    {"id":"params","kind":"parameter_count","title":"参数量"},
    {"id":"params_delta","kind":"parameter_delta","title":"参数量变化"},
    {"id":"notes","kind":"notes","title":"备注"}
  ]
}
```

table 请求文件使用 `{"columns":[...],"baseline_id":"HISTORY_ID"}`，也可用 `template_id`；CLI 的位置参数决定历史 ID 与行顺序。

## Agent 批量操作

CLI 在上述单项操作之外提供批量入口，仍复用同一套实验/历史 API：

| 操作 | 命令 |
| --- | --- |
| 从参数组展开参数矩阵 | `batch plan P --preset NAME --matrix grid.json --output plan.json` |
| 显式指定一组实验案例 | `batch plan P --preset NAME --cases cases.json --output plan.json` |
| 校验并提交／查询同一批实验 | `batch submit --file plan.json` 用单一远端会话依次提交；`batch status --file plan.json` 核对原请求 |
| 定位并冻结历史集合 | `batch select --search TEXT --where seed=0 --output selection.json` |
| 批量归档／隐藏／恢复 | `batch archive/remove/restore --file selection.json`（每次选择一个动作） |
| 预览所有删除目标 | `batch delete --file selection.json --scope local --dry-run --output deletion.json` |
| 执行核对过的固定删除计划 | `batch delete --file deletion.json --yes` |

计划不会修改原参数组。删除仅消费原预览令牌，不能用截断列表或过期预览执行。断线/部分失败使用原计划查询并逐项报告，不能将结果未知等同于未执行。详见 [批量操作参考](../skills/ai-exp-app/references/batch.md)。

## 云端文件元数据搜索

| 操作 | 命令 | 说明 |
| --- | --- | --- |
| 建立指定范围的文件索引 | `files index --root /work/projects --root /work/runs --exclude /work/runs/cache` | 至少一个 root；默认排除 .venv/__pycache__/.git/node_modules，--include-all 可取消；并集减排除，递归且不跟随目录链接；前台完成扫描、回传、导入 |
| 后台索引／接回并导入 | `files index --root /work/runs --background` / `files wait TASK_ID` | 不自行 SSH 查询或 sleep；用原任务 ID 等待 |
| 按元数据查找 | `files find --root /work/runs --exclude /work/runs/cache --name '*checkpoint*' --type file` | 默认纯本地；可按 path、大小、修改时间筛选，不搜内容；返回 size_bytes、modified_at 秒和 modified_iso |
| 指定索引与翻页 | `files find --index SNAPSHOT_ID --limit 100 --offset 0` | 默认按精确路径升序取 100 条；limit 不截断本地索引 |
| 扫描最新范围后再查找 | `files find --root /work/runs --exclude /work/runs/cache --name '*checkpoint*' --refresh` | 必须显式 root，不能和 index 同用，前台阻塞；不保证秒级完成 |

无索引不会隐式全盘扫描；查询范围超出索引覆盖会明确报错。结果同时给出匹配总数、展示截断、索引时间、范围完整性和错误，不能将索引当作文件当前存在的证明。详细筛选与时间格式见 [文件检索参考](../skills/ai-exp-app/references/files.md)。

## 一次性云端任务

这是 CLI 扩展能力，用于具名业务命令尚未覆盖的云端程序；训练实验仍使用 `run/batch`。

| 操作 | 命令 | 说明 |
| --- | --- | --- |
| 上传、执行并阻塞取回 | `task run process.py --output ./results` | 默认前台；结果取回后命令才退出 |
| 附带输入和程序参数 | `task run process.py --input settings.json -- --limit 10` | input 可重复，按文件名上传；参数在 `--` 后 |
| 投放持久文件后执行 | `task run check.py --project P --put 'local file.py:/work/proj/module.py'` | put 可重复，目标为绝对文件名；自动父目录、普通文件原子替换，拒绝链接/目录；全部成功才执行，已成功项不回滚，清理后仍保留 |
| 选择项目主机与 Python 环境 | `task run check.py --project P` | 显式项目 ID 或唯一名称；解释器按 interpreter、项目 config.python、可执行的项目 .venv/bin/python、全局云端 Python 选择；前两项无效直接失败。省略 project 不采用默认项目；Shell 默认 bash，工作目录仍是任务目录 |
| 项目环境／显式覆盖 | `task run check.py --project P --env KEY=VALUE` | 项目声明 → 注册 config.environment → 可重复 env 覆盖；解释器启动前生效，schema.environment 显示有效模板 |
| 上传并交给云端后台 | `task run process.py --background` | 云端接管后退出，本地不留监控进程；已返回的执行失败仍退出 6 |
| 接回已有任务并等待结果 | `task wait TASK_ID --output ./results` | 同一 ID 阻塞等待。数据块传输中断时，在重连时限内从已完整接收的位置续传 |
| 保留程序并指定云端目录 | `task run process.py --keep-remote --remote-dir /work/saved-task` | 仅与 keep-remote 一起使用；目标须不存在，自动递归创建缺失父目录及 outputs/，无需先运行 mkdir 任务 |
| 找回本地任务回执 | `task list --state succeeded --since 2026-11-08` / `task show TASK_ID` | 仅本地，状态可能过期；先筛选再 limit，仍按回执修改时间倒序；complete 等同 succeeded，无云端查询 |
| 取消指定任务 | `task cancel TASK_ID --yes` | 停止同一任务；之后用 wait 取回日志 |

临时任务固定在 `remote_tasks_root`（空则 `remote_root`）下的唯一目录。程序、input、put 文件合计最多 32 MiB；put 目标不是 remote-dir，同 ID 重连不再次投放，回执保留每项路径、哈希和状态。程序输出使用 `AI_EXP_TASK_OUTPUT`；程序结束清理临时输入，本地确认文件完整收妥后清理结果，保留小体积身份回执。等待与重连由 CLI 内部完成，AI 不自行 SSH 查询、轮询或 sleep。详见 [任务操作参考](../skills/ai-exp-app/references/tasks.md)。

## 仅属于界面呈现的行为

浏览器的当前页签、勾选实验、监控对比选择、打开的折叠区、搜索框、临时表格行顺序／baseline 和主题不属于共享后台数据。CLI 通过命令参数选择对象，导出或读取同一业务结果，不声称替用户点击或修改这些浏览器状态。参数页的“只看不同值”是在编辑时筛选偏离默认值的字段，可通过对照 `project schema` 与参数 JSON 查看；表格的差异筛选有独立 `--differences` 选项。

系统文件选择器以 `--path`、`--file`、`--output` 替代；剪贴板操作以文本输出或导出文件替代；浏览器／操作系统通知授权仍需在对应设备设置。CLI 提供通知列表与已读状态。图表悬浮提示由 `analysis series` 的准确坐标、数值和标签替代。PNG 导出读取缓存并使用服务端 Matplotlib，字体排版可能与浏览器 Chart.js 略有不同；它不会自动刷新 live 数据。

没有新增 UI 不存在的模板删除入口；也不通过通用 `api` 命令绕过身份、恢复或删除约束。`api` 仍可用于调试，但以上日常业务不依赖它。

## 同卡数物理 GPU 迁移

| 操作 | 命令 | 说明 |
| --- | --- | --- |
| 同卡数物理 GPU 迁移 | `run reconfigure`、`run reconfigure-status`、`run reconfigure-wait` | `/api/runs/{id}/reconfigure`、`/api/reconfigurations/{id}`、`/api/reconfigurations/{id}/wait`；项目恢复核验、稳定操作 ID、云端阻塞等待；保持 run 身份 |

弹性副本项目声明 `runtime.gpu_allocation=elastic` 后，现有 `run start/queue --gpu-count N` 设置 GPU 上限（至少 1 卡启动，后续空闲卡自动加入）；无需额外 CLI 操作。`run show` 的 `gpu_ids` 与监控显示实际分配。

Long-15 的监控快照按已落盘的阶段权重和终测文件显示进度。剩余时间计入最后 15 项回测。

Named workspaces use the top-bar machine selector or global CLI option `--machine NAME`. Each workspace has an independent service, database, cache and SSH settings. The nvidia-smi button and `monitor smi [--json]` query the selected GPU host on demand.

Home GPU overview and `monitor fleet --json` use POST /api/fleet on the primary workspace. Per-host sampling errors include the prior successful sample when available.

`runtime.same_gpu_eval` is a project capability applied by the shared
launcher to normal start/queue runs, not a separate CLI submission path.
See [same-GPU async evaluation](same-gpu-eval.md).

## 分层资产分享、两级环境绑定与状态迁移

| 界面操作 | 命令 | 说明 |
| --- | --- | --- |
| 校验分层与防泄露检查 | `layer validate PATH [--env-file .env/local.json] [--verify-sha256] --json` | 检查 `layer.json` 零跨层泄露、禁止相对路径/绝对路径/私密文件渗入，并可选核对资产 sha256 |
| 首页「分享」按层打包 ZIP | `layer export PATH --layers code,task,method --output share.zip [--no-env-template]` | 自动排除 `.env/` 与缓存，附带 `BUNDLE_MANIFEST.json` 与脱敏 `.env.example.json` |
| 生成合作者 `.env` 模板 | `layer init-env PATH [--profile local] --output .env/local.json` | 汇总 `task`/`method` 声明的逻辑资产需求 |
| 查看／设置／导出脱敏机器环境 | `env show [--target-machine M] [--project P]` / `env set --file env.json` / `env export` | 支持机器级共享绑定与项目级覆盖两级合并；导出自动剥离环境变量凭据 |
| 迁移本机个人状态为三层目录 | `state migrate [--data-dir PATH]` | 无损将平铺的 `Application Support/AI Experiment/` 重组为 `state/`、`env/`、`cache/`（需先停止运行中的本地服务） |
