# 云端文件元数据检索

按文件名、路径、类型、大小和修改时间定位云端文件，用 `files`，无需写扫描脚本或 SSH 查询。这里只搜索元数据，不读取文件内容、不下载原文件，也不删除文件。

## 首次建立索引

明确扫描目录；多个 `--root` 取并集，再减去 `--exclude` 指定的目录范围。默认递归，不沿目录符号链接继续扫描。路径使用云端绝对路径，不默认扫描系统根目录。

```text
ai-experiment files index --root /work/projects --root /work/runs --exclude /work/runs/cache --json
```

默认跳过子目录名为 `.venv`、`__pycache__`、`.git`、`node_modules` 的整个子树，避免依赖包中的同名源码占据搜索首屏；实际跳过的绝对路径列在 `internal_excludes`。其他隐藏目录和数据集缓存照常扫描。需要依赖或版本库文件时，建索引或刷新时加 `--include-all`；用户的 `--exclude` 仍然生效：

```text
ai-experiment files index --root /work/projects --include-all --exclude /work/projects/demo/private --json
```

只将 `.venv` 等目录本身指定为 `--root` 时会扫描该根目录，但它内部的四类子目录仍默认跳过；需要全部内容时加 `--include-all`。多个 root 会先合并为最外层目录，不能通过额外重复一个内层 root 取消默认排除。`--exclude` 必须是云端绝对路径，排除该路径及其整个子树，不接受目录名或 glob。

默认排除只对新建或刷新索引生效，旧索引保留原来扫描到的所有内容，离线查询不会悄悄减少范围。已有索引可在 `find` 时追加 `--exclude` 离线降噪，无需重建或连接。`find --include-all` 必须配合 `--refresh`，因为离线查询无法恢复未扫描的文件；包含依赖的新索引建好后，普通 `find` 就能离线读取它们。

命令在云端托管扫描，前台阻塞到元数据完整回传并导入本地，再返回 `snapshot_id`、`scanned_at` 等摘要。首次扫描或刷新可能较慢，不能保证秒级完成。有可靠 bg 唤醒时，用 `--background` 提交后立即由 bg 执行 `files wait TASK_ID --json`；没有则前台等待。这里必须用专用 `files wait` 完成索引导入，不能换成 `task wait`；其余遵循[后台唤醒流程](run-wait.md#pi-的后台唤醒)：

```text
ai-experiment files index --root /work/projects --background --json
ai-experiment files wait TASK_ID --json
```

使用 `files wait` 等待后台索引完成，不自行 SSH 查询、循环调用状态命令或 sleep。执行中断后保留原任务 ID。已完整收到索引后重复 wait 只校验并导入本地结果，不连接云端。只有完整回传的索引会用于搜索；传输未完成时不要把已有部分文件当作可用索引。完整回传不代表扫描没有缺漏，仍需检查 coverage_complete。

## 在本地搜索

`find` 默认离线查询已经导入的索引，不连接云端。没有索引时会明确提示先运行 `files index`；不会为了查询自动扫描全盘。

```text
ai-experiment files find --root /work/runs --exclude /work/runs/cache --name '*checkpoint*' --type file --json
ai-experiment files find --index SNAPSHOT_ID --path '*/outputs/*.json' --limit 100 --offset 0 --json
ai-experiment files find --root /work/runs --exclude /work/runs/cache --min-size 1048576 --modified-after 2026-11-07T00:00:00+08:00 --json
```

`SNAPSHOT_ID` 来自索引或查询结果；后台扫描完成导入后，原任务 ID 也是该索引的 snapshot_id。未指定 index 时，从同一云端连接的索引中选择最新且扫描范围能覆盖查询范围的一份，不拼接多份索引；未指定 root 时选择最新索引并使用其原始范围。`--index` 固定选择指定索引，可以单独使用。显式给 root 时，要保留该范围中原先用户指定的 `--exclude`；否则等于请求未扫描区域，会明确报错。`internal_excludes` 始终沿用该索引记录，不能离线取消；请求其中的目录作为 root 也会报错。需扩大范围时建立新索引，不能把报错解释成文件不存在。

| 参数 | 含义 |
|---|---|
| `--name GLOB` / `--path GLOB` | 区分大小写的文件名／路径通配模式；保留为一个参数，避免本地 shell 展开 |
| `--type` | `file`、`directory`、`symlink`、`other` |
| `--min-size` / `--max-size` | 非负整数，单位 bytes，包含边界 |
| `--modified-after` / `--modified-before` | 修改时间，包含边界；建议用带时区的完整 ISO 8601 时间，如 `2026-11-07T00:00:00+08:00`；仅日期 `2026-11-07` 按 UTC 零点解释 |
| `--limit` / `--offset` | 默认返回 100 条，按精确路径升序，offset 翻页；可扩大 limit |

筛选结果包含 `items`、`total`、`truncated`、`scope`、`coverage_complete` 和 `errors`，并标明索引身份及时间。`internal_excludes` 包括扫描器自身的临时目录和实际跳过的四类子目录；`coverage_complete:true` 仅表示扣除 `scope.excludes` 和 `internal_excludes` 后扫描完整，不代表被排除区域没有文件。`limit` 只限制本次展示，本地保留全部已索引元数据；`total` 是此索引中符合当前筛选条件的总条数，不受 limit/offset 影响；`truncated:true` 表示当前页之后还有结果。例如 `total:3400`、`items` 只有 6 条且 `truncated:true`，不是只找到了 6 条。分页时固定 `--index SNAPSHOT_ID` 和筛选条件，用 `--offset` 继续读取，无需重新扫描。未给 `--root` 时，额外的 `--exclude` 在索引原始排除范围上追加。

`items` 中每条记录的字段如下；不要按 `size` / `mtime` 取值，它们不是此接口的字段名：

| 字段 | 含义 |
|---|---|
| `path` / `name` / `type` | 精确云端绝对路径／文件名／类型 |
| `size_bytes` | 整数字节数，来自 `lstat().st_size`；目录值不是子树总大小，统计文件大小时加 `--type file` |
| `modified_at` | Unix epoch 秒，数值可含小数；不是毫秒或 ISO 字符串（筛选参数仍使用 ISO 8601） |
| `modified_iso` | 同一修改时间的 UTC ISO 8601 字符串，以 `Z` 结尾；极端时间超出可表示年份时为 `null`，原始 `modified_at` 仍保留；旧索引也提供此字段 |
| `link_target` | 符号链接保存的目标路径；其他类型为 `null` |

## 明确需要最新结果时

```text
ai-experiment files find --root /work/runs --exclude /work/runs/cache --name '*checkpoint*' --refresh --json
```

`--refresh` 必须显式给 `--root`，不能与 `--index` 同用；它前台完成新扫描和导入后再搜索，无旧索引时也可使用。刷新不是本地轮询。

报告索引时间、查询范围、匹配总数及是否截断。`coverage_complete:false` 或 `errors` 表示扫描有缺漏，可能来自无权读取或扫描期间文件变化；仍返回已索引结果，但退出码为 3，不能据此断言未找到的文件不存在。`error_count` 是错误总数，`errors` 最多展示 100 条。即使完整索引也仅表示扫描当时看到的元数据，不保证文件当前仍在、大小未变或能读取。
