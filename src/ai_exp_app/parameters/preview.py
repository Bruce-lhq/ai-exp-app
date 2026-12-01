"""Bounded JSON preview interpreter, matching the browser's preview vocabulary."""
import copy
import math

from ai_exp_remote.preview import validate_preview
from .validation import attractor_rows

_MISSING = object()
_SAFE_INTEGER = 2 ** 53 - 1


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError('预览需要有限数值')
    return float(value)


def _integer(value, maximum=4096, minimum=1):
    number = _number(value)
    if not number.is_integer() or not minimum <= number <= maximum:
        raise ValueError('预览整数超出范围')
    return int(number)


def _equal(left, right):
    if isinstance(left, (list, dict)) or isinstance(right, (list, dict)):
        return left is right
    if isinstance(left, bool) != isinstance(right, bool):
        return False
    return left == right


def _truth(value):
    return True if isinstance(value, (list, dict)) else bool(value)


def _sum(values):
    # Match JavaScript's left-to-right double arithmetic, not compensated sum.
    total = 0.0
    for value in values:
        total += value
    return total


def _string(value):
    if value is None: return 'null'
    if isinstance(value, bool): return str(value).lower()
    if isinstance(value, list): return ','.join('' if v is None else _string(v) for v in value)
    if isinstance(value, float) and value.is_integer(): return str(int(value))
    return str(value)


class _Evaluator:
    def __init__(self, preview, fields, training):
        self.preview, self.training = preview, training
        self.fields = {field['key']: field for field in fields}
        self.defaults = {f['key']: f.get('default') for f in fields if f.get('has_default')}
        self.budget, self.active, self.variables, self.attractors = 100000, set(), {}, {}

    def spend(self, amount=1):
        self.budget -= amount
        if self.budget < 0:
            raise ValueError('预览计算超过上限')

    def read(self, key, fallback=_MISSING):
        value = self.training.get(key, self.defaults.get(key, fallback))
        if value is _MISSING:
            raise ValueError('缺少参数 ' + key)
        return value

    def guarded(self, key, run):
        if key in self.active:
            raise ValueError('预览含循环引用')
        self.active.add(key)
        try:
            return run()
        finally:
            self.active.remove(key)

    def automatic(self, key, value, context):
        rule = self.preview.get('automatic', {}).get(key)
        if rule and _equal(value, rule['sentinel']):
            return self.guarded(('auto', key, *context), lambda: self.evaluate(rule['value'], context))
        return value

    def resolve(self, key, context=(None, None, None, None), by_layer=False, fallback=_MISSING):
        value = self.read(key, fallback)
        index, count, _, _ = context
        if by_layer and isinstance(value, list):
            if len(value) != count:
                raise ValueError(key + ' 列表长度不正确')
            value = value[index]
        return self.automatic(key, value, context)

    def evaluate(self, expression, context=(None, None, None, None)):
        self.spend()
        if not isinstance(expression, list):
            return expression
        op, *args = expression
        index, count, member, size = context
        at = lambda i: self.evaluate(args[i], context)
        number = lambda i: _number(at(i))

        def key():
            if not args or not isinstance(args[0], str):
                raise ValueError('无效预览引用')
            return args[0]

        if op in {'param', 'layer'}:
            if op == 'layer' and index is None:
                raise ValueError('layer 只能在层循环内使用')
            return self.resolve(key(), context, op == 'layer', at(1) if len(args) > 1 else _MISSING)
        if op == 'raw':
            name = key()
            if name not in self.training and name not in self.defaults and len(args) > 1:
                return at(1)
            return self.read(name)
        if op == 'layer_index':
            if index is None: raise ValueError('layer_index 只能在层循环内使用')
            return index + 1
        if op == 'attractor':
            if index is None or count is None or member is None:
                raise ValueError('attractor 只能在 attractor 循环内使用')
            name = key()
            count_key = self.fields.get(name, {}).get('layerwise', {}).get('attractor_count_field')
            if not count_key: raise ValueError('attractor 需要 schema 的 attractor_count_field')
            fallback = name not in self.training and name not in self.defaults and len(args) > 1
            raw = at(1) if fallback else self.read(name)
            cache_key = (name, *context) if fallback else name
            if cache_key not in self.attractors:
                counts = self.read(count_key)
                counts = [_integer(v) for v in counts] if isinstance(counts, list) else _integer(counts)
                self.spend(sum(counts) if isinstance(counts, list) else counts * count)
                self.attractors[cache_key] = attractor_rows(raw, count, counts)
            return self.automatic(name, self.attractors[cache_key][index][member], context)
        if op == 'group_size':
            if size is None: raise ValueError('group_size 只能在 sum_groups 内使用')
            return size
        if op in {'sum_groups', 'attractor_values'}:
            length = _integer(at(0))
            if index is None: raise ValueError('缺少层上下文')
            if op == 'attractor_values':
                return [_number(self.evaluate(args[1], (index, count, j, None))) for j in range(length)]
            groups = {}
            for j in range(length):
                value = self.evaluate(args[1], (index, count, j, None))
                if not isinstance(value, (str, bool)):
                    value = _number(value)
                token = (type(value), value)
                if token in groups:
                    groups[token][1] += 1
                else:
                    groups[token] = [j, 1]
            return _sum(_number(self.evaluate(args[2], (index, count, j, length))) for j, length in groups.values())
        if op == 'var':
            name = key()
            cache_key = (name, *context)
            if cache_key not in self.variables:
                if name not in self.preview.get('variables', {}): raise ValueError('未知预览变量')
                self.variables[cache_key] = self.guarded(('var', *cache_key),
                    lambda: self.evaluate(self.preview['variables'][name], context))
            return self.variables[cache_key]
        if op == 'sum_layers':
            length = _integer(at(0))
            return _sum(_number(self.evaluate(args[1], (i, length, None, None))) for i in range(length))
        if op == 'if': return at(1) if _truth(at(0)) else at(2)
        if op == 'and': return all(_truth(at(i)) for i in range(len(args)))
        if op == 'or': return any(_truth(at(i)) for i in range(len(args)))
        if op == 'not': return not _truth(at(0))
        if op == 'selected':
            value, option = at(0), _string(at(1)).strip().upper()
            normalized = [_string(v).strip().upper() for v in value] if isinstance(value, list) else value.strip().upper() if isinstance(value, str) else value
            text = _string(normalized).lower()
            if normalized is True or text in {'all', 'true', '1', 'yes', 'on', 'wf'}: return True
            if normalized is False or normalized is None or text in {'none', 'false', '0', 'no', 'off', ''}: return False
            return option in (normalized if isinstance(normalized, list) else [v.strip() for v in _string(normalized).split(',')])
        if op == '==': return _equal(at(0), at(1))
        if op == '!=': return not _equal(at(0), at(1))
        if op == '<': return number(0) < number(1)
        if op == '<=': return number(0) <= number(1)
        if op == '>': return number(0) > number(1)
        if op == '>=': return number(0) >= number(1)
        if op == '+': return _sum(number(i) for i in range(len(args)))
        if op == '*': return math.prod(number(i) for i in range(len(args)))
        if op == '-': return -number(0) if len(args) == 1 else number(0) - number(1)
        if op in {'/', '%'}:
            divisor = number(1)
            if not divisor: raise ValueError('除数不能为零')
            return number(0) / divisor if op == '/' else math.fmod(number(0), divisor)
        if op == 'pow': return math.pow(number(0), number(1))
        if op == 'min': return min((number(i) for i in range(len(args))), default=math.inf)
        if op == 'max': return max((number(i) for i in range(len(args))), default=-math.inf)
        if op == 'floor': return math.floor(number(0))
        if op == 'ceil': return math.ceil(number(0))
        if op == 'round': return round(number(0))
        if op == 'sqrt': return math.sqrt(number(0))
        raise ValueError('未知预览运算')

    def count(self, expression):
        return _integer(self.evaluate(expression), _SAFE_INTEGER, 0)

    def derived(self, rule):
        if not _truth(self.evaluate(rule['when'])):
            return None
        count = _integer(self.evaluate(rule['layers']))

        def compact(value):
            if not isinstance(value, list): return _number(value)
            if not value: raise ValueError('派生数组不能为空')
            values = [compact(item) for item in value]
            return values[0] if all(item == values[0] for item in values) else values

        return compact([self.evaluate(rule['value'], (i, count, None, None)) for i in range(count)])


def preview_parameters(schema, training):
    """Return preview values and warnings, preserving unresolved saved inputs."""
    result = {'parameter_count': None, 'trainable_parameter_count': None,
              'derived': {}, 'resolved_training': copy.deepcopy(training), 'warnings': []}
    try:
        preview = schema.get('preview')
        if preview is None: raise ValueError('项目未声明参数预览')
        if not isinstance(preview, dict): raise ValueError('参数预览必须为对象')
        if isinstance(preview.get('version'), bool): raise ValueError('不支持的参数预览版本')
        validate_preview(preview)
        fields = schema.get('fields', [])
    except (ValueError, TypeError, KeyError, RecursionError, OverflowError) as exc:
        result['warnings'].append(str(exc))
        return result

    def attempt(label, run):
        try:
            return run()
        except (ValueError, TypeError, KeyError, IndexError, RecursionError, OverflowError) as exc:
            result['warnings'].append(label + ': ' + str(exc))
            return _MISSING

    for key in ('parameter_count', 'trainable_parameter_count'):
        if key in preview:
            value = attempt(key, lambda: _Evaluator(preview, fields, training).count(preview[key]))
            if value is not _MISSING: result[key] = value
    evaluator = _Evaluator(preview, fields, training)

    def resolved(key):
        value = evaluator.resolve(key)

        def finite(item):
            if isinstance(item, list):
                for child in item: finite(child)
            elif isinstance(item, (int, float)) and not isinstance(item, bool):
                _number(item)

        finite(value)
        return value

    for key in preview.get('automatic', {}):
        value = attempt(key, lambda: resolved(key))
        if value is not _MISSING: result['resolved_training'][key] = value
    for key, rule in preview.get('derived', {}).items():
        value = attempt(key, lambda: _Evaluator(preview, fields, training).derived(rule))
        if value is not _MISSING and value is not None: result['derived'][key] = value
    return result
