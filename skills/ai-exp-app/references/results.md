# Project results and training summary

Use `run results RUN_ID --json` for project-owned `results.json`, the last 50 lines of `metrics.jsonl` (at most 256 KiB), and `run.json`. This is one fresh cloud read, not `history metrics` and not a wait operation. Do not write a managed script just to read these files.

For comparison, use `run results RUN_A RUN_B RUN_C --json --output results-batch.json`. Up to 100 distinct IDs; duplicates are removed in first-occurrence order. Each cloud host receives one batch RPC, not one connection per run. A single distinct ID keeps the original response shape; multiple IDs return `items` in input order, `complete`, and `error_count`. Each item contains its run_id and the normal result, or an `error` object with code/message. One failed host or unknown ID does not discard other results. Responses are bounded to 32 MiB per host; explicit `RESULT_BATCH_LIMIT` items can be retried in a smaller batch. This is retrieval, not cross-run averaging.

- `run results RUN_ID --task copa --json` selects the exact key in `results.json.tasks`, including names with `/`. It preserves nested/split fields and `n_fit`; choose the scientific aggregation explicitly. No automatic averaging or flattening.
- `run results RUN_ID --raw --json` returns source `text` instead of parsed `data`, in the same metadata envelope. Cannot combine with `--task`.
- `run results RUN_ID --json --output results-snapshot.json` saves the response locally. Re-read/filter that file for another analysis without connecting again. Save the full response before narrowing `--task` if other task names may be needed.

Response: `run_id`, `path`, and `files` keyed by filename. Each file has `status: ok|missing|error`. Check it even when the command exits 0; a run may not have produced a file yet. Malformed or oversized JSON is reported, not silently treated as an empty result. JSON files are limited to 8 MiB each; use a managed extraction task for larger files. `metrics.jsonl` retains valid records and reports `invalid_lines` relative to its returned tail.

Missing source files return `status:missing, reason:file_missing`. A run not yet assigned a directory returns `reason:run_directory_unavailable`. Missing `--task` keys return `status:missing, reason:task_missing`, with `requested_task` and `available_tasks`; these are normal reads with exit 0, never HTTP 502. A malformed source remains `status:error`, not a missing task. Exit 2 means invalid input/unknown run ID; exit 3 means a request/connection/batch-size failure; other API rejections retain exit 4. Batch `error_count/complete` describe request-level errors, not per-file presence/validity—always inspect each file. The exit-code table in run-wait.md applies to waiting, not result retrieval.

Project-specific aggregation belongs in a versioned project tool (for example LoRA-eval's canon.py): invalid batch exclusion, attempt unions, n_fit gates and scientific labels must be explicit there. Feed the saved batch snapshot to that tool when supported; do not invent these policies in the generic CLI or silently change them between analyses.

Metadata uses `size_bytes` for the full source size at read start, `returned_bytes`, `offset_bytes`, `truncated`, `sha256`, `sha256_scope: returned_bytes` and `changed_during_read`. Hashes cover original bytes before JSON parsing or task selection: full JSON files, but only the returned metrics tail. They do not hash the reformatted JSON envelope. `encoding_errors:true` means raw text contains replacement characters for invalid UTF-8 (the hash still covers source bytes); parsed mode rejects it. Files are read independently, not as one atomic cross-file snapshot. If a file changed during reading, do not claim a stable snapshot; wait for completion when stability matters.

`run show RUN_ID --json` includes cached `training`: `tokens_seen`, `target_tokens`, `step`, `loss`, `ppl`, `eta_seconds`, `tokens_per_s`, `val_count`. Missing/unreliable values are null. Loss and ppl come from the latest training record, not validation or a calculation from loss. `val_count` counts validation records in the current attempt. For token-budget runs, ETA and throughput share the monitor's timing interval. For TRACE runs without a token target, ETA uses the median of up to three completed training-and-evaluation stages in the current attempt. A slower ongoing stage uses the longest of those samples. Once it exceeds that time, ETA is null until the next stage completes. For any other/new project, the workbench automatically falls back through its 4-tier universal ETA engine: (1) explicit `{run_dir}/progress.json` (`done`/`total`, weighted `stages`, or `eta_seconds`), (2) generic `metrics.jsonl` + `args.json` (`step`/`epoch`/`sample` targets), (3) zero-config `launch.log`/`train.log` (`tqdm`, `ETA:`, `Step X/Y`), and (4) historical median duration of matching completed runs. Terminal ETA is null. Use `run wait` for completion; do not poll show/results.

`run list` and `run show`, including `--compact`, return `run_id` and the compatible `id` alias. Submission, wait and result commands take `run_id`.

## Result matrix

**For AI inspection, always start with `ai-experiment matrix overview [--cached] [--problems] [--full]`** (supports optional `--task`, `--model`, `--scale`, `--base-model`, `--json`). It renders all dimensions in one compact summary with an `ATTENTION / PROBLEMS` section at the top (`FAIL`, `STOP`, `STALE`, `NO_STAR`, `MISS_TEST`, `WARN`), avoiding the ~300 KB raw JSON dump of `matrix show/cached --json`.

To publish a single managed run, write a compact `matrix.json` at the top level of its output directory. Use an atomic file replacement as scores arrive. Normal History synchronization caches files up to 2 MiB, and the main Matrix combines these summaries across registered machine profiles, including while disconnected. Archives remain included. Removing a History source removes its contribution. Older remote agents can pick up this file after upgrading the agent and syncing the history.

To publish a collection of results at once, run `ai-experiment matrix import matrix.json` in the main desktop workspace. This replaces the imported base snapshot in one transaction. Read or export the merged catalog with `ai-experiment matrix show --json [--output matrix.json]`.

The main workspace saves the consolidated scores, configuration choices and last observed activity to SQLite after reading the matrix. `ai-experiment matrix cached --json` reads this local copy and its save time without accessing any machine. Matrix also keeps a copy in the browser for reopening the page while the local service reconnects. A machine whose source is unavailable retains its last observations while other machines continue updating.

```json
{
  "version": 1,
  "tasks": [{"id":"benchmark-a","label":"Benchmark A","orders":["forward","reverse"]}],
  "models": [{"id":"seq-lora","label":"SeqLoRA"}],
  "scales": ["r8"],
  "records": [{"split":"dev","seed":42,"task":"benchmark-a","order":"forward","model":"seq-lora","scale":"r8","param":"baseline","lr":0.0001,"metrics":{"AA":81.25},"source":"run-123/results-dev.json"}],
  "defaults": [{"task":"benchmark-a","model":"seq-lora","scale":"r8","param":"baseline","lr":0.0001,"preferred":true}]
}
```

List task orders in protocol order with the primary order first. Each observation is one task suite, order, model family, scale, non-LR configuration (`param`), LR, split and seed (plus optional `base_model`, defaulting to `"Llama-3-8B-Instruct"` when omitted). Keep the same `param` across its LR trials. By default, seeds are `(42, 43, 44)` (with dev using `42`) and finite percentage-point metrics are keyed by `AA`, `BWT`, `FT` or `AFR` (with dev using `AA`). A new experiment domain can optionally declare custom `"base_models": [{"id":"T5-large","label":"T5-large","protocol":"O-LoRA (bs=8)"}]`, `"metrics": [...]`, `"dev_metrics": [...]`, `"seeds": [...]`, and `"dev_seeds": [...]` on the `Catalog` (`version: 1`) without modifying workbench code; defaults and stars are scoped per `base_model`. Record each observation's run or artifact in `source`. Optional `metric_notes` maps metric keys to project definitions.

Publish a default only after the dev search establishes the selected LR. Multiple non-LR configurations can each have a default. Use `preferred: true` to identify the configuration for a family at each task and scale. An absent selection can still contribute observations to the LR view. Repeated observation identities, multiple LRs declared for one default, and competing preferred configurations fail validation.

Across sources, equal observations contribute once. Complementary metrics are combined. Conflicting scores or selected LRs leave their respective cells empty. Conflicting metric definitions hide that metric. The base snapshot supplies display names and native task-order lists first, followed by configured workspaces and history IDs. An incompatible order list excludes only the affected task from that source. Check `warnings` on the merged snapshot for source conflicts and invalid cache files.

Version 1 also accepts optional `activity` and `unavailable` arrays. They can come from a base import or a run’s History fragment. An activity binds a cell to its exact registered machine name and scheduler run ID. Use an LR when the run identifies a concrete trial. An unavailable declaration applies to a task suite, family and scale, optionally narrowed to one non-LR configuration. Give the protocol reason.

```json
{
  "activity": [{"task":"benchmark-a","model":"seq-lora","scale":"r8","param":"baseline","split":"dev","seed":42,"order":"forward","lr":0.0001,"machine":"worker","run_id":"run-123"}],
  "unavailable": [{"task":"benchmark-b","model":"orthogonal-adapter","scale":"r138","reason":"Required orthogonal subspace exceeds the projection dimension."}]
}
```

The Matrix resolves activity on read. The machine’s regular workbench refresh saves the scheduler’s run IDs, statuses, source and check time. A disconnected machine or sample older than 120 seconds retains the last confirmed status and its Unix `checked_at` with `stale:true`. The last observation persists across restarts. A new source or execution attempt must establish its own state. A cell with no observation returns `unknown` (awaiting confirmation). Status fields copied into a result file cannot establish current activity. Native `starting` maps to `queued` and `paused` maps to `stopped`.

For a sequential group, publish a trial’s observed `slot` (`current` or `waiting`) and `observed_at` in Unix seconds. While its parent is running, a slot observation is fresh for 120 seconds; an older one retains its confirmed value and observation time with `stale:true`. A publisher can additionally declare the exact `lane`, `marker` and zero-based `position` together so a recognized progress log can identify the group’s current trial. All markers for the same active machine/run are resolved together. A confirmed past marker has status `completed`. Queued or terminal scheduler states apply directly. The score itself still requires a measured metric in `records`.


### Submit one learning rate

`matrix targets` lists the device-specific project capabilities. Use `matrix configure-target MACHINE PROJECT_ID --capabilities FILE` to register a project's code selection, supported rows, and optional `field_map` (mapping Matrix coordinates `task/model/scale/param/split/order/seed/lr` to project-specific training argument names; defaults map `task -> benchmark`, `model -> method`, and keep the rest unchanged). Each row declares task, model, scale, non-LR param, split, orders and seeds. A test row also requires the exact learning rate from its selection lock.

In the LR view each row has a + button (supporting comma-separated multiple candidate learning rates and one-click full test seed/order matrix completion). The same operation is available as `matrix submit FILE` (accepting either one trial object or `{"items": [...]}` for atomic batch validation and queueing). Each request needs a stable `request_id`, `machine`, `task`, `model`, `scale`, `param`, `split`, `order`, `seed` and positive numeric `lr`. The desktop saves requests locally before connecting and submits them to the normal single-GPU queue. Use `matrix request REQUEST_ID` for the receipt. Retry an uncertain outcome with the same file and ID. Opening another page or changing the selected machine leaves the saved request in progress.

Legacy posttrain-v2 sweep and paired GPU grid publications can sync in the background. The project installer registers machine, project, run and format in the primary workspace’s `matrix-sources.json`. A run also needs declared Matrix coordinates. The collector requests up to twelve compact files per machine per pass, using file stamps to transfer only changes. The scheduler independently verifies the run directory, project and attempt. The local store retains validated scores, grid winners and the last observed next learning rate across disconnects and restarts. An unchanged file does not advance that trial’s observation time. A measured point marks the corresponding trial complete even while its parent sweep continues. A missing or invalid file leaves the last measured values in place.


### Choose a displayed learning rate

Select the star on a concrete LR candidate in the Matrix. The same action is available with `matrix star FILE` and `matrix unstar FILE`. The JSON contains `task`, `model`, `scale`, `param`, and `lr`. The LR must have a registered dev trial or a measured dev AA for this configuration. Each configuration has one star, shared across seeds, orders, and splits. The most recently starred parameter configuration represents its family in model rows. Clearing a star restores the eligible project default. Stars affect display only. Formal experiments continue using their validation selection locks.

The legacy posttrain-v2 adapter publishes default learning rates only for a validated, explicitly closed sweep or a formal selection lock. A new dev trial outside the closed search supersedes its display default until a new selection is made. Individual scores remain available on the LR axis.

For a sequential posttrain-v2 dev grid with one physical GPU lane, a launch project can declare `"matrix": {"format":"posttrain-v2-lanes","lane":"4","param":"默认配置"}` in its `workbench.project.json`. The equivalent primary workspace registration uses the same fields plus `machine` and `project_id` in the `projects` array of `matrix-sources.json`. Each future managed submission for that project is discovered by its real scheduler run ID. The frozen project’s `trials.json` supplies the benchmark, method, scale, order, candidate index and learning rate for each row. The adapter is specific to dev seed 42. The remote reader verifies the file against the scheduler’s frozen snapshot digest and projects the queue immediately after acceptance. During execution it reads the matching `gpu-N.json` and the run’s exact per-candidate progress lines. General-purpose projects can instead publish the version-1 `matrix.json` catalog in their run directory.
