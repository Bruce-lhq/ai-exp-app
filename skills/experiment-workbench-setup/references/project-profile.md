# Describe any training entrypoint

The project root contains `workbench.project.json`. A file in the working tree is used for working-tree selection; commit it before selecting a Git revision that must contain it. Alternatively a project can supply `config.integration` through the local API. A submitted run keeps its selected code snapshot, parameters and profile.

## Minimal explicit profile

Translate the project's real invocation into tokens. This example is for a hypothetical program, not a required file name or framework:

```json
{
  "version": 1,
  "command": ["{python}", "optimize_image.py", "--output-dir", "{run_dir}"],
  "parameters": [
    {"name": "image_width", "type": "integer", "default": 16, "flag": "--image-width"},
    {"name": "learning_rate", "type": "number", "default": 0.001, "flag": "--learning-rate"},
    {"name": "method", "type": "string", "default": "adam", "flag": "--method", "choices": ["adam", "sgd"]},
    {"name": "augment", "type": "boolean", "default": false, "flag": "--augment", "action": "store_true"}
  ],
  "environment": {}
}
```

Read the actual output argument or environment variable from source. Do not invent `--output-dir`, `--run-dir`, or a required data directory. A program without CLI parameters can declare `"parameters": []`. An executable or module invocation is also valid. A distributed project can use a command such as `[{python}, -m, torch.distributed.run, --standalone, --nproc-per-node={gpu_count}, entry.py]`, with every item represented as a JSON string; only use it when the project supports distributed launch.

The profile supports:

| Field | Meaning |
| --- | --- |
| `command` | Nonempty argv array; the executable must exist in the selected environment. No pipes, redirects, shell expansion or shell command strings. |
| `parameters` | Explicit definitions with `name`, `type`, `flag` or `flags`, and optional `default`, `choices`, `nullable`, `required`, `group`, `help`, `constraints`, `action`. Types are `integer`, `number`, `boolean`, `string`, or `number_or_choice` (arbitrary finite numbers plus listed string choices); actions are `store`, `store_true`, `store_false`. |
| `parameter_style` | `cli` by default; `json` writes the training parameter object to `{parameter_file}` instead of appending flags. |
| `environment` | String-to-string variables for this command. No credentials; use the host's existing authentication mechanisms. |
| `controlled_parameters` | Names supplied by the profile's command and excluded from the editor, preventing duplicate output/resume arguments. |
| `entrypoint`, `parser_function` | Optional isolated argparse discovery when explicit parameters are omitted. Use only a reviewed parser; prefer explicit definitions for a newcomer. |
| `runtime.workers_parameter` | Optional GPU process-count parameter name, only when the project's actual semantics match; a data-loader worker count is not a GPU count. |

Command/environment placeholders are `{python}`, `{run_dir}`, `{gpu_count}`, `{gpu_ids}`, `{project_dir}` and `{parameter_file}`. `{project_dir}` points to the selected code snapshot; dependency environments and datasets should live outside snapshots. Literal braces must be doubled. Other placeholders fail validation at launch. Do not put `{resume}` in a fresh-run command.

For JSON config programs:

```json
{
  "version": 1,
  "command": ["{python}", "entry.py", "--config", "{parameter_file}", "--results", "{run_dir}"],
  "parameter_style": "json",
  "parameters": [{"name": "epochs", "type": "integer", "default": 3}]
}
```

## Metrics and files

The canonical run directory contains `args.json`, `metrics.jsonl`, and `train.log`. Metrics may use any finite numeric metric name. Emit one JSON object per line, preferably with an explicit axis, for example:

```json
{"step": 1, "tokens_seen": 1000000, "elapsed_s": 2.5, "loss": 0.8, "accuracy": 0.73}
```

Use `tokens_seen` only for genuine token counts, never rename image/example counts into tokens. Choose `step` for those projects. Do not synthesize unsupported metrics or treat a missing metric as zero. The workbench captures command output and records submitted arguments; to show live curves the training program must emit readable numeric observations into the run directory. Minimal project-owned logging integration is preferable to parsing arbitrary prose.

### Progress and ETA (Zero-Config + `progress.json`)

Do **not** add per-project ETA parsers to the workbench. New tasks automatically get ETA through the workbench's 4-tier engine:

1. **Best for multi-stage / custom tasks**: atomically write `{run_dir}/progress.json` (pass `attempt_id` from `os.environ.get("AI_EXP_ATTEMPT_ID")` when available):
   - Single counter: `{"done": 320, "total": 1000, "unit": "step"}`
   - Multi-stage weighted: `{"stages": [{"name": "train", "weight": 0.8, "done": 50, "total": 100}, {"name": "eval", "weight": 0.2, "done": 0, "total": 10}]}`
   - Direct ETA: `{"eta_seconds": 1420, "label": "Stage 3/5"}`
2. **Zero-config metrics**: logging `step`/`epoch`/`samples_seen` in `metrics.jsonl` alongside `max_steps`/`epochs`/`total_samples` in `args.json` (or `total_steps` inline) automatically produces whole-run ETA.
3. **Zero-config logs**: standard `tqdm` bars, `ETA:`/`remaining:`, and `Step X/Y` / `Epoch X/Y` in `launch.log`/`train.log` are parsed automatically as phase-local ETA.
4. **History fallback**: silent black-box runs fall back to the median duration of recent completed runs of the same project.

For existing CSV/nested JSONL, create a separate normalized import directory. Copy relevant non-secret `args.json` and log files if available; do not alter originals. Create a field-map JSON, such as `{"step":"iteration","loss":"train.loss"}`, and run:

```bash
python3 scripts/normalize_metrics.py --input /path/to/original.jsonl \
  --output /path/to/normalized-run/metrics.jsonl --map /path/to/field-map.json
```

CSV uses its column names in the field map. Numeric strings are accepted; invalid/nonfinite values are reported and omitted. Existing output is refused unless `--overwrite` is explicit. Unit changes require an inspected conversion rather than a misleading rename. This helper converts a snapshot; it does not add live logging to the trainer.

## Inspect and integrate strict resume

Review checkpoint writing and reading, not merely the presence of `latest.pt`. Locate which functions restore:

- Model parameters and buffers.
- Optimizer state, including momentum/adaptive accumulators and optimizer-step counters.
- Scheduler state and learning-rate position.
- Random-number generators used by the project, including relevant CPU/GPU generators.
- Data iteration/sample cursor, sampler state, or another mechanism reproducing the training position.
- Code/model/data configuration and GPU/world-size compatibility requirements.

Account for the actual project: an explicit constant learning rate may have no scheduler object but still requires proof that its schedule/position is unchanged; deterministic replay can replace a stored cursor only when that behavior is demonstrated. Reuse existing strict validation routines where possible. If the save path lacks required state, report exactly what is missing. If source inspection is inconclusive, report “needs verification”, not “unsupported”. A complete existing implementation should be connected instead of disabled because its format differs from another project.

The workbench's declarative resume profile is:

```json
{
  "checkpoint": "checkpoints/latest.bin",
  "flag": "--checkpoint",
  "validator": ["{python}", "verify_resume.py", "{checkpoint}", "{request}"]
}
```

Put this object under top-level `resume`. Paths are examples. The core pins one file and preserves its extension. For multi-file or directory checkpoints, the Agent must wrap the project’s actual save/restore format: produce an atomic canonical archive containing all required state, validate its contents and identities, and restore it to a dedicated staging directory before invoking the native loader. Keep the original checkpoint files. Do not pin only a pointer while leaving its mutable shards outside the fixed checkpoint. `checkpoint` is a relative file under the run directory. `flag` appends the pinned checkpoint to the base argv; alternatively `resume.command` can provide a full resume argv with `{resume}`. The validator receives a checkpoint and request JSON. Both phases include `checkpoint_path`, `phase` and `snapshot`; only the `validate` phase contains proposed `training` and `runtime`. In `preview`, recover those values from the checkpoint rather than requiring missing request fields. Read the implementation's `remote/ai_exp_remote/resume.py` before writing a verifier to keep its exact request/response contract aligned.

The verifier must return a JSON object on stdout, including `strict`, `compatible`, `verified_state` with `model`, `optimizer`, `scheduler`, `rng`, `data_position`, restored `training`, `runtime.gpu_count`, and `errors`. Include `tokens_seen` only if the project tracks tokens; a non-token project may return `step` for its genuine training position. Do not invent token counts from samples, epochs or steps. These are evidence-backed conclusions, not constants. Inspect the actual trusted checkpoint and proposed configuration; fail with useful errors when state is missing or incompatible. Keep diagnostic messages on stderr. Do not deserialize checkpoints from untrusted sources.

Where authorized, verify by a tiny uninterrupted run versus a stopped-and-resumed run using identical seeds/configuration. Compare training counters, optimizer/scheduler state and next-step results according to the project's determinism guarantees. Use dedicated outputs and available resources, leaving existing work untouched. If resources are not authorized, retain the project-specific verifier and clearly distinguish source-verified capability from a runtime test still pending.

## 接入物理 GPU 迁移

调度层的 `run reconfigure --gpu-ids` 不限定项目。检查项目真实恢复能力：训练复用严格 `resume` 验证器并返回 checkpoint 的 step/token；评估或增量处理用 `reconfigure` 验证器核对输入、代码、已完成结果，并确认原命令能原位继续。对没有保存状态的程序，不可承诺无损热迁移，也不可默认重跑。具体声明和验证收据见 `docs/project-integration.md` 的“同卡数物理 GPU 迁移”。如需要补恢复实现，创建新代码快照并显式使用 `--refresh-code`，保留原快照；不要修改已经运行的快照来掩盖代码变化。
