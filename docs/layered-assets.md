# 实验分层资产规范（版本 1）

本规范将一次机器学习实验体系拆分为职责正交、可独立分享的 10 个分层，彻底解耦工作台程序、个人状态、机器环境、实验代码、评测协议、方法配置、实验计划、大资源实体、工作台适配与实验产物。

## 1. 十层模型与多项目归属

| # | 层名 | 多项目作用域 | 职责与内容 | 默认可分享 |
|---|---|---|---|---|
| 1 | `app` | 全局唯一 | 通用工作台程序本身（`ai-exp-app` 源码/桌面端/remote agent） | 是 |
| 2 | `state` | 全局唯一（按项目/机器索引） | 个人工作台状态（SQLite、SSH 凭据、run-wait 回执、任务记录、收藏/视图、日志） | **否** |
| 3 | `env` | 两级合并（机器全局 + 可选项目覆盖） | 环境绑定（隐藏目录 `.env/`，默认 gitignore）：逻辑资产 ID → 真实路径、Python/CUDA/缓存目录、私密环境变量 | 否（可导出脱敏模板） |
| 4 | `code` | 每项目独立 | 实验核心代码（训练/评测引擎、算法、测试、依赖声明），零路径硬编码、零工作台依赖 | 是 |
| 5 | `task` | 每项目独立（可跨项目挂载） | 任务与评测协议（benchmark 规则、划分策略、prompt、scorer 锁与评测指标） | 是 |
| 6 | `method` | 每项目独立 | 方法与模型配置（算法/结构/参数规模定义，如 `model.json`、`models/*.json`） | 是 |
| 7 | `plan` | 每项目独立 | 实验计划（具体 sweep/cell/seed/矩阵计划，如 `plans/*.json`、presets） | 是 |
| 8 | `assets` | 跨项目共享池 | 只读大资源实体（`assets/data/` 数据集与冻结 manifest、`assets/weights/` 预训练底座权重），由逻辑 ID + sha256 锁引用 | 按需独立分发 |
| 9 | `workbench` | 每项目独立 | 工作台适配层（`workbench.project.json`、`workbench.preview.json`、`matrix_candidate.py`），不侵入 `code` | 仅给工作台用户 |
| 10 | `artifacts` | 每项目独立 | 实验产物与研究输出（runs 的 logs/metrics/checkpoints、`matrix.json`、`evidence/`、`reports/`、`docs/`） | 按需分享 |

## 2. `layer.json` 自描述契约（零跨层泄露）

每个可独立分享的层目录根目录包含一个极简 `layer.json`：

```json
{
  "schema_version": 1,
  "layer": "task",
  "id": "posttrain-v2-benchmarks",
  "name": "CA Posttrain v2 Benchmark Protocol",
  "requires": {
    "assets": {
      "data": {
        "trace-v2": {"sha256": "91a63ca5..."},
        "long-15-v2": {"sha256": "..."}
      },
      "weights": {
        "meta-llama/Meta-Llama-3-8B-Instruct": {"revision": "f27a0590..."}
      }
    }
  }
}
```

**核心不变量**：
1. `layer.json` 只声明**自身身份**与**抽象逻辑资产依赖**，绝不包含其他层的路径、版本或私有配置。
2. `code`、`task`、`method`、`plan`、`workbench` 内不得出现本机/远端物理绝对路径、跨层父目录跳转（如 `../posttrain-v2-data`）或凭据文件。

## 3. `.env/` 运行时契约与两级合并

### 3.1 零工作台锁定
实验代码只认标准环境绑定 JSON（默认查找 `.env/active.json`，支持 `--env-file` 或 `EXP_ENV_FILE` 覆盖）：

```json
{
  "schema_version": 1,
  "profile": "a100-node1",
  "assets": {
    "data": {
      "trace-v2": "/data/posttrain-v2-data/trace-v2-quarantined.manifest.json.gz"
    },
    "weights": {
      "meta-llama/Meta-Llama-3-8B-Instruct": "/models/Meta-Llama-3-8B-Instruct"
    }
  },
  "runtime": {
    "python": "/opt/conda/envs/pt/bin/python",
    "output_root": "/runs/posttrain-v2",
    "cache_root": "/cache/hf"
  }
}
```

不安装 `ai-exp-app` 的合作者只需填写几行 `.env/local.json`，即可直接通过 Python CLI 运行实验。

### 3.2 多项目 × 多机器两级合并
在 `ai-exp-app` 中，环境绑定分为两级：
1. **机器级共享绑定**：`env/<machine>.env.json`（登记该机器上的底座权重、公共数据集、默认缓存与输出根，不含 SSH 凭据）。
2. **可选项目级覆盖**：`env/projects/<project>/<machine>.env.json`（仅覆盖该项目的专属 `python`、`output_root` 或私有资产）。

运行时工作台自动计算 `effective_env = deep_merge(machine_env, project_env)`，并通过 `{env_file}` 占位符注入给 `workbench.project.json` 中的命令。

## 4. 目录布局与按层分享

同一项目开发时推荐将可分享层作为同级子目录放置（自动按约定发现，也支持 CLI 参数指向外部独立目录）：

```text
<project>/
├── .env/            # gitignore；本机/个人环境绑定（绝不分享）
├── code/            # 核心代码 + layer.json
├── task/            # 任务与评测协议 + layer.json
├── method/          # 方法与模型配置 + layer.json
├── plan/            # 实验计划 + layer.json
├── workbench/       # 工作台适配层 + layer.json
└── artifacts/       # 可选；本地汇总结果与报告
```

常见分享组合：
- **导师审查实验设计与实现**：勾选 `code` + `task` + `method`（通常 < 500 KB）。
- **同行复现实验网格**：勾选 `code` + `task` + `method` + `plan` + `env 模板`。
- **同课题组使用工作台接入**：额外勾选 `workbench`。
