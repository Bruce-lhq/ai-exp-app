# Physical GPU reconfiguration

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
