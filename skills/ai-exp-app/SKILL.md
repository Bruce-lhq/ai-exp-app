---
name: ai-exp-app
description: Use or develop AI Experiment (ai-exp-app). Operate multi-server GPU fleets, experiments, paradigm modes, Matrix evaluations, cloud file search, history, plots and managed cloud scripts via CLI, or modify the workbench/skill itself. Load only the relevant branch.
---

# AI Experiment

**Choose exactly ONE branch by user intent; do not load both:**

- **Develop** (modify/fix workbench UI, CLI, API, transport, scheduler, packaging, or this skill itself) → **stop reading here** and load [development.md](references/development.md) + [source-map.md](references/source-map.md).
- **Use** (operate GPU servers, inspect Fleet/Matrix/Monitor, submit/retry/wait experiments, run cloud scripts, plot/clean) → use the Fast Path below, and load deeper `references/*.md` only when needed.

---

## Use Branch — AI-Native Fast Path (80% of daily ops need no extra docs)

CLI: `ai-experiment` (`--machine NAME` works anywhere before `--`; add `--json` only when structured output is required):

| Goal | One-Line Command |
|---|---|
| **Home / Fleet GPUs** (free cards, remaining GiB, EXT processes, errors) | `ai-experiment fleet [--cached]` |
| **Matrix Overview** (all dimensions + top `ATTENTION/PROBLEMS`: FAIL/STALE/NO_STAR/MISS_TEST) | `ai-experiment matrix overview [--cached] [--problems] [--full]` |
| **Fleet Monitor** (FAILED with auto-extracted log cause + RUNNING + QUEUED) | `ai-experiment monitor overview` |
| **Incremental Retry** (rerun failed/past run by passing only changed fields or `--to-machine`) | `ai-experiment run retry RUN_ID --machine M [--set k=v ...] [--to-machine M2] [--start\|--queue] [--dry-run]` |
| **One-off Cloud Script** (inline Python/Bash, auto `log_tail` on exit, multi-ID wait) | `ai-experiment task run --machine M -c "code" [--background]` / `task wait ID1 ID2...` |

### Deeper Use References (load only for the task at hand)

- Full operations, server profiles, paradigm modes (`pretrain`/`posttrain`), presets, history, plots, cleanup → [operations.md](references/operations.md)
- Wait & background wake-up rules → [run-wait.md](references/run-wait.md)
- Cloud scripts (`task` flags, `--put`, `--project` env) → [tasks.md](references/tasks.md)
- Result files & Matrix schema/submission → [results.md](references/results.md)
- Batch grids & bulk cleanup → [batch.md](references/batch.md)
- Cloud file search → [files.md](references/files.md)
- Private fleet paths, write boundaries & verified Python envs → [local-fleet.md](references/local-fleet.md) / [local-install.md](references/local-install.md)
- Same-GPU async train+eval (`runtime.same_gpu_eval`) → [same-gpu-eval.md](references/same-gpu-eval.md)
- Google Colab ephemeral runtimes (experimental: `colab status/up/attach/down`) → [colab.md](references/colab.md)

### Use Guardrails (Mandatory Routing)

- **ALWAYS route through `ai-experiment` CLI** for every GPU/cloud action — inspecting GPUs (`fleet`), reading/updating Matrix or base models (`matrix`), monitoring/retrying runs (`monitor`, `run`), registering projects (`project`), searching files (`files`), or running ad hoc cloud checks/downloads (`task run -c/--sh`). **NEVER bypass the workbench with raw `ssh`, ad hoc background scripts, direct SQLite queries, or raw `rm`.**
- Never inspect workbench source in the Use branch; never poll status or `sleep` to wait.
- With reliable background wake-up, submit tasks/runs then immediately register `task wait` / `run wait` in background ([run-wait.md](references/run-wait.md)); end the turn if no independent work remains.
