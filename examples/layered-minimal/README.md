# Layered Minimal Example

这是一个零第三方依赖的最小可运行样板，演示如何按 [实验分层资产规范](../../docs/layered-assets.md) 组织实验项目，使代码、任务协议、方法配置、实验计划、工作台适配与机器环境彻底解耦。

## 目录结构

```text
layered-minimal/
├── code/           # 核心训练脚本 + layer.json（零路径硬编码、零工作台依赖）
├── task/           # 任务与数据协议 + layer.json（仅声明逻辑资产 ID）
├── method/         # 模型/方法超参 + layer.json
├── plan/           # sweep / 实验计划 + layer.json
├── workbench/      # 可选的 AI Experiment 适配层 + layer.json
└── .env.example.json
```

## 不装工作台直接运行

```bash
cp .env.example.json .env/local.json
# 把 .env/local.json 里的 demo-data 填为任意本地文本文件路径
python3 code/train.py --env-file .env/local.json --output /tmp/layered-demo-run
```

## 校验与按层分享（可选使用 `ai-experiment`）

```bash
ai-experiment layer validate examples/layered-minimal --json
ai-experiment layer export examples/layered-minimal --layers code,task,method -o /tmp/share-audit.zip
```
