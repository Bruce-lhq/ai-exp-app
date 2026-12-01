# 批量实验与批量清理

只读任务对应部分。命令前缀为 `ai-experiment`，本机入口见 `local-install.md`（如有）。用户自然语言交代目标；Agent 使用业务命令，不手写 SSH 循环或 SQL。P 为查询得到的项目 ID，参数名以项目 schema 为准。

## 从参数组只改少量值

单个实验已经支持：

```text
ai-experiment run validate P --preset baseline --set learning_rate=0.001 --set seed=1 --gpu-count 1
ai-experiment run queue P --preset baseline --set learning_rate=0.001 --set seed=1 --gpu-count 1 --request-id UNIQUE_ID
```

`--set` 仅覆盖本次训练参数；`--gpu-count` 覆盖资源数量和项目映射的 worker 参数。不会改写参数组。组名不唯一时使用明确 ID；批量入口会拒绝有歧义的名称。

## 批量跑／排实验

先读取 `project list --compact`、`preset list P --compact`，按需查 `project schema P --cached` 与 `preset show P ID`。

为两个学习率、三个 seed 写 `grid.json`：

```json
{"learning_rate":[0.001,0.0003],"seed":[0,1,2]}
```

```text
ai-experiment batch plan P --preset baseline --matrix grid.json --gpu-count 1 --name lr-sweep --output plan.json
ai-experiment batch submit --file plan.json --output receipt.json
ai-experiment batch status --file plan.json
```

- 默认 `--mode queue`，生成 6 个任务；`--mode start` 请求立即运行，资源不足时可能部分提交后停止。
- `batch plan` 只展开并校验，不启动训练。保存完整规范化参数、代码选择、任务名和固定请求 ID。单批上限 1000 个任务，空组合无效。
- 提交前检查计划中的 `validation_warnings`；不认识的覆盖字段可能被规范化移除，不能只看校验没有 errors 就认定意图已实现。
- 共享覆盖值可重复传 `--set KEY=VALUE`。每个矩阵维度是候选值数组；逐层参数的一组列表值必须再包一层，如 `{"width":[[64,128],[128,256]]}`。所有维度取笛卡尔积。
- 不想取笛卡尔积时用 `--cases cases.json`（与 matrix 互斥），例如：

```json
[
  {"name":"small","set":{"learning_rate":0.001,"seed":0},"gpu_count":1},
  {"name":"large","set":{"learning_rate":0.0003,"seed":1},"gpu_count":2}
]
```

- 可以用 `--parameters parameters.json` 代替 preset。计划冻结的是参数与代码选择，工作树/分支内容仍可能在实际提交前改变；要求代码完全可复现时用确定的 commit 指定 `--ref`。
- `batch submit` 用一条 SSH 会话检查整批参数，并按计划顺序逐项提交；上一项收到回执后才发下一项。训练何时并行仍由调度器决定。任一参数无效时不提交新任务；遇到断线保留已确认项和原请求 ID，不在同一调用中换连接重发。旧远端代理必须更新才能使用该能力，不回退成多次连接。
- 断线后保存原计划，先 `batch status --file plan.json`，再用原计划继续提交。已经确认存在的任务会复用结果，不重新读取已变化的 preset。`not_observed` 或 `unknown` 不能证明远端从未接收，并会返回非零退出码；不要重建计划、换 ID 或改参数后把它当作原任务重试。
- `receipt.json` 是执行结果，不是计划。已有文件默认拒绝覆盖，换文件名或在确需覆盖时加 `--force`；结果文件不能覆盖输入计划。

## 批量定位历史

```text
ai-experiment batch select --search lr-sweep --status failed --output selection.json
ai-experiment batch select --tag obsolete --source remote --where seed=0 --output selection.json
ai-experiment batch select H1 H2 H3 --output selection.json
```

过滤器之间为 AND；多次 `--tag` 要求全部标签，多次 `--where KEY=VALUE` 要求全部参数匹配。`--where` 使用 JSON 数字/布尔/数组或字符串，查找顺序为顶层参数、training、runtime。还可用 `--project P`、`--visibility archived`。显式 ID 与过滤器不能混用。

无筛选条件会拒绝；只有明确 `--all` 才选全部（包括隐藏/跟踪记录）。普通筛选不含隐藏记录，需 `--all` 或指定对应 visibility。`--limit` 仅用于发现；有更多匹配项时返回 `truncated:true`，不能用该截断结果执行整理或删除。空选择也不可执行。先确认数量、名称和 source，再继续；后续操作只处理清单里的固定 ID，不重新匹配搜索条件。

## 批量归档、隐藏、恢复

```text
ai-experiment batch archive --file selection.json
ai-experiment batch remove --file selection.json
ai-experiment batch restore --file selection.json
```

这些动作只整理历史列表、保留文件。执行前核对全部记录来源仍一致。`remove` 不停止运行、不清理磁盘，不等于永久删除。

## 批量删除文件

```text
ai-experiment batch delete --file selection.json --scope local --dry-run --output deletion.json
ai-experiment batch delete --file deletion.json --yes --output deleted.json
```

1. `--dry-run` 预览全部固定记录，返回具体路径、大小、范围与后端确认令牌，不删文件。任一项失败，返回的报告不能直接执行删除。
2. 核对用户授权包含这些目标和范围，再用 `--yes` 执行保存的 **deletion.json**；不能直接执行 selection.json。
3. local 删除工作台缓存（不删本地导入原目录），remote 删除远端实验文件，both 删除两端。执行不允许改变保存的 scope。
4. 预览约 120 秒有效，执行前整批检查活动任务、来源和过期状态；实际删除仍由后端逐项检查 token 和文件指纹。过期需重新预览并检查，不自动刷新授权目标；大批预览过慢时缩小批次。
5. 文件变化、远端错误等仍可能造成部分完成。查看 deleted/failed/not_attempted；`may_have_deleted:true` 表示失败项也可能已删部分内容。先核实状态，不宣称“失败所以什么也没删”，不对剩余目标盲目重试。

此处操作的是历史文件/记录；运行和队列的停止、取消仍用 `run stop`、`queue remove`，不能用历史清理代替。
