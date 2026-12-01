import type { Field } from "../../app/api";
import { attractorRows, selectedOptions } from "./values";

export type Expression = number | string | boolean | null | [string, ...Expression[]];
export type DerivedValue = number | DerivedValue[];
export type ParameterPreview = {
  version: 1;
  variables?: Record<string, Expression>;
  automatic?: Record<string, { sentinel: number | null; value: Expression }>;
  parameter_count: Expression;
  trainable_parameter_count?: Expression;
  derived?: Record<string, { when: Expression; layers: Expression; value: Expression }>;
};

// This is an interpreter for a small JSON vocabulary, never JavaScript eval.
export function previewEvaluator(preview: ParameterPreview, fields: Field[], training: Record<string, unknown>) {
  if (preview.version !== 1) throw new Error("不支持的参数预览版本");
  const defaults = Object.fromEntries(fields.filter(field => field.has_default).map(field => [field.key, field.default]));
  let budget = 100000;
  const active = new Set<string>();
  const variables = new Map<string, unknown>();
  const attractors = new Map<string, unknown[][]>();
  const number = (value: unknown): number => {
    if (typeof value !== "number" || !Number.isFinite(value)) throw new Error("预览需要有限数值");
    return value;
  };
  const read = (key: string) => {
    const value = Object.hasOwn(training, key) ? training[key] : defaults[key];
    if (value === undefined) throw new Error(`缺少参数 ${key}`);
    return value;
  };
  const guard = (key: string, run: () => unknown): unknown => {
    if (active.has(key)) throw new Error("预览含循环引用");
    active.add(key);
    try { return run(); } finally { active.delete(key); }
  };
  const resolve = (key: string, index?: number, count?: number, byLayer = false, fallback?: unknown, k?: number, groupSize?: number): unknown => {
    let value = !Object.hasOwn(training, key) && !Object.hasOwn(defaults, key) && fallback !== undefined ? fallback : read(key);
    if (byLayer && index !== undefined && Array.isArray(value)) {
      if (value.length !== count) throw new Error(`${key} 列表长度不正确`);
      value = value[index];
    }
    const rule = preview.automatic?.[key];
    return rule && value === rule.sentinel
      ? guard(`auto:${key}:${index}:${k}:${groupSize}`, () => evaluate(rule.value, index, count, k, groupSize)) : value;
  };
  const evaluate = (expression: Expression, index?: number, count?: number, k?: number, groupSize?: number): unknown => {
    if (--budget < 0) throw new Error("预览计算超过上限");
    if (!Array.isArray(expression)) return expression;
    const [op, ...args] = expression;
    const at = (i: number) => evaluate(args[i], index, count, k, groupSize);
    const n = (i: number) => number(at(i));
    const key = () => { if (typeof args[0] !== "string") throw new Error("无效预览引用"); return args[0]; };
    switch (op) {
      case "param": return resolve(key(), index, count, false, args.length > 1 ? at(1) : undefined, k, groupSize);
      case "raw": return !Object.hasOwn(training, key()) && !Object.hasOwn(defaults, key()) && args.length > 1 ? at(1) : read(key());
      case "layer": {
        if (index === undefined) throw new Error("layer 只能在 sum_layers 内使用");
        return resolve(key(), index, count, true, args.length > 1 ? at(1) : undefined, k, groupSize);
      }
      case "layer_index": {
        if (index === undefined) throw new Error("layer_index 只能在层循环内使用");
        return index + 1;
      }
      case "attractor": {
        if (index === undefined || count === undefined || k === undefined) throw new Error("attractor 只能在 attractor 循环内使用");
        const name = key(), field = fields.find(field => field.key === name), countKey = field?.layerwise?.attractor_count_field;
        if (!countKey) throw new Error("attractor 需要 schema 的 attractor_count_field");
        const fallback = !Object.hasOwn(training, name) && !Object.hasOwn(defaults, name) && args.length > 1;
        const raw = fallback ? at(1) : read(name);
        const cacheKey = fallback ? `${name}:${index}:${k}:${groupSize}` : name;
        let rows = attractors.get(cacheKey);
        if (!rows) {
          const counts = read(countKey);
          const ks = Array.isArray(counts) ? counts : Array(count).fill(counts);
          if (ks.some(value => typeof value !== "number" || !Number.isSafeInteger(value) || value < 1 || value > 4096)) throw new Error("无效 attractor 数量");
          budget -= ks.reduce<number>((total, value) => total + Number(value), 0);
          if (budget < 0) throw new Error("预览计算超过上限");
          rows = attractorRows(raw, count, counts);
          attractors.set(cacheKey, rows);
        }
        const value = rows[index][k];
        if (value === undefined) throw new Error("attractor 索引越界");
        const rule = preview.automatic?.[name];
        return rule && value === rule.sentinel
          ? guard(`auto:${name}:${index}:${k}:${groupSize}`, () => evaluate(rule.value, index, count, k, groupSize)) : value;
      }
      case "group_size": {
        if (groupSize === undefined) throw new Error("group_size 只能在 sum_groups 内使用");
        return groupSize;
      }
      case "sum_groups":
      case "attractor_values": {
        const length = n(0);
        if (index === undefined || !Number.isSafeInteger(length) || length < 1 || length > 4096) throw new Error("无效 attractor 数量或层上下文");
        if (op === "attractor_values") return Array.from({length}, (_, j) => number(evaluate(args[1], index, count, j)));
        const groups = new Map<unknown, { first: number; size: number }>();
        for (let j = 0; j < length; j++) {
          const value = evaluate(args[1], index, count, j);
          if (!(typeof value === "string" || typeof value === "boolean" || typeof value === "number" && Number.isFinite(value))) throw new Error("分组键必须为有限数值、字符串或布尔值");
          const group = groups.get(value);
          if (group) group.size++;
          else groups.set(value, {first:j,size:1});
        }
        let total = 0;
        for (const group of groups.values()) total += number(evaluate(args[2], index, count, group.first, group.size));
        return total;
      }
      case "var": {
        const context = `var:${key()}:${index}:${count}:${k}:${groupSize}`;
        if (!variables.has(context)) variables.set(context, guard(context, () => {
          const value = preview.variables?.[key()];
          if (value === undefined) throw new Error("未知预览变量");
          return evaluate(value, index, count, k, groupSize);
        }));
        return variables.get(context);
      }
      case "sum_layers": {
        const length = n(0);
        if (!Number.isSafeInteger(length) || length < 1 || length > 4096) throw new Error("无效预览层数");
        let total = 0;
        for (let i = 0; i < length; i++) total += number(evaluate(args[1], i, length));
        return total;
      }
      case "if": return at(0) ? at(1) : at(2);
      case "and": return args.every((_, i) => Boolean(at(i)));
      case "or": return args.some((_, i) => Boolean(at(i)));
      case "not": return !at(0);
      case "selected": {
        const value = at(0);
        const normalized = Array.isArray(value) ? value.map(item => String(item).trim().toUpperCase())
          : typeof value === "string" ? value.trim().toUpperCase() : value;
        return selectedOptions(normalized, [String(at(1)).trim().toUpperCase()]).length > 0;
      }
      case "==": return at(0) === at(1);
      case "!=": return at(0) !== at(1);
      case "<": return n(0) < n(1);
      case "<=": return n(0) <= n(1);
      case ">": return n(0) > n(1);
      case ">=": return n(0) >= n(1);
      case "+": return args.reduce<number>((value, _, i) => value + n(i), 0);
      case "*": return args.reduce<number>((value, _, i) => value * n(i), 1);
      case "-": return args.length === 1 ? -n(0) : n(0) - n(1);
      case "/": { const divisor = n(1); if (!divisor) throw new Error("除数不能为零"); return n(0) / divisor; }
      case "%": { const divisor = n(1); if (!divisor) throw new Error("除数不能为零"); return n(0) % divisor; }
      case "pow": return n(0) ** n(1);
      case "min": return Math.min(...args.map((_, i) => n(i)));
      case "max": return Math.max(...args.map((_, i) => n(i)));
      case "floor": return Math.floor(n(0));
      case "ceil": return Math.ceil(n(0));
      case "round": { const value = n(0), lower = Math.floor(value); return value - lower === 0.5 ? (lower % 2 === 0 ? lower : lower + 1) : Math.round(value); }
      case "sqrt": return Math.sqrt(n(0));
      default: throw new Error("未知预览运算");
    }
  };
  return { parameter: (key: string) => resolve(key), derived: (key: string): DerivedValue | null => {
    const rule = preview.derived?.[key];
    if (!rule || !evaluate(rule.when)) return null;
    const count = number(evaluate(rule.layers));
    if (!Number.isSafeInteger(count) || count < 1 || count > 4096) throw new Error("无效预览层数");
    const compact = (value: unknown): DerivedValue => {
      if (!Array.isArray(value)) return number(value);
      if (!value.length) throw new Error("派生数组不能为空");
      const values = value.map(compact);
      return values.every(item => JSON.stringify(item) === JSON.stringify(values[0])) ? values[0] : values;
    };
    return compact(Array.from({ length: count }, (_, index) => evaluate(rule.value, index, count)));
  }, count: () => {
    const value = number(evaluate(preview.parameter_count));
    if (!Number.isSafeInteger(value) || value < 0) throw new Error("参数量必须为非负整数");
    return value;
  } };
}

export function parameterCount(preview: ParameterPreview | undefined, fields: Field[], training: Record<string, unknown>, invalid = false): number | null {
  if (!preview || invalid) return null;
  try { return previewEvaluator(preview, fields, training).count(); } catch { return null; }
}

export function previewTraining(preview: ParameterPreview | undefined, fields: Field[], training: Record<string, unknown>): Record<string, unknown> {
  if (!preview) return training;
  const next = { ...training };
  let evaluator: ReturnType<typeof previewEvaluator>;
  try { evaluator = previewEvaluator(preview, fields, training); } catch { return training; }
  for (const key of Object.keys(preview.automatic || {})) {
    try { next[key] = evaluator.parameter(key); } catch { /* Keep unresolved input for normal validation. */ }
  }
  return next;
}

export function formatParameterCount(value: number): string {
  for (const [suffix, factor] of [["B", 1e9], ["M", 1e6], ["K", 1e3]] as const) {
    if (value >= factor) return `${(value / factor).toFixed(2)}${suffix}`;
  }
  return String(value);
}

export function derivedParameters(preview: ParameterPreview | undefined, fields: Field[], training: Record<string, unknown>): Record<string, DerivedValue> {
  if (!preview?.derived) return {};
  const values: Record<string, DerivedValue> = {};
  for (const key of Object.keys(preview.derived)) {
    try {
      const value = previewEvaluator(preview, fields, training).derived(key);
      if (value !== null) values[key] = value;
    } catch { /* Invalid input must not show a stale resolved geometry. */ }
  }
  return values;
}

export function trainableParameterCount(preview: ParameterPreview | undefined, fields: Field[], training: Record<string, unknown>, invalid = false): number | null {
  if (!preview || preview.trainable_parameter_count === undefined) return null;
  return parameterCount({ ...preview, parameter_count: preview.trainable_parameter_count }, fields, training, invalid);
}
