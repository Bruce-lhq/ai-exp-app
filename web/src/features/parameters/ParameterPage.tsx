import { useEffect, useState, useRef } from "react";
import {
  Star,
  GripVertical,
  FolderOpen,
  Play,
  Plus,
  Download,
  Upload,
  RotateCcw,
  Save,
  Pencil,
} from "lucide-react";
import {
  api,
  download,
  items,
  type Field,
  type Parameters,
} from "../../app/api";
import { DirectoryPicker, Empty } from "../../app/ui";
import { displayNumber, move, parseValue, sameFieldValue, fieldChoices } from "./values";
import { ParameterMultiSelect } from "./ParameterMultiSelect";
import { ParameterListBadge } from "./ParameterListBadge";
import { formatParameterCount, parameterCount, trainableParameterCount, derivedParameters, previewEvaluator, previewTraining, type ParameterPreview } from "./preview";
import type { QueueDraft, QueueEditRun } from "./queueEdit";
import { submitExperiment } from "./submissions";
type Display = {
  order?: string[];
  aliases?: Record<string, string>;
  tags?: Record<string, string>;
  stars?: string[];
};
export function ParameterPage({
  notify,
  historical,
  onHistoricalLoaded, queueEditing, onQueueDraft, onQueueSave, onQueueCancel,
}: {
  notify: (s: string) => void;
  historical?: Parameters | null;
  onHistoricalLoaded?: () => void;
  queueEditing?: QueueEditRun;
  onQueueDraft?: (draft: QueueDraft) => void;
  onQueueSave?: (parameters: Parameters, name: string) => Promise<void>;
  onQueueCancel?: () => Promise<void>;
}) {
  const [projects, setProjects] = useState<any[]>([]),
    [project, setProject] = useState(""),
    [schema, setSchema] = useState<Field[]>([]),
    [preview, setPreview] = useState<ParameterPreview>(),
    [workersParameter, setWorkersParameter] = useState<string | undefined>(),
    [elasticGpus, setElasticGpus] = useState(false),
    [presets, setPresets] = useState<any[]>([]),
    [preset, setPreset] = useState(""),
    [params, setParams] = useState<Parameters>({
      training: {},
      runtime: { gpu_count: 1 },
    }),
    [display, setDisplay] = useState<Display>({}),
    [errors, setErrors] = useState<Record<string, string>>({}),
    [draft, setDraft] = useState<Record<string, string>>({}),
    [browse, setBrowse] = useState(false),
    [filter, setFilter] = useState(""),
    [difference, setDifference] = useState(false),
    [runName, setRunName] = useState(""),
    [busy, setBusy] = useState(false),
    [code, setCode] = useState(""),
    [refs, setRefs] = useState<string[]>([]),
    [drag, setDrag] = useState(""),
    [warning, setWarning] = useState("");
  const base = `/api/projects/${project}`;
  const [clean, setClean] = useState("");
  const [resume, setResume] = useState<Parameters['resume']>();
  const generation = useRef(0);
  const [loadedProject, setLoadedProject] = useState("");
  const [loadError, setLoadError] = useState("");
  const [reload, setReload] = useState(0);
  const effectiveTraining = previewTraining(preview, schema, params.training);
  const derived = derivedParameters(preview, schema, params.training);
  useEffect(() => {
    setErrors(current => {
      const next = { ...current };
      for (const field of schema) {
        if (!field.layerwise || !(field.key in params.training)) continue;
        try {
          parseValue(draft[field.key] ?? displayNumber(params.training[field.key]), field, effectiveTraining);
          delete next[field.key];
        } catch (error) { next[field.key] = (error as Error).message; }
      }
      return JSON.stringify(next) === JSON.stringify(current) ? current : next;
    });
  }, [schema, params.training, draft, preview]);
  const dirty = JSON.stringify(params) !== clean || Object.values(errors).some(Boolean);
  useEffect(() => {
    if (historical?.project_id && project && historical.project_id !== project) {
      setProject(historical.project_id);
      return;
    }
    if (!historical || !project || busy || loadedProject !== project) return;
    let alive = true;
    const training = historical.training || historical;
    const parameters = { training, runtime: historical.runtime || params.runtime };
    api(`${base}/parameters/validate`, { parameters, resume_ticket: historical.training && historical.resume?.ticket }).then((result) => {
      if (!alive) return;
      if (result.schema) {
        setSchema(result.schema.fields); setPreview(result.schema.preview);
        setWorkersParameter(result.schema.workers_parameter);
      }
      const next = result.parameters;
      // Retain invalid imported values so they can be corrected instead of silently discarded.
      for (const error of result.errors || []) {
        if (error.field in training) next.training[error.field] = training[error.field];
      }
      setParams(next);
      // A flat args.json may contain an old checkpoint path, not a validated resume ticket.
      setResume(historical.training && historical.resume && typeof historical.resume === "object"
        && typeof historical.resume.ticket === "string" && typeof historical.resume.path === "string"
        ? historical.resume : undefined);
      if (historical.display_name) setRunName(historical.display_name);
      setDraft({});
      setErrors(Object.fromEntries((result.errors || []).map((error: any) => [error.field, error.message])));
      setWarning((result.warnings || []).map((w: any) => `${w.field ? w.field + '：' : ''}${w.message || w}`).join('；'));
      setPreset(""); setFilter(""); setDifference(false);
      onHistoricalLoaded?.();
      notify(result.errors?.length ? "历史参数已载入，请修正标出的不兼容值" : "历史实验参数已载入编辑区");
    }).catch((error) => { if (alive) notify(`参数载入失败：${error.message}`); });
    return () => { alive = false; };
  }, [historical, busy, schema, loadedProject, project]);
  useEffect(() => {
    let alive = true;
    setLoadError("");
    if (queueEditing) {
      setProjects([{id: queueEditing.project_id, name: queueEditing.project_name}]);
      setProject(queueEditing.project_id); return;
    }
    api("/api/projects")
      .then((d) => {
        if (!alive) return;
        const p = items(d);
        setProjects(p);
        setProject((current) => p.some((item) => item.id === current) ? current : p.find((item) => item.is_default)?.id || p[0]?.id || "");
      })
      .catch((e) => { if (alive) setLoadError(e.message); });
    return () => { alive = false; };
  }, [reload]);
  useEffect(() => {
    const synced = () => {
      api("/api/projects", undefined, undefined, { background: true }).then(value => setProjects(items(value))).catch(() => {});
      if (project) api(`${base}/presets`, undefined, undefined, { background: true }).then(value => setPresets(items(value))).catch(() => {});
    };
    window.addEventListener("workspace-sync-changed", synced);
    return () => window.removeEventListener("workspace-sync-changed", synced);
  }, [project]);
  useEffect(() => {
    if (!project) return;
    if (queueEditing) {
      const schema = queueEditing.schema;
      const initial = structuredClone(queueEditing.edit.draft);
      setSchema(schema.fields); setPreview(schema.preview); setWorkersParameter(schema.integration?.runtime?.workers_parameter); setElasticGpus(schema.integration?.runtime?.gpu_allocation === "elastic");
      setParams(initial.parameters); setClean(JSON.stringify(initial.parameters)); setRunName(initial.display_name);
      setDraft(initial.inputs || {}); setLoadedProject(project); setLoadError(""); setBusy(false);
      setCode(queueEditing.code?.ref || "");
      const invalid: Record<string,string> = {};
      for (const field of schema.fields) if (field.key in (initial.inputs || {})) {
        try { parseValue(initial.inputs![field.key], field, previewTraining(schema.preview, schema.fields, initial.parameters.training)); }
        catch (error) { invalid[field.key] = (error as Error).message; }
      }
      setErrors(invalid);
      api(`${base}/parameter-display`, undefined, undefined, {background:true}).then(setDisplay).catch(() => {});
      return;
    }
    setBusy(true);
    setResume(undefined);
    setLoadedProject("");
    setRefs([]);
    const requestGeneration = ++generation.current;
    let alive = true;
    (async () => {
      const s = await api(`${base}/schema`, { refresh: false });
      const [p, i, d] = await Promise.all([
        api(`${base}/presets`), api(`${base}/editor-initial`),
        api(`${base}/parameter-display`),
      ]);
      if (!alive || generation.current !== requestGeneration) return;
      setSchema(s.fields || []); setPreview(s.preview || undefined); setWorkersParameter(s.integration?.runtime?.workers_parameter); setElasticGpus(s.integration?.runtime?.gpu_allocation === "elastic"); setPresets(items(p));
      const initial = {training:i.training || {}, runtime:i.runtime || {gpu_count:1}};
      setParams(initial); setClean(JSON.stringify(initial));
      setDisplay(d || {}); setDraft({}); setErrors({}); setPreset("");
      setLoadedProject(project);
      setCode(s.code?.ref || "");
      setWarning((s.warnings || []).map((x:any)=>x.message || x).join("；"));
    })().catch(e => {if(alive)setLoadError(e.message)}).finally(()=>{if(alive)setBusy(false)});
    api(`${base}/inspect`, {}, undefined, { background: true }).then((c) => {
      if (alive && generation.current === requestGeneration)
        setRefs((c.branches || c.refs || []).map((x: any) => typeof x === "string" ? x : x.name));
    }).catch(() => {});
    return () => {alive = false};
  }, [project, reload]);
  useEffect(() => {
    if (queueEditing && loadedProject === project && project)
      onQueueDraft?.({ parameters: params, display_name: runName, inputs: draft });
  }, [params, runName, draft, loadedProject]);
  async function action(fn: () => Promise<void>) {
    setBusy(true);
    try {
      await fn();
    } catch (e) {
      notify((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function validate() {
    const v = await api(`${base}/parameters/validate`, {
      parameters: params,
      resume_ticket: resume?.ticket,
      code: { kind: code ? "ref" : "working_tree", ref: code || null },
    });
    if (v.errors?.length) {
      setErrors(
        Object.fromEntries(v.errors.map((x: any) => [x.field, x.message])),
      );
      throw new Error("请先修正参数错误");
    }
    setWarning((v.warnings || []).map((x: any) => x.message || x).join("；"));
    setParams(v.parameters);
    return v.parameters;
  }
  async function save(asNew: boolean) {
    const p = await validate();
    const name = asNew
      ? prompt("新参数组名称")
      : presets.find((x) => x.id === preset)?.name;
    if (!name) return;
    const saved = await api(
      asNew ? `${base}/presets` : `${base}/presets/${preset}`,
      { name, parameters: p },
      asNew ? "POST" : "PUT",
    );
    setPresets(items(await api(`${base}/presets`)));
    setPreset(saved.id); setClean(JSON.stringify(p)); setDraft({});
    notify("参数组已保存");
  }
  function changeChoice(key: string, value: unknown) {
    const training = { ...params.training, [key]: value };
    const adjusted: string[] = [];
    for (const field of schema) {
      if (field.choices_when?.field !== key) continue;
      const choices = fieldChoices(field, training, !!resume || !!queueEditing?.resume_path);
      if (choices.length && !choices.includes(training[field.key])) {
        training[field.key] = choices.includes(field.default) ? field.default : choices[0];
        adjusted.push(`${field.key} 已自动切换为 ${training[field.key]}`);
      }
    }
    setParams(p => ({ ...p, training }));
    if (adjusted.length) notify(adjusted.join("；"));
  }
  async function load(p: any) {
    if (
      dirty &&
      !confirm("载入后将替换当前编辑区，是否继续？")
    )
      return;
    let parameters = structuredClone(p.parameters);
    if (schema.some(field => field.aliases?.some(alias => (typeof alias === "string" ? alias : alias.key) in parameters.training) ||
      field.layerwise?.allow_inf && field.default === "inf" && parameters.training[field.key] === null)) {
      try {
        const result = await api(`${base}/parameters/validate`, { parameters });
        for (const error of result.errors || []) if (error.field in parameters.training) result.parameters.training[error.field] = parameters.training[error.field];
        parameters = result.parameters;
        setWarning((result.warnings || []).map((w: any) => `${w.field}：${w.message}`).join("；"));
      } catch (error) { notify((error as Error).message); return; }
    }
    setParams(parameters);
    setResume(undefined);
    setClean(JSON.stringify(parameters));
    setPreset(p.id);
    setDraft({});
    setErrors({});
  }
  function changeDisplay(next: Display) {
    setDisplay(next);
    api(`${base}/parameter-display`, next, "PATCH").catch((e) =>
      notify(e.message),
    );
  }
  const sorted = [...schema]
    .sort((a, b) => {
      const star =
        Number(display.stars?.includes(b.key) || false) -
        Number(display.stars?.includes(a.key) || false);
      if (star) return star;
      const order = display.order || schema.map((f) => f.key);
      return order.indexOf(a.key) - order.indexOf(b.key);
    })
    .filter(
      (f) =>
        (!f.visible_when || f.visible_when.values.includes(params.training[f.visible_when.field])) &&
        (!difference || !sameFieldValue(params.training[f.key], f.default, f)) &&
        `${f.key} ${display.aliases?.[f.key] || ""} ${display.tags?.[f.key] || ""}`
          .toLowerCase()
          .includes(filter.toLowerCase()),
    );
  const invalid = loadedProject !== project || !!loadError || Object.values(errors).some(Boolean);
  const count = parameterCount(preview, schema, params.training, invalid);
  const trainableCount = trainableParameterCount(preview, schema, params.training, invalid);
  function automatic(field: Field) {
    const rule = preview?.automatic?.[field.key];
    const raw = Object.hasOwn(params.training, field.key) ? params.training[field.key] : field.default;
    const active = !!rule && raw === rule.sentinel;
    let value: unknown;
    if (active && !Object.values(errors).some(Boolean)) {
      try { value = previewEvaluator(preview!, schema, params.training).parameter(field.key); } catch { /* Invalid dependencies stay visibly unresolved. */ }
    }
    return { rule, active, value };
  }
  return (
    <>
      <div className="page-heading">
        <div>
          <span className="eyebrow">CONFIGURE</span>
          <h1>配置实验</h1>
          <p>项目通过 workbench.project.json 定义启动命令、参数与指标文件。</p>
        </div>
        {!queueEditing && <button onClick={() => setBrowse(true)}>
          <Plus size={16} />
          添加云端项目
        </button>}
      </div>
      {loadError && <div className="warning" role="alert">
        {loadError} <button onClick={() => { setLoadError(""); setReload((value) => value + 1); }}>重新加载配置</button>
      </div>}
      <section className="panel project-bar">
        <label>
          常用项目
          <select value={project} disabled={busy || !!queueEditing}
            onChange={(e) => {if(!dirty || confirm("切换项目将替换编辑区，是否继续？"))setProject(e.target.value)}}>
            <option value="">选择项目</option>
            {projects.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>
        </label>
        <label>
          代码版本
          <select
            value={code} disabled={!!queueEditing}
            onChange={(e) => {
              setCode(e.target.value);
              action(async () => {
                const s = await api(`${base}/schema`, {
                  code: {
                    kind: e.target.value ? "ref" : "working_tree",
                    ref: e.target.value || null,
                  },
                });
                setSchema(s.fields); setPreview(s.preview || undefined); setWorkersParameter(s.integration?.runtime?.workers_parameter); setElasticGpus(s.integration?.runtime?.gpu_allocation === "elastic");
                const v = await api(`${base}/parameters/validate`, { parameters: params });
                setWarning((v.warnings || []).map((w: any) => w.message || w).join("；"));
                setErrors(Object.fromEntries((v.errors || []).map((error: any) => [error.field, error.message])));
                if (!v.errors?.length) {
                  setParams(v.parameters);
                  setDraft({});
                }
              });
            }}
          >
            <option value="">{queueEditing ? "入队时冻结快照" : "当前工作目录（包含未提交修改）"}</option>
            {queueEditing && code && <option value={code}>入队快照 · {code}</option>}
            {refs.map((r) => (
              <option key={r}>{r}</option>
            ))}
          </select>
        </label>
        {project && !queueEditing && <button disabled={busy} onClick={()=>action(async()=>{
          const ref=prompt("输入分支、标签或 commit SHA",code); if(ref===null)return;
          const result=await api(`${base}/schema`,{code:{kind:ref?'ref':'working_tree',ref:ref||null}});
          setCode(ref); setSchema(result.fields); setPreview(result.preview || undefined); setWorkersParameter(result.integration?.runtime?.workers_parameter); setElasticGpus(result.integration?.runtime?.gpu_allocation === "elastic"); if(ref&&!refs.includes(ref))setRefs([...refs,ref]);
          const v=await api(`${base}/parameters/validate`,{parameters:params});
          setWarning((v.warnings||[]).map((w:any)=>w.message||w).join('；'));
          setErrors(Object.fromEntries((v.errors||[]).map((e:any)=>[e.field,e.message])));
          if(!v.errors?.length){setParams(v.parameters);setDraft({})}
        })}>选择 commit / 标签</button>}
        {project && !queueEditing && (
          <>
            <button
              onClick={() =>
                action(async () => {
                  const name = prompt(
                    "项目新名称",
                    projects.find((p) => p.id === project)?.name,
                  );
                  if (name) {
                    await api(base, { name }, "PATCH");
                    setProjects(items(await api("/api/projects")));
                  }
                })
              }
            >
              重命名
            </button>
            <button
              className="subtle"
              onClick={() =>
                action(async () => {
                  if (confirm("从常用区移除此项目？远端代码不会删除。")) {
                    await api(base, undefined, "DELETE");
                    const p = items(await api("/api/projects"));
                    setProjects(p);
                    setProject(p[0]?.id || "");
                  }
                })
              }
            >
              移除
            </button>
          </>
        )}
      </section>
      {!project ? (
        <Empty>
          <FolderOpen size={30} />
          <h3>添加你的第一个项目</h3>
          <p>浏览云端 GPU 目录，选择包含训练入口的代码目录。</p>
          <button className="primary" onClick={() => setBrowse(true)}>
            选择云端目录
          </button>
        </Empty>
      ) : (
        <>
          <div className="split">
            {queueEditing ? <aside className="panel preset-panel"><h3>编辑队列任务</h3><p>使用入队时的代码快照</p>{queueEditing.resume_path && <p>严格续跑：保留原 checkpoint，保存时重新检查兼容性。</p>}</aside> : <aside className="panel preset-panel">
              <h3>参数组</h3>
              <p className="muted">载入到编辑区，原组保持不变。</p>
              {presets.map((p) => (
                <div
                  key={p.id}
                  className={`preset ${preset === p.id ? "selected" : ""}`}
                >
                  <button onClick={() => load(p)}>{p.name}</button>
                  <button
                    title="导出 JSON"
                    className="icon"
                    onClick={() =>
                      download(
                        JSON.stringify(p.parameters, null, 2),
                        `${p.name}.json`,
                        "application/json",
                      )
                    }
                  >
                    <Download size={14} />
                  </button>
                  <button
                    className="icon"
                    title="重命名参数组"
                    aria-label={`重命名参数组 ${p.name}`}
                    onClick={() => {
                      const name = prompt("参数组新名称", p.name)?.trim();
                      if (name === undefined || name === p.name) return;
                      if (!name) { notify("参数组名称不能为空"); return; }
                      action(async () => {
                        const updated = await api(`${base}/presets/${p.id}`, { name }, "PATCH");
                        setPresets(current => current.map(item => item.id === p.id ? updated : item));
                      });
                    }}
                  >
                    <Pencil size={14} />
                  </button>
                  <button
                    className="icon"
                    title="删除参数组"
                    onClick={() =>
                      action(async () => {
                        if (confirm(`删除参数组「${p.name}」？`)) {
                          await api(
                            `${base}/presets/${p.id}`,
                            undefined,
                            "DELETE",
                          );
                          if (preset === p.id) setPreset("");
                          setPresets(items(await api(`${base}/presets`)));
                        }
                      })
                    }
                  >
                    ×
                  </button>
                </div>
              ))}
              <label className="button file-button">
                <Upload size={15} />从 JSON 导入到应用
                <input
                  type="file"
                  accept=".json,application/json"
                  onChange={(e) => {
                    const file = e.target.files?.[0];
                    if (file)
                      action(async () => {
                        const document = JSON.parse(await file.text());
                        const name = prompt(
                          "导入的参数组名称",
                          file.name.replace(/\.json$/, ""),
                        );
                        if (!name) return;
                        const r = await api(`${base}/presets/import`, {
                          name,
                          document,
                        });
                        setPresets(items(await api(`${base}/presets`)));
                        setWarning(
                          (r.warnings || [])
                            .map((x: any) => x.message || x)
                            .join("；"),
                        );
                        notify("参数组已导入应用，编辑区未改变");
                      });
                    e.target.value = "";
                  }}
                />
              </label>
              <button
                onClick={() => {
                  const rows = schema.map(
                    (f) =>
                      `| ${f.kind} | ${f.key} | ${JSON.stringify(params.training[f.key]) ?? "—"} |`,
                  );
                  download(
                    `| 类型 | 参数名称 | 默认值 |\n| --- | --- | --- |\n${rows.join("\n")}`,
                    "参数组.md",
                  );
                }}
              >
                <Download size={14} />
                导出 Markdown 参数表
              </button>
            </aside>}
            <section className="panel editor">
              <div className="panel-heading">
                <div>
                  <h3 className="parameter-editor-title">当前参数 {dirty && <span className="count">未保存修改</span>}
                    <span className="parameter-count" aria-label="当前配置参数量"
                      title={!preview ? "此项目暂不支持参数量预览" : invalid ? "请先修正参数后计算" : count === null ? "当前配置暂不支持参数量预览，请检查模型尺寸" : "按项目声明的公式在本地计算，不访问云端"}>
                      参数量 {count === null ? "—" : formatParameterCount(count)}
                      {preview?.trainable_parameter_count !== undefined && <> · 可训练 {trainableCount === null ? "—" : formatParameterCount(trainableCount)}</>}
                    </span>
                  </h3>
                  <span className="muted">
                    修改仅作用于编辑区 · 数值支持 K / M / B
                  </span>
                </div>
                <button
                  onClick={() => {
                    if (
                      confirm(
                        "将编辑区还原为所选源码的默认值？不会覆盖参数组。",
                      )
                    ) {
                      setResume(undefined);
                      setParams({
                        training: Object.fromEntries(
                          schema
                            .filter((f) => f.has_default)
                            .map((f) => [f.key, f.default]),
                        ),
                        runtime: params.runtime,
                      });
                      setDraft({});
                      setErrors({});
                      setPreset("");
                    }
                  }}
                >
                  <RotateCcw size={14} />
                  还原源码默认值
                </button>
              </div>
              <div className="toolbar">
                <input
                  placeholder="搜索参数、备注或标签"
                  value={filter}
                  onChange={(e) => setFilter(e.target.value)}
                />
                <label className="check">
                  <input
                    type="checkbox"
                    checked={difference}
                    onChange={(e) => setDifference(e.target.checked)}
                  />
                  只看差异
                </label>

              </div>
              {warning && <p className="warning">{warning}</p>}
              {resume && <div className="toolbar">
                <label style={{ flex: 1 }}>resume（严格续跑）<input aria-label="resume" readOnly value={resume.path} style={{ width: '100%' }} /></label>
                <span>{typeof resume.tokens_seen === "number" ? `从 ${(resume.tokens_seen / 1e9).toFixed(3)}B 恢复` : typeof resume.step === "number" ? `从 step ${displayNumber(resume.step)} 恢复` : "从已验证的 checkpoint 恢复"}</span>
                <button onClick={() => setResume(undefined)}>取消续跑</button>
                <p className="muted">请核对代码项目。启动时校验原始训练参数与 GPU 数；结果写入新实验目录。</p>
              </div>}
              <div className="parameter-list">
                {!workersParameter && <label className="parameter">
                  <span>{elasticGpus ? "GPU 上限 · 弹性用卡" : "gpu_count · 使用 GPU 数"}</span>
                  <input
                    aria-label="GPU 卡数"
                    disabled={!!resume || !!queueEditing?.resume_path}
                    type="number"
                    min="1"
                    step="1"
                    value={params.runtime.gpu_count}
                    onChange={(e) => {
                      const value = Number(e.target.value);
                      if (Number.isSafeInteger(value) && value > 0)
                        setParams((p) => ({
                          ...p,
                          runtime: { gpu_count: value },
                        }));
                    }}
                  />
                </label>}
                {elasticGpus && <p className="muted">至少 1 张空闲卡即可启动，后续空闲卡自动加入，最多使用设定上限。</p>}
                {sorted.map((f) => (
                  <div
                    className={`parameter ${errors[f.key] ? "invalid" : ""}`}
                    key={f.key}
                    draggable
                    onDragStart={() => setDrag(f.key)}
                    onDragOver={(e) => e.preventDefault()}
                    onDrop={() => {
                      const order = display.order || schema.map((x) => x.key);
                      changeDisplay({
                        ...display,
                        order: move(
                          order,
                          order.indexOf(drag),
                          order.indexOf(f.key),
                        ),
                      });
                    }}
                  >
                    <GripVertical size={15} className="grip" />
                    <button
                      className={`icon star ${display.stars?.includes(f.key) ? "active" : ""}`}
                      title="标星置顶"
                      onClick={() =>
                        changeDisplay({
                          ...display,
                          stars: display.stars?.includes(f.key)
                            ? display.stars.filter((x) => x !== f.key)
                            : [...(display.stars || []), f.key],
                        })
                      }
                    >
                      <Star size={15} />
                    </button>
                    <div className="parameter-name">
                      <div className="parameter-title">
                        <button
                          title="修改显示备注；留空恢复原名"
                          onClick={() => {
                            const alias = prompt(
                              "显示备注（留空恢复原参数名）",
                              display.aliases?.[f.key] || "",
                            );
                            if (alias !== null)
                              changeDisplay({
                                ...display,
                                aliases: { ...display.aliases, [f.key]: alias },
                              });
                          }}
                        >
                          {display.aliases?.[f.key] || f.key}
                        </button>
                        <ParameterListBadge field={f} training={effectiveTraining} />
                      </div>
                      <small title={f.help}>
                        {f.multi_select ? f.help : display.aliases?.[f.key] ? f.key : f.help || f.kind}
                      </small>
                      {derived[f.key] !== undefined && <small aria-label={`${f.key} 实际值`}>实际值：{JSON.stringify(derived[f.key])}</small>}
                    </div>
                    <div className="parameter-value">
                      {f.multi_select ? (
                        <ParameterMultiSelect field={f} value={params.training[f.key]} training={params.training}
                          onChange={value => setParams(p => ({ ...p, training: { ...p.training, [f.key]: value } }))} />
                      ) : f.kind === "boolean" ? (
                        <select
                          aria-label={f.key}
                          value={String(params.training[f.key] ?? false)}
                          onChange={(e) =>
                            setParams((p) => ({
                              ...p,
                              training: {
                                ...p.training,
                                [f.key]: e.target.value === "true",
                              },
                            }))
                          }
                        >
                          <option value="true">true</option>
                          <option value="false">false</option>
                        </select>
                      ) : f.choices?.length && f.kind !== "number_or_choice" ? (
                        <select
                          aria-label={f.key}
                          value={String(f.value_aliases?.find(alias => alias.from === params.training[f.key])?.to ?? params.training[f.key] ?? "")}
                          onChange={(e) => changeChoice(f.key, fieldChoices(f, params.training, !!resume || !!queueEditing?.resume_path).find(
                            x => String(x) === e.target.value,
                          ))}
                        >
                          {fieldChoices(f, params.training, !!resume || !!queueEditing?.resume_path).map((v) => (
                            <option key={String(v)} value={String(v)}>
                              {displayNumber(v)}
                            </option>
                          ))}
                        </select>
                      ) : (
                        <>
                          <input
                            aria-label={f.key}
                            list={
                              f.choices?.length ? `choices-${f.key}` : undefined
                            }
                            value={
                              draft[f.key] ??
                              displayNumber(automatic(f).active ? automatic(f).value : params.training[f.key] ?? "")
                            }
                            onBlur={() => {
                              if (!errors[f.key]) setDraft((current) => { const next = { ...current }; delete next[f.key]; return next; });
                            }}
                            onChange={(e) => {
                              const text = e.target.value;
                              setDraft((d) => ({ ...d, [f.key]: text }));
                              try {
                                const value = parseValue(text, f, effectiveTraining);
                                setParams((p) => ({
                                  ...p,
                                  training: { ...p.training, [f.key]: value },
                                  runtime: f.key === workersParameter && typeof value === "number" && Number.isSafeInteger(value) && value > 0 ? { gpu_count: value } : p.runtime,
                                }));
                                setErrors((p) => ({ ...p, [f.key]: "" }));
                              } catch (error) {
                                setErrors((p) => ({
                                  ...p,
                                  [f.key]: (error as Error).message,
                                }));
                              }
                            }}
                          />
                          {f.choices && (
                            <datalist id={`choices-${f.key}`}>
                              {f.choices.map((x) => (
                                <option value={typeof x === "number" ? displayNumber(x) : x} key={x} />
                              ))}
                            </datalist>
                          )}
                        </>
                      )}
                      {automatic(f).rule && <div className="parameter-auto">
                        {automatic(f).active ? <small>自动{automatic(f).value === undefined ? " · 等待有效配置" : " · 随参数自动调整"}</small> :
                          <button type="button" className="subtle" aria-label={`${f.key} 恢复自动`}
                            onClick={() => {
                              setParams(p => ({ ...p, training: { ...p.training, [f.key]: automatic(f).rule!.sentinel } }));
                              setDraft(current => { const next = { ...current }; delete next[f.key]; return next; });
                              setErrors(current => ({ ...current, [f.key]: "" }));
                            }}><RotateCcw size={11} />恢复自动</button>}
                      </div>}
                      {errors[f.key] && (
                        <small className="error">{errors[f.key]}</small>
                      )}
                    </div>
                    <button
                      className="tag"
                      onClick={() => {
                        const tag = prompt(
                          "自定义分类标签",
                          display.tags?.[f.key] || "",
                        );
                        if (tag !== null)
                          changeDisplay({
                            ...display,
                            tags: { ...display.tags, [f.key]: tag },
                          });
                      }}
                    >
                      {display.tags?.[f.key] || f.group || "＋分类"}
                    </button>
                  </div>
                ))}
              </div>
            </section>
          </div>
          <section className="submit-bar">
            <div>
              <input
                aria-label="实验名称"
                placeholder="实验名称"
                value={runName}
                onChange={(e) => setRunName(e.target.value)}
              />
              <small>
                {code || "工作目录快照"} · {elasticGpus ? "最多 " : ""}{params.runtime.gpu_count} GPU ·{" "}
                {
                  schema.filter((f) => !sameFieldValue(params.training[f.key], f.default, f))
                    .length
                }{" "}
                项参数变化
              </small>
            </div>
            {queueEditing ? <>
              <button disabled={busy} onClick={() => action(async () => { await onQueueCancel?.(); })}>取消修改</button>
              <button className="primary" disabled={busy || invalid || !runName.trim()}
                onClick={() => action(async () => { await onQueueSave?.(params, runName); })}><Save size={15}/>保存修改</button>
            </> : <>
            <button
              disabled={busy || invalid || !preset}
              onClick={() => action(() => save(false))}
            >
              <Save size={15} />
              保存到当前参数组
            </button>
            <button
              disabled={busy || invalid}
              onClick={() => action(() => save(true))}
            >
              另存为新参数组
            </button>
            {["queue", "start"].map((mode) => (
              <button
                className={mode === "start" ? "primary" : ""}
                key={mode}
                disabled={busy || invalid || !runName.trim()}
                onClick={() => {
                  try {
                    submitExperiment({
                      project_id: project,
                      display_name: runName.trim(),
                      mode,
                      parameters: params,
                      resume_ticket: resume?.ticket,
                      code: {
                        kind: code ? "ref" : "working_tree",
                        ref: code || null,
                      },
                    });
                    notify(`「${runName.trim()}」已保存为待提交任务，可继续编辑下一组`);
                  } catch (error) { notify((error as Error).message); }
                }}
              >
                {mode === "start" ? (
                  <>
                    <Play size={15} />
                    启动实验
                  </>
                ) : (
                  "加入队列"
                )}
              </button>
            ))}
            </>}
          </section>
        </>
      )}
      {browse && (
        <DirectoryPicker
          onSelect={(path) =>
            action(async () => {
              const name = prompt(
                "项目名称",
                path.split("/").filter(Boolean).pop() || "训练项目",
              );
              if (!name) return;
              const p = await api("/api/projects", {
                name,
                remote_path: path,
              });
              setProjects(items(await api("/api/projects")));
              setProject(p.id);
              setBrowse(false);
            })
          }
          close={() => setBrowse(false)}
        />
      )}
    </>
  );
}
