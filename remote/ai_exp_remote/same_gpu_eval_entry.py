import importlib.resources
import json
from pathlib import Path
import sys

from .same_gpu_eval import supervise


def main(spec_file):
    helper = importlib.resources.files('ai_exp_remote').joinpath('same_gpu_eval.py').read_bytes()
    try:
        supervise(json.loads(Path(spec_file).read_text()), helper)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f'same-gpu-eval: {exc}', file=sys.stderr, flush=True)
        raise SystemExit(7) from exc
