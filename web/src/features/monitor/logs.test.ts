import {expect,it} from 'vitest';
import {formatExperimentLog} from './logs';
it('renders old JSON validation and train lines with the last validation PPL',()=>{
 const rows=[{event:'validation',elapsed_s:12,tokens_seen:0,val_ppl:12.16248},
 {event:'train',elapsed_s:70,tokens_seen:21541,perplexity:999,tokens_per_second:125.1},
 {event:'completed',elapsed_s:80,tokens_seen:116830}];
 const value=formatExperimentLog(rows.map(r=>JSON.stringify(r)).join('\n'),116830);
 expect(value).toContain('21.54K/116.83K val_ppl=12.162 (125 tok/s, 1m)');
 expect(value).not.toContain('999');expect(value).toContain('done: 116.83K');
});
it('preserves warnings, partial JSON, native human log messages and unrelated JSON',()=>{
 const original='warning\n  1B/2B val_ppl=30.000\n{"incomplete":\n{"a":1}';
 expect(formatExperimentLog(original)).toBe(original);
 expect(formatExperimentLog(JSON.stringify({event:'train',elapsed_s:2,message:'human line'}))).toBe('human line');
});
it('aggregates about 10k target tokens by steps, using total tokens over training time',()=>{
 const rows:any[]=[{event:'validation',elapsed_s:100,tokens_seen:0,val_ppl:12}];
 for(let step=1;step<=54;step++)rows.push({event:'train',elapsed_s:100+step*10,tokens_seen:step*400,optimizer_step:step,tokens_per_second:step%2?100:400});
 const text=formatExperimentLog(rows.map(r=>JSON.stringify(r)).join('\n'),116830,312);
 const lines=text.split('\n');expect(lines).toHaveLength(3);
 expect(lines[1]).toContain('10.80K/116.83K');expect(lines[2]).toContain('21.60K/116.83K');
 // 14 slow plus 13 fast steps: weighted throughput 10800/(14*4+13*1).
 expect(lines[1]).toContain('157 tok/s');
});
it('flushes short validation windows and honors console=false from new metrics',()=>{
 const rows=[{event:'validation',elapsed_s:0,tokens_seen:0,val_ppl:12},
 {event:'train',elapsed_s:4,tokens_seen:400,train_seconds:4,tokens_per_second:100},
 {event:'validation',elapsed_s:100,tokens_seen:400,val_ppl:10},
 {event:'train',elapsed_s:101,tokens_seen:800,console:false,message:'hidden'},
 {event:'validation',elapsed_s:120,tokens_seen:800,console:true,message:'new averaged validation'}];
 const text=formatExperimentLog(rows.map(r=>JSON.stringify(r)).join('\n'),116830,312);
 expect(text).toContain('val_ppl=10.000 (100 tok/s, 1m)');expect(text).not.toContain('hidden');
 expect(text).toContain('new averaged validation');
});
it('keeps legacy tail windows anchored to validation instead of moving on every poll',()=>{
 const rows:any[]=[];
 for(let step=63;step<=150;step++){
  rows.push({event:'train',elapsed_s:step*4,tokens_seen:step*400,optimizer_step:step,tokens_per_second:100});
  if(step===100||step===150)rows.push({event:'validation',elapsed_s:step*4+100,tokens_seen:step*400,val_ppl:10});
 }
 const full=formatExperimentLog(rows.map(r=>JSON.stringify(r)).join('\n'),116830,312);
 const shifted=formatExperimentLog(rows.slice(5).map(r=>JSON.stringify(r)).join('\n'),116830,312);
 expect(full).toBe(shifted);expect(full.split('\n')).toHaveLength(3);
 expect(full).toContain('50.80K/116.83K');
});
