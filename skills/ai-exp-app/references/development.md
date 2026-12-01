# Develop AI Experiment

For running experiments or managing results, switch to [operations.md](operations.md). This skill is for changing the workbench implementation.

Find the checkout from the current workspace (or an installed `local-install.md`). Inspect `git status --short` and repository instructions first: the working tree may contain substantial ongoing development. Preserve unrelated changes. Follow the existing Python/React style and change only the owning module.

Read [source-map.md](source-map.md) for the feature being changed, not the entire repository. The architecture is:

`UI or CLI → localhost API → SQLite/cache or SSH RPC → remote scheduler/project`

Both clients use the same API and validation. Add a named CLI operation when adding a UI business action; keep `docs/cli-coverage.md` and the operations skill accurate. Do not introduce a second runner or bypass the API with direct database/filesystem edits. Pure browser presentation state is distinct from persisted workspace state.

Managed `task` commands intentionally use a short-lived client with the same connection settings, without starting the polling workbench service. They reuse the remote process supervisor, persist task IDs and receipts, and receive completion over a blocking stream. Preserve this exception: no local task-status polling, and no automatic re-execution on reconnect.

`run wait` uses the same direct-client exception for managed experiments: cloud-side monitoring, one blocking channel per run and reconnect to the same execution attempt. Multi-ID calls establish all bindings concurrently, retain per-run receipts/partial outcomes and wait for unaffected runs after one failure. Multi-ID recovery shares a wall-time budget covering initial handshakes, reconnection and backoff; overlapping intervals count once, all-accepted healthy channels pause the budget, and healthy training has no runtime limit. Single-ID recovery/response semantics stay compatible. Aggregate outcome priority is unknown 3 > unsuccessful 6 > all-success 0; input errors remain 2 and local interruption 130. Never infer success from a vanished PID or stale cache. Stopping the local waiter must close local channels without stopping training. Pi uses one direct CLI call per `bg_run` with `isAgent:false`, never a shell loop or JSON parsing pipeline; final CLI exit code and original JSON drive notification/wake-up without a Pi plugin dependency in the app.

## Verification

Reproduce bugs with the smallest relevant test. Use isolated temporary workspaces and stub remote operations unless the task explicitly calls for live GPU validation. Useful checks from the checkout:

```text
.venv/bin/python -m pytest -q tests/test_cli.py tests/test_cli_operations.py tests/test_cli_workbench.py
.venv/bin/python -m pytest -q tests/test_connection_budget.py tests/test_ssh_transport.py
.venv/bin/python -m pytest -q tests/test_cli_batch_runs.py tests/test_cli_batch_history.py tests/test_cli_batch.py
.venv/bin/python -m pytest -q tests/test_cli_tasks.py tests/test_task_transport.py tests/test_remote_tasks.py
.venv/bin/python -m pytest -q tests/test_task_integration.py
.venv/bin/python -m pytest -q tests/test_cli_run_wait.py tests/test_run_wait_transport.py tests/test_run_wait_remote.py tests/test_run_wait_integration.py
.venv/bin/python -m pytest -q tests/test_run_wait_batch_integration.py
npm --prefix web test
npm --prefix web run build
```

Full backend: `.venv/bin/python -m pytest -q`. UI regression: `npm --prefix web run test:e2e -- tests/NAME.spec.ts`. Local socket restrictions are an environment issue, not a test result. Linux-only process tests skip on macOS; report that limit. Neither mocks nor a schema check prove real SSH recovery, training, checkpoint correctness or desktop packaging.

`test_task_integration.py` builds a temporary agent and invokes real CLI subprocesses in isolated Linux local mode, including result-channel interruption. It needs no GPU or network; real SSH acceptance is a separate check using disposable tasks, without terminating a shared SSH master.

Preserve request IDs and idempotency for submissions, queue owner/token/revision checks, deletion preview fingerprints, localhost session protection, and cached offline behavior. Foreground read deadlines include backoff waiting. Keep machine paths, credentials, personal configuration and experiment artifacts out of tracked defaults/docs.

After editing: run scoped checks, review the diff, update the feature's CLI mapping and report validation limits. **Default desktop delivery rule**: after any backend, frontend, or macOS wrapper change to `ai-exp-app`, ALWAYS run `ai-experiment dev reinstall` (or `.venv/bin/python -m ai_exp_app.cli dev reinstall`; add `--skip-web` only when frontend is untouched), which runs `scripts/build_macos.py`, safely stops the old app & local service, reinstalls `~/Applications/AI Experiment.app`, cleans temporary PyInstaller `.local/` build scratch in the repo, and restarts `AI Experiment.app` (without touching active `run wait` / `task wait` processes) so the user's installed app immediately reflects all changes; never refer the user to `http://127.0.0.1:8765`.
