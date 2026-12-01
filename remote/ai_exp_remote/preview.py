"""Load bounded, declarative browser previews without executing project code."""
import json
import math
from pathlib import Path

MAX_BYTES = 262144
OPERATORS = {
    'param', 'raw', 'var', 'layer', 'layer_index', 'sum_layers', '+', '-', '*', '/', '%', 'pow',
    'min', 'max', 'floor', 'ceil', 'round', 'sqrt', '==', '!=', '<', '<=', '>', '>=',
    'and', 'or', 'not', 'if', 'selected', 'attractor', 'sum_groups', 'group_size', 'attractor_values',
}


def validate_preview(document):
    if not isinstance(document, dict) or document.get('version') != 1:
        raise ValueError('preview.version 必须为 1')
    if 'parameter_count' not in document:
        raise ValueError('preview 需要 parameter_count 表达式')
    if not isinstance(document.get('variables', {}), dict) or not isinstance(document.get('automatic', {}), dict):
        raise ValueError('preview.variables 和 automatic 必须为对象')
    nodes = [0]

    def expression(value, depth=0):
        nodes[0] += 1
        if depth > 64 or nodes[0] > 10000:
            raise ValueError('preview 表达式过大')
        if value is None or isinstance(value, (str, bool)) or isinstance(value, (int, float)) and math.isfinite(value):
            return
        if not isinstance(value, list) or not value or not isinstance(value[0], str) or value[0] not in OPERATORS:
            raise ValueError('preview 含未知或无效表达式')
        for item in value[1:]:
            expression(item, depth + 1)

    expression(document['parameter_count'])
    if 'trainable_parameter_count' in document:
        expression(document['trainable_parameter_count'])
    for name, value in document.get('variables', {}).items():
        if not isinstance(name, str) or not name:
            raise ValueError('preview 变量名不能为空')
        expression(value)
    for name, rule in document.get('automatic', {}).items():
        if not isinstance(name, str) or not name or not isinstance(rule, dict) or 'sentinel' not in rule or 'value' not in rule:
            raise ValueError('preview.automatic 需要 sentinel 和 value')
        sentinel = rule['sentinel']
        if sentinel is not None and (not isinstance(sentinel, (int, float)) or isinstance(sentinel, bool) or not math.isfinite(sentinel)):
            raise ValueError('preview 自动值标记必须为有限数字或 null')
        expression(rule['value'])
    derived = document.get('derived', {})
    if not isinstance(derived, dict):
        raise ValueError('preview.derived 必须为对象')
    for name, rule in derived.items():
        if not isinstance(name, str) or not name or not isinstance(rule, dict) or not {'when', 'layers', 'value'} <= rule.keys():
            raise ValueError('preview.derived 需要 when、layers 和 value')
        for field in ('when', 'layers', 'value'):
            expression(rule[field])
    return document


def read_preview(project_path, value):
    if value is None:
        return None
    if isinstance(value, str):
        relative = Path(value)
        root = Path(project_path).resolve()
        path = (root / relative).resolve()
        if relative.is_absolute() or '..' in relative.parts or path == root or root not in path.parents:
            raise ValueError('preview 文件必须位于项目目录内')
        if not path.is_file() or path.stat().st_size > MAX_BYTES:
            raise ValueError('preview 文件不存在或超过 256 KiB')
        value = json.loads(path.read_text(encoding='utf-8'))
    if len(json.dumps(value, allow_nan=False).encode('utf-8')) > MAX_BYTES:
        raise ValueError('preview 超过 256 KiB')
    return validate_preview(value)
