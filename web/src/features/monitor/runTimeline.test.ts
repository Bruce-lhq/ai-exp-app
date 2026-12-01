import { describe, expect, it } from 'vitest';
import { runTimeline, learnedTaskCurves } from './runTimeline';

describe('continual-learning telemetry', () => {
  it('separates reset calibration steps, deduplicates echoed rows and keeps only observed evaluations', () => {
    const rows = [{phase:'calibration',step:1,train_loss:3},{calibration_lr:.0001},
      {phase:'calibration',step:1,train_loss:2},{calibration_lr:.001},
      {phase:'stage-1',step:1,train_loss:1.4},{stage:1,'test/a/primary':.41},
      {stage:1,step:48,elapsed_s:42}];
    const r=runTimeline(rows.map(x=>JSON.stringify(x)).join('\n'),rows,{order:['a','b'],steps:750,elapsed_s:2469.56,
      matrix:{1:{a:{primary:.41}},2:{a:{primary:.30},b:{primary:0}}}});
    expect(r.loss.points).toEqual([{x:1,y:1.4}]);
    expect(r.calibration.map(s=>s.name)).toEqual(['校准 lr=0.0001','校准 lr=0.001']);
    expect(r.scores.map(s=>s.points)).toEqual([[{x:1,y:41},{x:2,y:30}],[{x:2,y:0}]]);
    expect(r.stageSteps.get(1)).toBe(48);expect(r.elapsed).toBe(2469.56);
  });
  it('accepts live TRACE stage zero and ignores absent scores', () => {
    const r=runTimeline('loading…', [{stage:0,'eval/NumGLUE/primary':0},{stage:1,'eval/other/primary':null}]);
    expect(r.scores).toHaveLength(1);expect(r.scores[0].points).toEqual([{x:0,y:0}]);
    expect(r.loss.points).toHaveLength(0);
  });
  it('starts at acquisition in recorded order, even when the base and future tasks were scored', () => {
    const order=['d','c','b','a'];
    const matrix=Object.fromEntries([0,1,2,3,4].map(i=>[i,Object.fromEntries(['a','b','c','d'].map((id,j)=>[id,{primary:j/4,exact_match:0}]))]));
    const t=runTimeline('',[],undefined,{order,matrix});
    const curves=learnedTaskCurves(t.order,t.scores,false);
    expect(curves.map(s=>s.id)).toEqual(order);
    expect(curves.map(s=>s.points.map(p=>p.x))).toEqual([[1,2,3,4],[2,3,4],[3,4],[4]]);
    expect(learnedTaskCurves(order,t.scores,true)[0].points.map(p=>p.y)).toEqual([75,62.5,50,37.5]);
    expect(learnedTaskCurves(order,t.accuracies,true)[0].points.map(p=>p.y)).toEqual([0,0,0,0]);
  });
  it('retains only complete macro averages, including sparse long-sequence results', () => {
    const order=['a','b','c'];
    const t=runTimeline('',[],{order,eval:{1:{a:{correct:2,n:2}},2:{b:{correct:4,n:10}},3:{a:{correct:0,n:2},b:{correct:4,n:10},c:{correct:8,n:10}}}});
    expect(learnedTaskCurves(order,t.accuracies,true)[0].points).toEqual([{x:1,y:100},{x:3,y:40}]);
    expect(learnedTaskCurves(order,t.scores,false)[0].points.map(p=>p.x)).toEqual([1,3]);
    const mixed=runTimeline('',[],{order:['a','b'],matrix:{1:{a:{primary:.6,accuracy:.6}},2:{a:{primary:.7,accuracy:.7},b:{primary:.4,rouge_l:.4}}}});
    expect(learnedTaskCurves(mixed.order,mixed.accuracies,true)[0].points).toEqual([{x:1,y:60}]);
    expect(learnedTaskCurves(mixed.order,mixed.scores,true)[0].points[1].y).toBeCloseTo(55);
  });
});
