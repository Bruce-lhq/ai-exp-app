import json
import math
import re
from decimal import Decimal, DecimalException

HISTORICAL_METADATA = {
    "run_dir", "data_root", "resume", "allow_nonexact_resume", "allow_world_size_change",
    "config_index", "config_total", "config_name", "config_description",
}


def parse_number(text: str, integer: bool = False) -> int | float:
    if len(text) > 128:
        raise ValueError("数值过长")
    match = re.fullmatch(r"\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*([kKmMbBtT]?)\s*", text)
    if not match:
        raise ValueError("请输入数值，可使用 K、M、B")
    try:
        value = Decimal(match[1]) * {"": 1, "k": 1000, "m": 1000000, "b": 1000000000, "t": 1000000000000}[match[2].lower()]
        if not value.is_finite() or abs(value) > Decimal("1e308"):
            raise ValueError("数值超出范围")
        if integer:
            if value != value.to_integral_value():
                raise ValueError("需要整数")
            return int(value)
        result = float(value)
        if not math.isfinite(result):
            raise ValueError("需要有限数值")
        return result
    except DecimalException as exc:
        raise ValueError("非法数值") from exc


def coerce_selection(field, value):
    options = field["multi_select"]["options"]
    if isinstance(value, bool):
        return "all" if value else "none"
    if isinstance(value, str):
        text = value.strip()
        if text.lower() in {"all", "true", "1", "yes", "on"}:
            return "all"
        if text.lower() in {"none", "false", "0", "no", "off", ""}:
            return "none"
        selected = {v.strip() for v in text.split(",")}
        label = field["multi_select"].get("single", {}).get("label")
        if label and selected == {label}:
            return "all"
    elif isinstance(value, list):
        selected = set(value)
    else:
        raise ValueError("需要多选项或 true/false")
    if not selected <= set(options):
        raise ValueError("包含未知选项")
    return "all" if selected == set(options) else ",".join(o for o in options if o in selected) or "none"


def coerce(field: dict, value, *, is_resume=False):
    for alias in field.get('value_aliases', []):
        if type(value) is type(alias['from']) and value == alias['from']:
            value = alias.get('resume_to', alias['to']) if is_resume else alias['to']
            break
    rule = field.get("layerwise")
    if rule:
        if isinstance(value, str) and value.strip().startswith("["):
            try:
                value = json.loads(value)
            except ValueError as exc:
                raise ValueError("列表必须使用合法 JSON，例如 [1,2,3]") from exc
        element = {**field, "kind": rule["element_type"], "nullable": False, "has_default": False}
        element.pop("layerwise")
        def convert(item):
            if rule.get("allow_inf") and isinstance(item, str) and item.strip().lower() == "inf":
                return "inf"
            return coerce(element, item, is_resume=is_resume)
        if isinstance(value, list):
            if rule.get("attractor_count_field") and any(isinstance(item, list) for item in value):
                if not all(isinstance(item, list) for item in value):
                    raise ValueError("二维列表不能混用数值行与列表行")
                return [[convert(item) for item in row] for row in value]
            result = []
            for index, item in enumerate(value):
                try:
                    result.append(convert(item))
                except (ValueError, TypeError) as exc:
                    raise ValueError(f"第 {index + 1} 层：{exc}") from exc
            return result
        return convert(value)
    if field.get("multi_select"):
        return coerce_selection(field, value)
    kind = field.get("kind", "string")
    if value is None:
        if field.get("nullable") or (field.get("has_default") and field.get("default") is None):
            return None
        raise ValueError("不能为空")
    choices = field.get("choices") or []
    if kind in {"integer", "int", "number", "float", "number_or_choice"}:
        if kind == "number_or_choice" and isinstance(value, str) and value in choices:
            return value
        if isinstance(value, bool):
            raise ValueError("需要数值")
        value = parse_number(str(value), integer=kind in {"integer", "int"})
    elif kind in {"boolean", "bool"}:
        if isinstance(value, str) and value.lower() in {"true", "false"}:
            value = value.lower() == "true"
        if not isinstance(value, bool):
            raise ValueError("需要 true 或 false")
    elif not isinstance(value, str):
        raise ValueError("需要字符串")
    if choices and kind != "number_or_choice" and value not in choices:
        raise ValueError("不在可选值中")
    constraints = field.get("constraints") or {}
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "exclusive_min" in constraints and value <= constraints["exclusive_min"]:
            raise ValueError(f"必须大于 {constraints['exclusive_min']}")
        if "min" in constraints and value < constraints["min"]:
            raise ValueError(f"不得小于 {constraints['min']}")
        if "max" in constraints and value > constraints["max"]:
            raise ValueError(f"不得大于 {constraints['max']}")
    return value


def attractor_rows(value, layers, counts):
    """Expand the schema-declared L/K axes; one-dimensional K takes precedence."""
    if not isinstance(counts, list):
        counts = [counts] * layers
    if len(counts) != layers or any(not isinstance(k, int) or isinstance(k, bool) or k < 1 for k in counts):
        raise ValueError("attractor 数量必须为正整数或长度为 L 的正整数列表")
    if not isinstance(value, list):
        return [[value] * k for k in counts]
    if not value:
        raise ValueError("维度列表不能为空")
    if any(isinstance(item, list) for item in value):
        if not all(isinstance(item, list) for item in value):
            raise ValueError("二维列表不能混用数值行与列表行")
        if len(value) not in (1, layers):
            raise ValueError(f"二维列表外层长度必须为 1 或 L={layers}")
        rows = value * layers if len(value) == 1 else value
    elif all(k == len(value) for k in counts):
        rows = [value] * layers
    elif len(value) == layers:
        rows = [[item] for item in value]
    else:
        raise ValueError(f"一维列表长度须匹配所有层的 K，或 L={layers}；L=K 时优先 K")
    result = []
    for i, (row, k) in enumerate(zip(rows, counts)):
        if len(row) not in (1, k):
            raise ValueError(f"第 {i + 1} 层列表长度必须为 1 或 K={k}")
        result.append(row * k if len(row) == 1 else list(row))
    return result


def validate_parameters(schema: list[dict], parameters: dict, controlled_keys=(), workers_parameter=None, is_resume=False) -> dict:
    if not isinstance(parameters, dict):
        return {"parameters": {"training": {}, "runtime": {"gpu_count": 1}}, "warnings": [], "errors": [{"field": "parameters", "message": "参数必须为 JSON 对象"}]}
    training = parameters.get("training", parameters)
    runtime = parameters.get("runtime", {"gpu_count": 1})
    if not isinstance(training, dict) or not isinstance(runtime, dict):
        return {"parameters": parameters, "warnings": [], "errors": [{"field": "parameters", "message": "training 和 runtime 必须为对象"}]}
    controlled_keys = set(controlled_keys)
    fields = {field["key"]: field for field in schema if field["key"] not in controlled_keys}
    warnings, errors, fixed = [], [], {}
    training = dict(training)
    aliases = set()
    for key, field in fields.items():
        for alias in field.get("aliases", []):
            rule = {"key": alias} if isinstance(alias, str) else alias
            old = rule["key"]
            if rule.get("backbones") and training.get("backbone", fields.get("backbone", {}).get("default")) not in rule["backbones"]:
                aliases.add(old)
                continue
            aliases.add(old)
            if old not in training:
                continue
            value = training[old]
            use_old = key not in training
            if rule.get("nonzero_precedence"):
                try:
                    old_value = coerce(field, value)
                    new_value = coerce(field, training.get(key, field.get("default")))
                    if isinstance(old_value, list):
                        if isinstance(new_value, list) and len(old_value) != len(new_value):
                            raise ValueError("旧参数和新参数列表长度不一致")
                        value = [v if v != 0 else (new_value[i] if isinstance(new_value, list) else new_value) for i, v in enumerate(old_value)]
                    elif isinstance(new_value, list):
                        value = old_value if old_value != 0 else new_value
                    else:
                        value = old_value if old_value != 0 else new_value
                    use_old = True
                except (ValueError, TypeError, OverflowError) as exc:
                    errors.append({"field": old, "message": str(exc)})
                    continue
            if use_old:
                training[key] = value
            warnings.append({"field": old, "message": f"旧参数已迁移到 {key}，非零旧值按原优先级保留" if rule.get("nonzero_precedence") else f"旧参数已迁移到 {key}"})
    for key in training.keys() - fields.keys():
        if key not in controlled_keys | aliases | HISTORICAL_METADATA | {"version", "runtime", "name"}:
            warnings.append({"field": key, "message": "当前代码没有此参数，已忽略"})
    for key, field in fields.items():
        if key not in training:
            if field.get("has_default", "default" in field):
                fixed[key] = field.get("default")
                warnings.append({"field": key, "message": "未填写，已使用源码默认值"})
            elif field.get("required"):
                errors.append({"field": key, "message": "此参数必填且没有默认值"})
            continue
        if training[key] is None and field.get("layerwise", {}).get("allow_inf") and field.get("default") == "inf":
            training[key] = "inf"
            warnings.append({"field": key, "message": "旧缓存空值已恢复为源码默认值 inf"})
        try:
            conditional = field.get("choices_when")
            if conditional and not (is_resume and conditional.get("allow_on_resume")):
                dependency = conditional["field"]
                selected = training.get(dependency, fields.get(dependency, {}).get("default"))
                choices = conditional["cases"].get(selected, field.get("choices"))
                field = {**field, "choices": choices}
            fixed[key] = coerce(field, training[key], is_resume=is_resume)
        except (ValueError, TypeError, OverflowError) as exc:
            errors.append({"field": key, "message": str(exc)})
    for key, value in fixed.items():
        rule = fields[key].get("layerwise")
        if rule and isinstance(value, list):
            length_key = rule["length_field"]
            count = fixed.get(length_key)
            selected = fixed.get(rule.get("discriminator", "backbone"))
            if rule.get("backbones") and selected not in rule["backbones"]:
                errors.append({"field": key, "message": f"{selected} 不支持此参数的逐层列表"})
                continue
            if count == 0:
                count = rule.get("length_defaults", {}).get(selected)
            if not isinstance(count, int) or isinstance(count, bool) or count < 1:
                errors.append({"field": key, "message": f"{length_key} 必须为正整数才能使用逐层列表"})
            elif rule.get("attractor_count_field"):
                try:
                    attractor_rows(value, count, fixed.get(rule["attractor_count_field"]))
                except ValueError as exc:
                    errors.append({"field": key, "message": str(exc)})
            elif len(value) != count:
                errors.append({"field": key, "message": f"列表长度必须为 {count}（{length_key}），实际为 {len(value)}"})
    try:
        requested_gpus = fixed.get(workers_parameter, runtime.get("gpu_count", 1)) if workers_parameter else runtime.get("gpu_count", 1)
        if isinstance(requested_gpus, bool):
            raise ValueError("GPU 卡数必须为正整数")
        gpu_count = parse_number(str(requested_gpus), integer=True)
        if gpu_count < 1:
            raise ValueError("GPU 卡数必须为正整数")
    except (ValueError, TypeError):
        gpu_count = runtime.get("gpu_count")
        errors.append({"field": "gpu_count", "message": "GPU 卡数必须为正整数"})
    return {"parameters": {"training": fixed, "runtime": {"gpu_count": gpu_count}}, "warnings": warnings, "errors": errors}
