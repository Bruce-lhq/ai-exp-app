# Same-GPU asynchronous stage evaluation

AI Experiment can start a training process and an evaluation process as one
managed run on one assigned GPU. The trainer publishes an immutable stage 0
checkpoint after initialization/calibration, then publishes another after each
task. The evaluator keeps one model on the same device and consumes all
checkpoints in order while the trainer advances without waiting. The run is
successful only when both workers exit successfully and every evaluation is
acknowledged. The workbench scheduler, resource reservation, stop and wait
commands stay unchanged, for both the desktop and CLI.

## Project capability

Add this to workbench.project.json next to the existing command:

```json
{
  "runtime": {
    "same_gpu_eval": {
      "mode": "auto",
      "stages": 8,
      "train_gib": 39.5,
      "eval_gib": 19
    }
  }
}
```

- `auto` is the default for a project declaring this capability: fresh,
  fixed, single-card runs on NVIDIA H100 use two processes; other GPUs,
  multi-card, elastic, and resume runs use the unchanged serial command.
- `serial` explicitly disables it. `required` enables it on a fixed, single
  GPU (any model with enough memory) and rejects multi-GPU, elastic or
  resume launches. Existing frozen queue snapshots keep their old settings.
- The normal scheduler still allocates an available GPU; this option is not
  authorization to share somebody else's occupied card. Both processes see
  the same hardware UUID as device 0. Startup requires free memory for the
  two caps and the reserve. The runtime guard uses total free GPU memory
  (default 1 GiB; set `reserve_gib` to override). A new external process or
  increased external usage alone does not trigger it. The coordinator and
  worker guards stop only this run if total free memory drops below the reserve.
  The caps govern the PyTorch caching allocator, not all GPU memory. Measure
  full-length batches, KV cache, and outside use before selecting budgets.
  Two processes may compete for compute and can be slower on some workloads.

## Runner contract

The agent gives both roles the original configured argv. In async mode it
prepends the directory containing `workbench_stage_eval` to PYTHONPATH. A
project can use the same entry point for serial operation:

```python
try:
    import workbench_stage_eval as stage_eval
except ModuleNotFoundError as exc:
    if exc.name != "workbench_stage_eval":
        raise
    stage_eval = None

role = stage_eval.role() if stage_eval else "serial"
guard = stage_eval.arm_torch(torch) if stage_eval else lambda: None

if role == "eval":
    model = load_base_and_install_adapters()  # Once; no training/optimizer.
    for stage, checkpoint in stage_eval.requests():
        restore_frozen_snapshot(model, checkpoint)
        model.eval()
        evaluate(stage, model, guard=guard)  # Read-only; guard between samples.
else:
    model = load_base_and_install_adapters()
    calibrate_and_finalize_initial_state(model)
    notify = stage_eval.Publisher() if role == "train" else None
    for stage in range(task_count + 1):
        if stage:
            train_task(stage, model, guard=guard)  # Guard between batches.
        if notify:
            # Write temp then rename; use a different file for each stage.
            checkpoint = atomically_save_stage(stage, model)
            notify.publish(stage, checkpoint)
        else:
            evaluate(stage, model, guard=guard)
    if notify:
        notify.close()
```

A snapshot must contain enough to reproduce that stage's function, including
adapters, calibrated and frozen buffers, and any task-history factors used by
the evaluator. `publish()` requires an existing immutable checkpoint inside
the managed run directory; never publish a repeatedly overwritten
`latest.pt`. Use `latest.pt` separately for training recovery. Evaluation
acknowledgement happens after the loop body returns. Keep ordering, score
definitions and generation configuration unchanged. Do not substitute a
different baseline or skip intermediate evaluations just because a consumer
lags. Output names should include the stage; publish results atomically
when finished.

Start or queue the project normally, then use `run wait`. For evidence,
training stdout uses the normal launch log; the attempt's
`same-gpu-eval/` keeps evaluator stdout, roles, stage handoffs, and completion
receipts. The process group is one managed run, so stop affects both of its
children, not other GPU workloads. Full resume of a partly evaluated
sequence is not automatically supported by the H100 default; it needs a
project-specific recovery policy.
