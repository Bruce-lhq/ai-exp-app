import { useEffect, useState } from "react";
import { Copy, Download, Plus, Save, GripVertical } from "lucide-react";
import { api, download, items } from "../../app/api";
import { move } from "../parameters/values";
import { commonMetrics, metricOptions } from "./metrics";
export type Column = {
  id: string;
  kind: string;
  field?: string;
  aggregate?: string;
  title: string;
  parent_id?: string;
  format?: any;
};
export function TablePanel({
  ids,
  history,
  notify,
  metrics = commonMetrics,
}: {
  ids: string[];
  history: any[];
  notify: (s: string) => void;
  metrics?: string[];
}) {
  const [templates, setTemplates] = useState<any[]>([]),
    [template, setTemplate] = useState(""),
    [columns, setColumns] = useState<Column[]>([]),
    [baseline, setBaseline] = useState(""),
    [result, setResult] = useState<any>({
      headers: [],
      rows: [],
      markdown: "",
      warnings: [],
    }),
    [edit, setEdit] = useState(false),
    [drag, setDrag] = useState(0),
    [fallback, setFallback] = useState(false),
    [difference, setDifference] = useState(false),
    [parameterChoice, setParameterChoice] = useState("");
  const [templateLoaded, setTemplateLoaded] = useState(false);
  const [columnKind, setColumnKind] = useState("parameter");
  const [metricChoice, setMetricChoice] = useState("val_ppl");
  const [deltaParent, setDeltaParent] = useState("");
  const deltaCandidates = columns.filter((c) => c.kind === "metric" && !columns.some((d) => d.kind === "metric_delta" && d.parent_id === c.id));
  const selectedDeltaParent = deltaCandidates.some((c) => c.id === deltaParent) ? deltaParent : deltaCandidates[0]?.id || "";
  const [parameterEdits, setParameterEdits] = useState<Record<string, Record<string, string>>>({});
  const [parameterRevision, setParameterRevision] = useState(0);
  function originalParameter(identity: string, field: string) {
    const h = history.find((h) => h.id === identity);
    if (Array.isArray(h?.parameter_original_fields)) return h.parameter_original_fields.includes(field);
    const p = h?.original_parameters || h?.parameters || {};
    return [p, p.training, p.runtime].some((group) => group && Object.hasOwn(group, field));
  }
  function parameterText(identity: string, field: string) {
    const parameters = history.find((h) => h.id === identity)?.parameters || {};
    const value = parameterEdits[identity]?.[field] ?? parameters[field] ?? parameters.training?.[field] ?? parameters.runtime?.[field];
    return value == null ? "" : typeof value === "object" ? JSON.stringify(value) : String(value);
  }
  const selectedHistory = history.filter((h) => ids.includes(h.id));
  function parameterDiffers(field: string) {
    return new Set(selectedHistory.map((h) => JSON.stringify(
      parameterEdits[h.id]?.[field] ?? h.parameters?.training?.[field] ?? h.parameters?.[field],
    ))).size > 1;
  }
  const parameterFields = [...new Set(selectedHistory.flatMap((h) => Object.keys(h.parameters?.training || h.parameters || {})))]
    .filter(parameterDiffers);
  const selectedParameterChoice = parameterFields.includes(parameterChoice) ? parameterChoice : "";
  const [rowOrder, setRowOrder] = useState<string[]>(ids), [rowDrag, setRowDrag] = useState(0);
  const selectedBaseline = ids.includes(baseline) ? baseline : "";
  const selectedOrder = [...rowOrder.filter(id => ids.includes(id)), ...ids.filter(id => !rowOrder.includes(id))];
  const orderedIds = selectedBaseline
    ? [selectedBaseline, ...selectedOrder.filter((id) => id !== selectedBaseline)]
    : selectedOrder;
  useEffect(() => {
    setRowOrder(ids);
    setBaseline(current => ids.includes(current) ? current : "");
  }, [JSON.stringify(ids)]);
  useEffect(() => {
    api("/api/templates")
      .then((x) => {
        const list = items(x);
        setTemplates(list);
        if (list[0]) {
          setTemplate(list[0].id);
          setColumns(list[0].columns);
          setTemplateLoaded(true);
        }
      })
      .catch((e) => notify(e.message));
  }, []);
  useEffect(() => {
    if (!templateLoaded || !template) return;
    const timer = window.setTimeout(() => {
      const current = templates.find((t) => t.id === template);
      if (!current) return;
      api(`/api/templates/${template}`, { name: current.name, columns }, "PUT").catch(() => {});
    }, 450);
    return () => window.clearTimeout(timer);
  }, [template, templateLoaded, JSON.stringify(columns)]);
  const effective = columns.filter(
    (c) =>
      !difference ||
      c.kind !== "parameter" ||
      parameterDiffers(c.field || ""),
  );
  useEffect(() => {
    let alive = true;
    if (!columns.length) return;
    api("/api/analysis/table", {
      history_ids: orderedIds,
      baseline_id: selectedBaseline || null,
      columns: effective,
    })
      .then((x) => {
        if (alive) setResult(x);
      })
      .catch((e) => notify(e.message));
    return () => {
      alive = false;
    };
  }, [JSON.stringify(orderedIds), selectedBaseline, JSON.stringify(effective), parameterRevision, JSON.stringify(history.map((h) => [h.id, h.content_revision]))]);
  async function saveParameter(identity: string, field: string, value: string) {
    try {
      await api(`/api/history/${identity}/parameters`, { field, value }, "PATCH");
      setParameterEdits((current) => ({ ...current, [identity]: { ...current[identity], [field]: value.trim() } }));
      setParameterRevision((value) => value + 1);
      notify("缺失参数的补充已保存，原始 args 保持不变");
    } catch (error) {
      notify(`保存失败：${(error as Error).message}`);
    }
  }
  async function save(asNew: boolean) {
    try {
      const name = asNew
        ? prompt("新模板名称")
        : templates.find((t) => t.id === template)?.name;
      if (!name) return;
      const t = await api(
        asNew ? "/api/templates" : `/api/templates/${template}`,
        { name, columns },
        asNew ? "POST" : "PUT",
      );
      setTemplates(items(await api("/api/templates")));
      setTemplate(t.id || template);
      notify("表格模板已保存");
    } catch (e) {
      notify((e as Error).message);
    }
  }
  function update(id: string, change: Partial<Column>) {
    const normalized = typeof change.title === "string" ? { ...change, title: change.title.trim() } : change;
    setColumns((cs) => cs.map((c) => (c.id === id ? { ...c, ...normalized } : c)));
  }
  function add(kind: string) {
    const field =
      kind === "metric"
        ? metricChoice
        : null;
    if ((kind === "metric" || kind === "parameter") && !field) return;
    const id = crypto.randomUUID();
    const c: Column = {
      id,
      kind,
      field: field || undefined,
      aggregate: kind === "metric" ? (field === "tokens_per_second" ? "final" : "min") : undefined,
      title:
        (field === "tokens_per_second" ? "速度 (tok/s)" : field) ||
        {
          notes: "备注",
          parameter_count: "参数量",
          parameter_delta: "相对 baseline 参数量",
        }[kind] ||
        kind,
    };
    setColumns((cs) => [
      ...cs,
      c,
      ...(kind === "metric"
        ? [
            {
              id: crypto.randomUUID(),
              kind: "metric_delta",
              parent_id: id,
              title: "△ vs baseline",
            },
          ]
        : []),
    ]);
  }
  function addParameter(field: string) {
    const owner = history.find((h) => h.parameter_labels?.[field] || h.parameters?.parameter_labels?.[field]);
    const title = owner?.parameter_labels?.[field] || owner?.parameters?.parameter_labels?.[field] || field;
    setColumns((cs) => [...cs, { id: crypto.randomUUID(), kind: "parameter", field, title }]);
  }
  function addDelta() {
    if (!selectedDeltaParent) return;
    setColumns((cs) => cs.flatMap((c) => c.id === selectedDeltaParent
      ? [c, { id: crypto.randomUUID(), kind: "metric_delta", parent_id: c.id, title: "△ vs baseline" }]
      : [c]));
  }
  return (
    <section className="panel table-panel">
      <div className="panel-heading">
        <div>
          <h3>实验列表</h3>
          <small className="muted">
            已记录超参数只读，缺失字段可补填。差值使用原始精度计算。
          </small>
        </div>
        <div className="row">
          <button
            disabled={!result.markdown}
            onClick={async () => {
              try {
                await navigator.clipboard.writeText(result.markdown);
                notify("Markdown 已复制");
              } catch {
                setFallback(true);
              }
            }}
          >
            <Copy size={14} />
            复制 Markdown
          </button>
          <button
            disabled={!result.markdown}
            onClick={() =>
              download(
                result.markdown,
                "实验对比.md",
                "text/markdown;charset=utf-8",
              )
            }
          >
            <Download size={14} />
            下载 .md
          </button>
        </div>
      </div>
      <div className="toolbar">
        <label>
          表格模板
          <select
            value={template}
            onChange={(e) => {
              setTemplate(e.target.value);
              setColumns(
                structuredClone(
                  templates.find((t) => t.id === e.target.value)?.columns || [],
                ),
              );
            }}
          >
            {templates.map((t) => (
              <option key={t.id} value={t.id}>
                {t.name}
              </option>
            ))}
          </select>
        </label>
        <label>
          Baseline
          <select
            value={selectedBaseline}
            onChange={(e) => {
              setBaseline(e.target.value);
              if (e.target.value) setRowOrder((current) => [e.target.value, ...current.filter((id) => id !== e.target.value)]);
            }}
          >
            <option value="">未选择</option>
            {history.filter((h) => ids.includes(h.id)).map((h) => (
              <option key={h.id} value={h.id}>
                {h.name || h.display_name}
              </option>
            ))}
          </select>
        </label>
        <label className="check">
          <input
            type="checkbox"
            checked={difference}
            onChange={(e) => setDifference(e.target.checked)}
          />
          超参数只看差异
        </label>
        <button onClick={() => setEdit(!edit)}>
          {edit ? "收起列设置" : "编辑列与模板"}
        </button>
      </div>
      {edit && (
        <div className="template-editor">
          {columns.map((c, i) => (
            <div
              className="column-editor"
              key={c.id}
              draggable
              onDragStart={() => setDrag(i)}
              onDragOver={(e) => e.preventDefault()}
              onDrop={() => setColumns(move(columns, drag, i))}
            >
              <GripVertical size={14} />
              <label>
                列头
                <input
                  aria-label={`列头 ${c.field || c.kind}`}
                  value={c.title}
                  onChange={(e) => update(c.id, { title: e.target.value })}
                />
              </label>
              <small>{c.field || c.kind}</small>
              {c.kind === "metric" && (
                <select
                  aria-label="统计方式"
                  value={c.aggregate}
                  onChange={(e) => update(c.id, { aggregate: e.target.value })}
                >
                  <option value="min">min / best</option>
                  <option value="max">max</option>
                  <option value="final">final</option>
                </select>
              )}
              {!["notes", "name"].includes(c.kind) && (
                <>
                  <select aria-label={`数字格式 ${c.title}`} style={{ width: "calc(6em + 30px)", minWidth: 0 }}
                    value={c.format?.type === "compact" ? "compact" : "fixed"}
                    onChange={(e) => update(c.id, { format: { type: e.target.value, digits: Math.max(e.target.value === "compact" ? 1 : 0, c.format?.digits ?? 2) } })}>
                    <option value="compact">有效位数</option><option value="fixed">小数点后位数</option>
                  </select>
                  <input className="digits" aria-label={`位数 ${c.title}`} type="number"
                    style={{ width: `calc(${(c.format?.digits ?? 2) >= 10 ? 2 : 1}ch + 30px)`, minWidth: 0, paddingInline: 4 }}
                    min={c.format?.type === "compact" ? 1 : 0} max={12}
                    value={c.format?.digits ?? 2}
                    onChange={(e) => {
                      const digits = Number(e.target.value);
                      if (Number.isInteger(digits) && digits >= (c.format?.type === "compact" ? 1 : 0) && digits <= 12)
                        update(c.id, { format: { type: c.format?.type === "compact" ? "compact" : "fixed", digits } });
                    }} />
                </>
              )}
              <button
                className="icon"
                aria-label="移除此列"
                onClick={() =>
                  setColumns((cs) =>
                    cs.filter((x) => x.id !== c.id && x.parent_id !== c.id),
                  )
                }
              >
                ×
              </button>
            </div>
          ))}
          <div className="toolbar">
            <label>类型：<select aria-label="列类型" value={columnKind} onChange={(e) => setColumnKind(e.target.value)}>
              <option value="parameter">超参数</option><option value="metric">指标</option>
            </select></label>
            {columnKind === "parameter" ? <label>选择超参数：
              <select aria-label="选择超参数列" value={selectedParameterChoice} onChange={(e) => setParameterChoice(e.target.value)}>
                <option value="">请选择</option>
                {parameterFields.map((field) => { const owner = selectedHistory.find((h) => h.parameter_labels?.[field] || h.parameters?.parameter_labels?.[field]); return <option key={field} value={field}>{owner?.parameter_labels?.[field] || owner?.parameters?.parameter_labels?.[field] || field}</option>; })}
              </select>
            </label> : <label>选择指标：
              <select aria-label="选择指标列" value={metricChoice} onChange={(e) => setMetricChoice(e.target.value)}>
                {metricOptions([...metrics, "tokens_per_second"]).map((metric) => <option key={metric} value={metric}>{metric === "tokens_per_second" ? "速度 (tok/s)" : metric}</option>)}
              </select>
            </label>}
            <button disabled={columnKind === "parameter" && !selectedParameterChoice} onClick={() => columnKind === "parameter" ? addParameter(selectedParameterChoice) : add("metric")}><Plus size={14} />添加</button>
            <button onClick={() => add("notes")}>备注列</button>
            <select aria-label="差值对应指标列" value={selectedDeltaParent} disabled={!deltaCandidates.length} onChange={(e) => setDeltaParent(e.target.value)}>
              {!deltaCandidates.length && <option value="">所有指标均已添加差值列</option>}
              {deltaCandidates.map((c) => <option key={c.id} value={c.id}>{c.title} ({c.aggregate || "final"})</option>)}
            </select>
            <button disabled={!selectedDeltaParent} onClick={addDelta}>△ vs baseline</button>
            <button onClick={() => save(false)}>
              <Save size={14} />
              保存当前模板
            </button>
            <button onClick={() => save(true)}>另存新模板</button>
          </div>
        </div>
      )}
      {result.warnings?.length > 0 && (
        <p className="warning">
          {result.warnings.map((x: any) => x.message || x).join("；")}
        </p>
      )}
      <div className="table-scroll">
        <table>
          <thead>
            <tr>
              <th aria-label="拖动排序" />
              {result.headers?.map((h: string, i: number) => (
                <th key={i}>{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {result.rows?.map((row: any[], i: number) => (
              <tr key={orderedIds[i] || i} draggable onDragStart={() => setRowDrag(i)} onDragOver={(e) => e.preventDefault()} onDrop={() => setRowOrder(move(orderedIds, rowDrag, i))}>
                <td className="drag-cell"><GripVertical size={14} /></td>
                {row.map((cell: any, j: number) => (
                  <td key={j}>{effective[j]?.kind === "parameter" && !originalParameter(orderedIds[i], effective[j].field!) ? (
                    <input
                      key={`${orderedIds[i]}:${effective[j].field}:${cell}`}
                      aria-label={`${history.find((h) => h.id === orderedIds[i])?.name || orderedIds[i]} ${effective[j].title}`}
                      defaultValue={cell ?? ""}
                      onFocus={(e) => { e.target.value = parameterText(orderedIds[i], effective[j].field!); }}
                      onBlur={(e) => {
                        const value = e.target.value.trim();
                        e.target.value = value;
                        if (value !== parameterText(orderedIds[i], effective[j].field!))
                          void saveParameter(orderedIds[i], effective[j].field!, value);
                        else e.target.value = cell ?? "";
                      }}
                      onKeyDown={(e) => { if (e.key === "Enter") e.currentTarget.blur(); }}
                    />
                  ) : effective[j]?.kind === "notes" ? (
                    <input key={`${orderedIds[i]}:notes:${cell}`} aria-label={`${history.find((h) => h.id === orderedIds[i])?.name || orderedIds[i]} 备注`}
                      defaultValue={cell ?? ""}
                      onBlur={async (e) => {
                        const value = e.target.value.trim();
                        e.target.value = value;
                        if (value === (cell ?? "")) return;
                        try {
                          await api(`/api/history/${orderedIds[i]}`, { notes: value }, "PATCH");
                          setParameterRevision((n) => n + 1);
                          notify("备注已保存");
                        } catch (error) { notify(`保存失败：${(error as Error).message}`); }
                      }}
                      onKeyDown={(e) => { if (e.key === "Enter") e.currentTarget.blur(); }} />
                  ) : cell ?? "—"}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
        {!ids.length && <p className="empty">勾选历史实验以生成对比表格。</p>}
      </div>
      {fallback && (
        <label>
          自动复制不可用，请选择并复制以下内容
          <textarea
            readOnly
            rows={8}
            value={result.markdown}
            onFocus={(e) => e.target.select()}
          />
        </label>
      )}
    </section>
  );
}
