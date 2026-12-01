import type { Field } from "../../app/api";
export function attractorRows(value: unknown, layers: number, counts: unknown): unknown[][] {
  const ks = Array.isArray(counts) ? counts : Array(layers).fill(counts);
  if (ks.length !== layers || ks.some(k => !Number.isSafeInteger(k) || k < 1))
    throw new Error("attractor 数量必须为正整数或长度为 L 的正整数列表");
  if (!Array.isArray(value)) return ks.map(k => Array(k).fill(value));
  if (!value.length) throw new Error("维度列表不能为空");
  let rows: unknown[][];
  if (value.some(Array.isArray)) {
    if (!value.every(Array.isArray)) throw new Error("二维列表不能混用数值行与列表行");
    if (value.length !== 1 && value.length !== layers) throw new Error(`二维列表外层长度必须为 1 或 L=${layers}`);
    rows = value.length === 1 ? Array(layers).fill(value[0]) : value;
  } else if (ks.every(k => k === value.length)) rows = Array(layers).fill(value);
  else if (value.length === layers) rows = value.map(item => [item]);
  else throw new Error(`一维列表长度须匹配所有层的 K，或 L=${layers}；L=K 时优先 K`);
  return rows.map((row, i) => {
    if (row.length !== 1 && row.length !== ks[i]) throw new Error(`第 ${i + 1} 层列表长度必须为 1 或 K=${ks[i]}`);
    return row.length === 1 ? Array(ks[i]).fill(row[0]) : [...row];
  });
}

export function parseValue(text: string, field: Field, training?: Record<string, unknown>): unknown {
  if (field.layerwise) {
    const rule = field.layerwise;
    const element = { ...field, kind: rule.element_type, layerwise: undefined, nullable: false };
    const convert = (value: unknown) => {
      if (typeof value !== "string" && typeof value !== "number") throw new Error("请输入数值");
      if (rule.allow_inf && String(value).trim().toLowerCase() === "inf") return "inf";
      return parseValue(String(value), element);
    };
    if (text.trim().startsWith("[")) {
      let items: unknown;
      try { items = JSON.parse(text); } catch { throw new Error('列表必须使用合法 JSON，例如 [1,2,3]'); }
      if (!Array.isArray(items)) throw new Error("需要逐层列表");
      if (training) {
        const selected = String(training[rule.discriminator || "backbone"]);
        if (rule.backbones && !rule.backbones.includes(selected)) throw new Error(`${selected} 不支持此参数的逐层列表`);
        const count = training[rule.length_field] === 0 ? rule.length_defaults?.[selected] : training[rule.length_field];
        if (!Number.isSafeInteger(count) || Number(count) < 1) throw new Error(`${rule.length_field} 必须为正整数才能使用逐层列表`);
        if (rule.attractor_count_field) attractorRows(items, Number(count), training[rule.attractor_count_field]);
        else if (items.length !== count) throw new Error(`列表长度必须为 ${count}（${rule.length_field}），实际为 ${items.length}`);
      }
      if (rule.attractor_count_field && items.some(Array.isArray)) {
        if (!items.every(Array.isArray)) throw new Error("二维列表不能混用数值行与列表行");
        return items.map(row => row.map(convert));
      }
      return items.map((value, index) => { try { return convert(value); } catch (error) { throw new Error(`第 ${index + 1} 层：${(error as Error).message}`); } });
    }
    return convert(text);
  }
  if (text === "" && field.nullable) return null;
  if (field.kind === "string") return text;
  if (field.choices?.some((value) => String(value) === text))
    return field.choices.find((value) => String(value) === text);
  if (field.kind === "boolean") return text === "true";
  const match = text
    .trim()
    .match(/^([+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?)\s*([kmbt])?$/i);
  if (!match) throw new Error("请输入有效数值，可使用 K、M、B");
  const value =
    Number(match[1]) *
    ({ k: 1e3, m: 1e6, b: 1e9, t: 1e12 }[match[2]?.toLowerCase() as "k"] || 1);
  if (
    !Number.isFinite(value) ||
    (field.kind === "integer" && !Number.isSafeInteger(value))
  )
    throw new Error("请输入有效整数");
  if (field.constraints?.exclusive_min !== undefined && value <= field.constraints.exclusive_min)
    throw new Error(`必须大于 ${field.constraints.exclusive_min}`);
  if (field.constraints?.min !== undefined && value < field.constraints.min)
    throw new Error(`不能小于 ${field.constraints.min}`);
  if (field.constraints?.max !== undefined && value > field.constraints.max)
    throw new Error(`不能大于 ${field.constraints.max}`);
  return value;
}
export const same = (a: unknown, b: unknown) =>
  JSON.stringify(a) === JSON.stringify(b);
export function move<T>(list: T[], from: number, to: number): T[] {
  const next = [...list];
  const [item] = next.splice(from, 1);
  next.splice(to, 0, item);
  return next;
}

// Presentation only: never round the numeric parameter stored in the editor.
export function displayNumber(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(item => Array.isArray(item) ? displayNumber(item) : typeof item === "number" ? (displayNumber(item).match(/[KMBT]/) ? JSON.stringify(displayNumber(item)) : displayNumber(item)) : JSON.stringify(item)).join(", ")}]`;
  if (typeof value !== "number" || !Number.isFinite(value)) return value == null ? "" : String(value);
  if (value !== 0 && Math.abs(value) < 0.01) return value.toExponential().replace(/e\+?(-?)0*(\d+)/, "e$1$2");
  for (const [suffix, factor] of [["T", 1e12], ["B", 1e9], ["M", 1e6], ["K", 1e3]] as const) {
    if (Math.abs(value) >= factor) return `${value / factor}${suffix}`;
  }
  return String(value);
}

export function selectedOptions(value: unknown, options: string[]): string[] {
  if (value === true || /^(all|true|1|yes|on|wf)$/i.test(String(value))) return options;
  if (value === false || value == null || /^(none|false|0|no|off|)$/i.test(String(value))) return [];
  const selected = Array.isArray(value) ? value : String(value).split(",").map(v => v.trim());
  return options.filter(option => selected.includes(option));
}

export function sameFieldValue(a: unknown, b: unknown, field: Field): boolean {
  return field.multi_select
    ? same(selectedOptions(a, field.multi_select.options), selectedOptions(b, field.multi_select.options))
    : same(a, b);
}

export function fieldChoices(field: Field, training: Record<string, unknown>, isResume = false): any[] {
  const rule = field.choices_when;
  return (isResume && rule?.allow_on_resume ? field.choices : rule?.cases[String(training[rule.field])]) || field.choices || [];
}
