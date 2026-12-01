import type { Field } from "../../app/api";
import { selectedOptions } from "./values";

export function ParameterMultiSelect({ field, value, training, onChange }: {
  field: Field; value: unknown; training: Record<string, unknown>;
  onChange: (value: string) => void;
}) {
  const definition = field.multi_select!;
  const selected = selectedOptions(value, definition.options);
  const single = definition.single;
  const isSingle = single && training[single.field] === single.value;
  const options = isSingle ? [single.label] : definition.options;
  return <div role="group" aria-label={field.key} style={{ display: "flex", gap: 16 }}>
    {options.map(option => <label key={option} style={{ display: "flex", flexDirection: "row", alignItems: "center", gap: 6 }}>
      <input type="checkbox" style={{ width: "auto" }} aria-label={`${field.key} ${option}`}
        checked={isSingle ? selected.includes(definition.options[0]) : selected.includes(option)}
        onChange={event => {
          if (isSingle) { onChange(event.target.checked ? "all" : "none"); return; }
          const next = definition.options.filter(o => o === option ? event.target.checked : selected.includes(o));
          onChange(next.length === definition.options.length ? "all" : next.join(",") || "none");
        }} />
      {option}
    </label>)}
  </div>;
}
