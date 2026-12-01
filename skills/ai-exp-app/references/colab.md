# Google Colab 临时运行时接入（实验性）

本功能为**实验性**支持：通过 Google 官方 `colab` CLI（`google-colab-cli`）将 Colab 运行时以 OpenSSH `ProxyCommand` 桥接为工作台机器（`colab-<session>`），复用工作台现有的 SSH 传输、远端代理、调度队列、`run`/`task`/`wait`、舰队总览与历史管理。

## 前置条件

1. **安装官方 CLI**：`uv tool install google-colab-cli`
2. **人工完成一次浏览器登录**：在终端执行 `colab sessions`，按提示完成 Google 账号 OAuth 授权（Agent 或工作台超时时会提示此步骤）。
3. **付费计划或计算单元余额**：根据 Google Colab 服务条款，免费版禁止 SSH / 远程控制等绕过 Notebook UI 的访问方式；需具备 Colab Pro/Pro+ 或正的计算单元（CU）余额。
4. **Ed25519 或 ECDSA SSH 密钥**：Colab SSH 后端拒绝 RSA 密钥，本机须有 `~/.ssh/id_ed25519(.pub)` 或 `id_ecdsa(.pub)`（可用 `ssh-keygen -t ed25519` 生成）。

## 命令列表

```bash
ai-experiment colab status [--json]
ai-experiment colab up SESSION [--gpu T4|L4|G4|H100|A100] [--high-mem] [--runs-root /content/ai-exp/runs] [--keep-on-failure] [--json]
ai-experiment colab attach SESSION [--runs-root /content/ai-exp/runs] [--json]
ai-experiment colab down SESSION [--keep-machine] [--force] --yes [--json]
```

接入成功后，该运行时注册为工作台机器 `colab-<session>`：

```bash
ai-experiment --machine colab-<session> task run -c "nvidia-smi"
ai-experiment --machine colab-<session> project add --name demo --path /content/repo
```

## 约束与注意事项

- **5 个并发 SSH 会话上限**：Colab 每个运行时最多允许 5 个并发 SSH 会话（超出返回 HTTP 429）。工作台会在 `<fleet_root>/colab/ssh_config` 自动生成独立 SSH 配置并启用 `ControlMaster auto` 复用连接，**不会修改 `~/.ssh/config`**。
- **远端文件易失性**：Colab VM 释放后 `/content` 下的所有代码、运行目录与输出将全部丢失。释放前务必先执行 `history sync` 或下载所需产物。
  - 如需持久化保存，可由**人工**先在终端对会话运行 `colab drivemount -s SESSION` 挂载 Google Drive，并在 `colab up` / `colab attach` 时传 `--runs-root /content/drive/MyDrive/...`。
- **空闲回收与计费风险**：长时间无活跃交互或超出运行时最长存活时间，Colab 后端可能回收 VM。实验结束后**务必执行 `ai-experiment colab down SESSION --yes`**（或在舰队页点击「释放运行时」），避免闲置 VM 持续消耗计算单元。
