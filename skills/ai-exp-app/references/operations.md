# AI Experiment operations

Translate the user's intent into `ai-experiment` commands; execute them and report results in the user's language. The user need not write shell commands. Experiment commands and app share the same service, workspace, cache and validation. Do not rebuild existing workflows with SSH, SQL or raw filesystem deletion. For cloud operations without a named command, read [tasks.md](tasks.md) and submit a managed script.

## Start cheaply

Use the installed `ai-experiment`. If `local-install.md` or `local-fleet.md` exists in this directory, read them first for local CLI entry points, private `--machine` write boundaries, and verified Python environments. Do not read workbench source to operate the app. For new installation/project integration, read the checkout's `skills/experiment-workbench-setup/SKILL.md`. For workbench source changes, switch to [development.md](development.md).

Identify registered GPU servers, active runs, failures, or Matrix state first with the compact AI-native overviews (avoid dumping 20–300 KB raw JSON unless explicitly needed):

- **Home / Fleet GPUs** (free cards, remaining GiB, external usage, queue/fail counts): `ai-experiment fleet` (live) or `ai-experiment fleet --cached` (instant offline)
- **Fleet Monitor** (recent failures with auto-extracted log root cause + running + queued): `ai-experiment monitor overview`
- **Matrix Overview** (multi-dimensional score table + top `ATTENTION/PROBLEMS` diagnostics): `ai-experiment matrix overview [--cached] [--problems] [--full]`
- Registered server profiles & paradigm mode (`pretrain` / `posttrain`): `machine list --json` / `config mode --json`

For named servers, pass `--machine NAME` anywhere before `--` on per-machine operations (including `run`, `task`, `files`, `history`, `queue`, `monitor`), then run only the relevant discovery command:

- `ai-experiment [--machine NAME] project list --compact`
- `ai-experiment [--machine NAME] run list --compact --limit 10`
- `ai-experiment [--machine NAME] history list --compact --search TEXT --limit 10`

Experiment submission and management commands auto-start/reuse the local service. `run wait`, `task` and file indexing use the workspace connection settings directly without starting the polling service; `files find` searches imported metadata locally. Go directly to [run-wait.md](run-wait.md), [tasks.md](tasks.md) or [files.md](files.md) for those tasks instead of running discovery commands above. Preserve workspace selection; `--url` is for commands using an existing localhost service. Resolve IDs from results, never guess. `--compact` reduces returned fields; `show` gives detail. Use `<group> <action> --help` for exact flags, and [commands.md](commands.md) only for the task at hand. JSON files/stdin carry complex values; do not invent parameter names.

## Choose the operation

| User intent | Commands |
|---|---|
| Fleet overview / add or update GPU server | `fleet [--cached]` (compact AI summary), `monitor fleet [--cached] --json` (raw), `machine list/show/save/remove`, `monitor smi` |
| Two-stage AI Auto-Heal for failed runs | `heal status`, `heal config --enable/--disable --command CMD --max-retries N`, `heal list`, `heal trigger MACHINE RUN_ID` |
| Switch workbench paradigm (`pretrain` / `posttrain`) | `config mode`, `config mode --set posttrain`, `config mode --file modes.json` |
| Configure / parameter groups | `project schema`, `parameters initial`, `preset list/show/save`, `run validate` |
| Start / queue / resume / incremental retry | `run start/queue/resume`, `run retry RUN_ID [--set k=v ...] [--to-machine M] [--start\|--queue] [--dry-run]` |
| Move an existing run to different physical GPUs, same count | `run reconfigure`, `run reconfigure-status`, `run reconfigure-wait`; read [reconfigure.md](reconfigure.md) |
| Wait for experiment success/failure, with background wake-up | `run wait RUN_ID... --json`; concurrent binding, aggregate result; read [run-wait.md](run-wait.md); no status polling |
| Batch preset runs / locate and clean many records | `batch plan/submit/status`, `batch select/delete/archive/remove/restore`; read [batch.md](batch.md) |
| Cloud script beyond existing commands | `task run [SCRIPT \| -c CODE \| --sh CMD]`, `task wait TASK_ID...`, `task list --compact`; read [tasks.md](tasks.md) |
| Fleet monitoring / failure triage / control / queue move / clear ended rows | `monitor overview` (compact + failure causes), `monitor snapshot [--cached] --json`, `monitor notifications --all-machines --unread`, `run show/log/pause/stop/remove`, `run clear-finished --yes`, `queue list/order/pause/resume/remove`, `queue move R1 [R2...] --to TARGET [--from SRC] [--head]`, `queue start R --gpu 0` |
| Locate cloud files by metadata | `files index/wait/find`; fields: `size_bytes`, `modified_at` (epoch seconds), `modified_iso` (UTC ISO 8601); read [files.md](files.md); `find` is offline unless `--refresh` |
| Historical results | `history list/show/sync/metrics/export` |
| Project custom results / precise training fields | `run results RUN_ID... [--task NAME] --json`, `run show RUN_ID --json`; read [results.md](results.md) |
| Result matrix & single/batch trial dispatch | `matrix overview [--cached] [--problems] [--full]` (compact AI view), `matrix show/cached --json` (raw), `matrix import FILE`, `matrix targets`, `matrix submit FILE`, `matrix star/unstar`; read [results.md](results.md#result-matrix) |
| Charts / comparison tables (single or cross-machine) | `analysis series`, `plot`, `table`, `template`, `view` (accepts `MACHINE:HISTORY_ID` to compare runs across registered servers) |
| Organize / clean | `history rename/update/archive/restore/remove/delete` |
| Connection / cross-device sync | `monitor status --json` (last known) / `doctor --remote` (active probe), `workspace` |
| Layered asset audit, zip sharing & 2-level env bindings | `layer validate PATH [--env-file FILE] [--verify-sha256]`, `layer export PATH --layers code,task,method -o share.zip`, `layer init-env PATH`, `env show/set/export [--target-machine M] [--project P]`, `state migrate` |

## Important semantics

- `monitor status --json` only reads the last known connection state. A successful read does not prove that a new SSH session or submission will succeed.
- On `Session open refused by peer` from SSH multiplexing, stop parallel retries and keep existing request IDs. Check whether owned local `run wait` or `task wait` clients are competing for session slots. If necessary, interrupt only an identified, nonessential local waiter with Ctrl-C, preserve its receipt and exact ID, and restore monitoring by the same ID. Do not restart the shared SSH master or cancel a remote run to free a local slot. Resume submissions serially, and treat only an acceptance receipt as confirmation. A session refusal does not prove a particular server limit, GPU shortage, or storage outage.
- For training, inspect schema/preset, validate the intended parameters, then submit within the user's requested scope. `--set` changes training fields; `--gpu-count` changes allocation. A validation pass does not prove training will succeed.
- **Matrix-aligned experiment naming (`--name`)**: For any Matrix / posttrain experiment submitted via `run start/queue` or `batch plan`, ALWAYS set `--name` to the human-readable Matrix cell format: `{Model} · {Task} · {Scale}[ ({Param})] · {Split} · {Order} · s{Seed} · lr={LR}` (omit `({Param})` for default config, e.g. `SeqLoRA · TRACE · r8 · dev · primary · s42 · lr=3e-4`, or `IncCA (eta=0.04) · Long-15 · r138 · dev · order4 · s42 · lr=1e-3`). Never use internal script codenames, date suffixes, or opaque case indices as the display name.
- Project schema `integration.runtime.gpu_allocation=elastic` enables elastic independent-worker scheduling: `--gpu-count` sets the upper bound, 1 GPU suffices to start, and idle GPUs can join later. Only applies to projects explicitly declaring this protocol.
- Preserve the submission request ID (also printed on stderr). On timeout, call `run request ID`; never blindly submit under a new ID. Retry only the identical request under the same ID. Resume requires the existing checkpoint verification path.
- With reliable background completion wake-up, submit every task/run regardless of duration, then immediately register its matching wait in background: `task run ... --background` → `task wait TASK_ID --json`; `run start/queue ...` → `run wait RUN_ID --json`. Follow [run-wait.md](run-wait.md): continue independent work or end the turn for notification; dependent actions require a confirmed result. Wait, retry, result retrieval and cleanup always use the `--machine` where the run/task was submitted.
- Each background wait command must be one direct CLI invocation, never a shell loop, parsing pipeline or trailing command that hides JSON/exit status. Multi-run waits on the same machine share one recovery-time budget, not a training runtime limit, and aggregate exits as unknown 3 > failed/stopped/paused 6 > all-success 0.
- `monitor snapshot` actively collects a full snapshot; `--cached` reads its cache. Check `complete`, `stale`, timestamps and `errors`; collection failure returns JSON with exit 3, while known failed experiments alone do not mean collection failed. After a verified remote inventory, `run list` excludes cached active managed runs absent from that inventory while preserving their records; the last verified same-source inventory remains usable offline.
- Snapshot fields: `collected_at` (alias `snapshot_at`) is the last complete collection time; `checked_at` is the latest collection attempt, all Unix epoch seconds. `error_count = len(errors)`. Each `runs[]` entry has `run_id`, `display_name`, `progress`, `eta_seconds` and `training` matching `run show.training`; old `id/name/remaining_seconds` aliases remain. Missing/unreliable ETA is null, never zero by default.
- “Clean records” normally means archive/hide (`run clear-finished --yes` hides ended rows in Monitor while keeping History and files; `history archive/remove` keeps files). `history delete --scope local|remote|both` permanently removes files. Inspect `--dry-run` targets first; use `--yes` only for the exact authorized destructive action. Local scope deletes cache, not original imported files.
- Missing data and warnings remain missing/warnings. Report IDs, state/freshness, metrics and output paths, not entire JSON responses. Nonzero exits are failures; see stderr and validation errors before continuing.
- **Layered experiment assets & desktop app**: Personal workbench state lives under `Application Support/AI Experiment/{state,env,cache}` (never inside the `ai-exp-app` repo). Shareable project layers (`code/`, `task/`, `method/`, `plan/`, `workbench/`, `artifacts/`) use zero-leakage `layer.json` manifests and resolve `assets/` (data & base weights) through `.env/*.json` (2-level merge: machine-wide `env/<machine>.env.json` + optional project override). Matrix supports an optional `base_model` dimension (defaulting legacy records to `Llama-3-8B-Instruct`, isolating stars/defaults per base model). Refer users to the `AI Experiment.app` desktop app rather than localhost URLs.
