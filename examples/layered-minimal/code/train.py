"""Zero-dependency layered training script example."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

CODE_DIR = Path(__file__).resolve().parent
WORKSPACE = CODE_DIR.parent


def load_env(explicit: str | None) -> dict:
    raw = explicit or os.environ.get('EXP_ENV_FILE')
    path = Path(raw).expanduser() if raw else WORKSPACE / '.env' / 'active.json'
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding='utf-8'))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--env-file', default=None)
    parser.add_argument('--steps', type=int, default=None)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()

    task = json.loads((WORKSPACE / 'task' / 'task.json').read_text(encoding='utf-8'))
    method = json.loads((WORKSPACE / 'method' / 'model.json').read_text(encoding='utf-8'))
    env = load_env(args.env_file)

    asset_id = task['data_asset_id']
    bound_path = ((env.get('assets') or {}).get('data') or {}).get(asset_id)
    steps = args.steps or int(method.get('default_steps', 4))

    args.output.mkdir(parents=True, exist_ok=True)
    metrics_file = args.output / 'metrics.jsonl'
    with metrics_file.open('w', encoding='utf-8') as handle:
        for step in range(1, steps + 1):
            row = {'step': step, 'metrics': {'loss': round(1.0 / step, 4)}}
            handle.write(json.dumps(row) + '\n')
    summary = {'task': task['name'], 'method': method['name'], 'data_asset_id': asset_id, 'bound_path': bound_path, 'steps': steps}
    (args.output / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(summary))


if __name__ == '__main__':
    main()
