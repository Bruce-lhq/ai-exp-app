import { useEffect, useId, useRef, useState } from "react";
import type { Field } from "../../app/api";

export function ParameterListBadge({ field, training }: {
  field: Field;
  training: Record<string, unknown>;
}) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLSpanElement>(null);
  const id = useId();
  const rule = field.layerwise;
  const selected = String(training[rule?.discriminator || "backbone"]);
  const supported = !!rule && (!rule.backbones || rule.backbones.includes(selected));
  const rawCount = rule && training[rule.length_field];
  const count = rawCount === 0 ? rule?.length_defaults?.[selected] : rawCount;

  useEffect(() => { setOpen(false); }, [field.key, selected]);

  useEffect(() => {
    if (!open) return;
    const dismiss = (event: PointerEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpen(false);
    };
    document.addEventListener("pointerdown", dismiss);
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("pointerdown", dismiss);
      document.removeEventListener("keydown", escape);
    };
  }, [open]);

  if (!supported) return null;
  return (
    <span ref={root} className="parameter-list-hint"
      onPointerEnter={event => { if (event.pointerType === "mouse") setOpen(true); }}
      onPointerLeave={event => { if (event.pointerType === "mouse") setOpen(false); }}
      onBlur={event => { if (!event.currentTarget.contains(event.relatedTarget)) setOpen(false); }}>
      <button type="button" className="list-badge" aria-label={`${field.key} 支持列表`}
        aria-expanded={open} aria-describedby={open ? id : undefined}
        onFocus={event => { if (event.currentTarget.matches(":focus-visible")) setOpen(true); }}
        onClick={() => setOpen(true)}>list</button>
      {open && <span id={id} role="tooltip" className="parameter-list-tooltip">
        {rule?.attractor_count_field
          ? `支持单值、K/L 一维列表或二维层×attractor 列表。一维长度优先匹配所有层的 K，否则匹配 L；L=K 时优先 K。二维外层长度为 1 或 L，每行长度为 1 或该层 K。当前 L=${count}。`
          : <>支持单值或逐层列表；单值应用于全部层，列表长度须为 L
            {Number.isSafeInteger(count) && Number(count) > 0 ? `（当前 ${count}）` : ""}。</>}
      </span>}
    </span>
  );
}
