import { useEffect, useMemo, useState } from "react";
import { api, type Run } from "../../app/api";
import { ExperimentChart, palette, type Series } from "../analysis/ExperimentChart";
import { formatExperimentLog } from "./logs";
import { remainingLabel } from "./eta";
import { runTimeline, durationLabel, learnedTaskCurves, taskLabel } from "./runTimeline";

const live = (s: string) => ["running","starting","stopping","external_running"].includes(s);
type Detail = { log: string; partial?: boolean; tailPartial?: boolean; result?: Record<string, any>; learning?: Record<string, any>; tail: Record<string, any>[]; warning?: string };
const empty: Detail = {log:"", tail:[]};

function useDetail(run: Run | undefined, retry: number, machine?: string) {
  const [snapshot,setSnapshot] = useState<{id:string; data:Detail}>();
  const id = run?.id, status = run?.status;
  useEffect(() => {
    if (!id || !status || status === "queued") return;
    const controller = new AbortController();
    const options = {background:true,signal:controller.signal,...(machine !== undefined ? {machine} : {})};
    let timer: ReturnType<typeof setTimeout>, data:Detail=empty;
    const publish = () => { if (!controller.signal.aborted) setSnapshot({id,data}); };
    const load = async () => {
      const errors: string[] = [];
      try {
        const log = await api('/api/runs/'+id+'/log?tail=true&limit=262144',undefined,undefined,options);
        data={...data,log: typeof log==='string' ? log : log.text ?? log.content ?? '', partial:log.offset>0};
        publish();
      } catch(e) { errors.push('日志读取失败：'+(e as Error).message); }
      if (controller.signal.aborted) return;
      try {
        const response=await api('/api/runs/'+id+'/results',undefined,undefined,options);
        const files=response.files ?? {};
        const result=files['results.json'], metrics=files['metrics.jsonl'];
        for (const f of [result,metrics]) if(f?.status==='error') errors.push(f.error || '记录读取失败');
        data={...data,learning:response.learning,tailPartial:metrics?.truncated,tail:Array.isArray(metrics?.data) ? metrics.data : data.tail,
          result:status==='completed' && result?.status==='ok' ? result.data : undefined};
      } catch(e) { errors.push('指标读取失败：'+(e as Error).message); }
      data={...data,warning:errors.join('；')};publish();
      if (!controller.signal.aborted && live(status)) timer=setTimeout(load,15000);
    };
    void load();
    return () => { controller.abort();clearTimeout(timer); };
  },[id,status,retry,machine]);
  return id && snapshot?.id===id ? snapshot.data : empty;
}

export function RunDetailTimeline({run,runs,position,logSteps,machine}:{run:Run; runs:Run[];position:number;logSteps?:number;machine?:string}){
  const [retry,setRetry]=useState(0);
  const [view,setView]=useState("auto");
  const [task,setTask]=useState("");
  const [strict,setStrict]=useState(false);
  const [average,setAverage]=useState(false);
  const [comparison,setComparison]=useState("");
  const [raw,setRaw]=useState(false);
  const detail=useDetail(run,retry,machine);
  const timeline=useMemo(()=>runTimeline(detail.log,detail.tail,detail.result,detail.learning),[detail]);
  const training=run.parameters?.training;
  const choices=useMemo(()=>!training ? [] : runs.filter(r=>{
    const p=r.parameters?.training;
    return r.id!==run.id && r.status==='completed' && p && ['seed','base_dir','model','order','epochs','source_limit','target_limit','accumulation','method','ca_branch','ca_position'].every(k=>p[k]===training[k]);
  }),[runs,training,run.id]);
  const compareRun=choices.find(r=>r.id===comparison);
  const comparisonDetail=useDetail(compareRun,retry,machine);
  const other=useMemo(()=>runTimeline(comparisonDetail.log,comparisonDetail.tail,comparisonDetail.result),[comparisonDetail]);
  const modes=[
    {id:'learned',name:'学完后的任务曲线',points:timeline.order.length && (timeline.scores.length || timeline.accuracies.length)},
    {id:'ppl',name:'验证 PPL',points:timeline.ppl.points.length},
    {id:'loss',name:'正式训练 loss',points:timeline.loss.points.length},
    {id:'scores',name:'逐任务回测',points:timeline.scores.length},
    {id:'calibration',name:'学习率校准',points:timeline.calibration.length},
  ].filter(m=>m.points>0);
  const mode=modes.some(m=>m.id===view) ? view : modes[0]?.id;
  const learned=mode==='learned';
  const scored=learned || mode==='scores';
  const comparable=timeline.order.length>0 && JSON.stringify(timeline.order)===JSON.stringify(other.order);
  const learnedSeries = (t: typeof timeline) => learnedTaskCurves(t.order, strict ? t.accuracies : t.scores, average)
    .filter(s=>average||!task||s.id===task);
  let series:Series[]=mode==='ppl' ? [timeline.ppl] : mode==='loss' ? [timeline.loss] : mode==='calibration' ? timeline.calibration :
    learned ? learnedSeries(timeline) : timeline.scores.filter(s=>!task||s.id===task);
  if(scored && comparable && compareRun){
    const reference = learned ? learnedSeries(other) : other.scores.filter(s=>!task||s.id===task);
    series=series.map(s=>({...s,name:s.name+' · 当前'})).concat(reference.map(s=>({...s,id:'reference/'+s.id,name:s.name+' · 对照'})));
  }
  const scoreAxis = strict ? (average ? 'Avg accuracy' : 'Accuracy') : (average ? '平均任务主指标' : '任务主指标');
  const appearance = learned ? Object.fromEntries(series.map(s=>[s.id,{color:s.id.startsWith('reference/') ? palette[1] : palette[0]}])) : undefined;
  const started=run.attempt_started_at;
  const elapsed=live(run.status) && typeof started==='number' && started>0 ? (Date.now()/1000-started) : timeline.elapsed;
  if(run.status==='queued') return <p>等待分配 GPU{position>0 ? ' · 队列第 '+position+' 位' : ''}</p>;
  return <>
    <div className="row">
      {elapsed!==undefined && elapsed>=0 && <span>{live(run.status) && started ? '本次运行已用' : detail.result ? '总耗时' : '最近记录耗时'} {durationLabel(elapsed)}</span>}
      {live(run.status) && <span title={run.progress_timing?.stage ? '按最近最多三个完整训练与回测阶段估算。当前阶段超过中位耗时时，参考其中最长的一次。' : undefined}>剩余 {remainingLabel(run)}</span>}
      {timeline.lastStage!==undefined && <span>最近回测阶段 {timeline.lastStage}</span>}
      <button className="subtle" onClick={()=>setRetry(x=>x+1)}>刷新详情</button>
    </div>
    {detail.warning && <p className="warning">{detail.warning}</p>}
    {!!modes.length && <>
      <div className="row">
        <label>当前实验曲线 <select value={mode} onChange={e=>setView(e.target.value)}>{modes.map(m=><option key={m.id} value={m.id}>{m.name}</option>)}</select></label>
        {learned && <><label>评分口径 <select value={strict?'accuracy':'primary'} onChange={e=>{setStrict(e.target.value==='accuracy');setTask('');}}>
          <option value="primary">任务主指标</option><option value="accuracy">严格 Accuracy / Exact Match</option></select></label>
          <label>纵轴 <select value={average?'avg':'task'} onChange={e=>setAverage(e.target.value==='avg')}>
            <option value="task">{strict?'Accuracy':'逐任务得分'}（%）</option><option value="avg">{strict?'Avg accuracy':'已学任务平均分'}（%）</option></select></label></>}
        {scored && <>{(!learned || !average) && <label>回测任务 <select value={task} onChange={e=>setTask(e.target.value)}><option value="">全部任务</option>{(learned ? timeline.order : timeline.scores.map(s=>s.id)).map(id=><option key={id} value={id}>{taskLabel(id)}</option>)}</select></label>}
          {!!choices.length && timeline.order.length>0 && <label>配对实验 <select value={comparison} onChange={e=>setComparison(e.target.value)}><option value="">只看当前实验</option>{choices.map(r=><option key={r.id} value={r.id}>{r.display_name}</option>)}</select></label>}</>}
      </div>
      {scored && compareRun && other.order.length>0 && !comparable && <p className="warning">两组任务清单或顺序不同，无法配对。</p>}
      {scored && comparisonDetail.warning && <p className="warning">{comparisonDetail.warning}</p>}
      {learned && <small>{average?'每阶段等权平均全部已学任务，缺一项则留空。':'每条线从学完该任务开始。'}
        {strict?' 使用记录的准确率或整条答案完全匹配率，缺测留空。':' 各任务沿用实验原始主指标。'}</small>}
      {learned && !series.length && <p className="muted">此口径尚无可绘制的学后测点。</p>}
      {series.length>0 && <ExperimentChart series={series} appearance={appearance} settings={{metric:mode!,title:modes.find(m=>m.id===mode)!.name,
        xAxis:learned?'task':scored?'stage':mode==='ppl'?'tokens':'step',xLabel:learned?'本阶段学完的任务':scored?'已完成的任务数':mode==='ppl'?'训练 tokens（B）':'优化步',
        ...(learned ? {taskLabels:timeline.order.map(taskLabel),yMin:0,yMax:100} : {}),
        yLabel:learned?scoreAxis+'（%）':scored?'主评分（%）':mode==='ppl'?'PPL':'loss',xScale:'linear',yScale:mode==='ppl'?'logarithmic':'linear',width:1000,height:520,pixelRatio:1.5}}/>}
      {scored && <small>每个点对应一次实际回测。{[...timeline.stageSteps.entries()].sort(([a],[b])=>a-b).map(([s,n])=>'阶段 '+s+' = step '+n).join('，')}</small>}
      {!scored && (detail.partial || (!detail.log && detail.tailPartial)) && <small>已读取日志尾部，曲线只显示可取得的训练记录。</small>}
    </>}
    {!modes.length && detail!==empty && !detail.warning && <p className="muted">尚无可绘制的训练或评测记录。</p>}
    <details open><summary>实时日志</summary>
      <label className="check"><input type="checkbox" checked={raw} onChange={e=>setRaw(e.target.checked)}/>原始日志</label>
      <pre className="log">{(raw ? detail.log : formatExperimentLog(detail.log, run.progress_timing?.target_tokens,logSteps)) || (detail.warning?'尚无可显示的日志':'等待日志…')}</pre>
    </details>
  </>;
}
