import { describe, expect, it } from "vitest";
import type { Field } from "../../app/api";
import { formatParameterCount, parameterCount, previewEvaluator, previewTraining, type ParameterPreview } from "./preview";

const fields: Field[] = [
  { key: "channels", kind: "integer", has_default: true, default: 0 },
  { key: "layers", kind: "integer", has_default: true, default: 2 },
  { key: "width", kind: "integer", has_default: true, default: 0 },
  { key: "shared", kind: "string", has_default: true, default: true },
];
const preview: ParameterPreview = {
  version: 1, automatic: {
    channels: { sentinel: 0, value: 512 },
    width: { sentinel: 0, value: ["*", 4, ["param", "channels"]] },
  },
  variables: { per_layer: ["*", ["param", "channels"], ["layer", "width"]] },
  parameter_count: ["sum_layers", ["param", "layers"], ["var", "per_layer"]],
};

describe("local declarative parameter preview", () => {
  it("inherits schema defaults, resolves automatic widths and preserves manual overrides", () => {
    expect(parameterCount(preview, fields, {})).toBe(2 * 512 * 2048);
    expect(parameterCount(preview, fields, { channels: 256 })).toBe(2 * 256 * 1024);
    expect(parameterCount(preview, fields, { channels: 256, width: 768 })).toBe(2 * 256 * 768);
    expect(previewEvaluator(preview, fields, {}).parameter("width")).toBe(2048);
    expect(previewTraining(preview, fields, { channels: 0, width: 0 })).toMatchObject({ channels: 512, width: 2048 });
  });
  it("resolves per-layer sentinels and rejects wrong-length lists", () => {
    expect(parameterCount(preview, fields, { width: [0, 1024] })).toBe(512 * (2048 + 1024));
    expect(parameterCount(preview, fields, { width: [1024] })).toBeNull();
    expect(parameterCount(preview, fields, { width: [1024, null] })).toBeNull();
    expect(parameterCount({ ...preview, parameter_count: ["sum_layers", 2, ["layer", "legacy_width", 3]] }, fields, {})).toBe(6);
  });
  it("scales token schedules locally from null and zero markers without overwriting saved intent", () => {
    const budgetFields: Field[] = [
      { key: "max_tokens", kind: "integer", has_default: true, default: 1e10 },
      { key: "warmup_tokens", kind: "integer", nullable: true, has_default: true, default: null },
      ...["eval_every_tokens", "save_every_tokens", "log_every_tokens", "lr_decay_tokens", "ca_lambda_decay_tokens"]
        .map(key => ({ key, kind: "integer", has_default: true, default: 0 } as Field)),
    ];
    const budgetPreview: ParameterPreview = { version: 1, parameter_count: 10, automatic: {
      warmup_tokens: { sentinel: null, value: ["floor", ["*", 0.01, ["param", "max_tokens"]]] },
      eval_every_tokens: { sentinel: 0, value: ["floor", ["*", 0.005, ["param", "max_tokens"]]] },
      save_every_tokens: { sentinel: 0, value: ["floor", ["*", 0.005, ["param", "max_tokens"]]] },
      log_every_tokens: { sentinel: 0, value: ["floor", ["*", 0.001, ["param", "max_tokens"]]] },
      lr_decay_tokens: { sentinel: 0, value: ["param", "max_tokens"] },
      ca_lambda_decay_tokens: { sentinel: 0, value: ["param", "max_tokens"] },
    } };
    const saved = { max_tokens: 1e10, warmup_tokens: null, eval_every_tokens: 0,
      save_every_tokens: 0, log_every_tokens: 0, lr_decay_tokens: 0, ca_lambda_decay_tokens: 0 };
    expect(previewTraining(budgetPreview, budgetFields, saved)).toMatchObject({ warmup_tokens: 1e8, eval_every_tokens: 5e7 });
    const smaller = { ...JSON.parse(JSON.stringify(saved)), max_tokens: 1e9 };
    expect(previewTraining(budgetPreview, budgetFields, smaller)).toEqual({ max_tokens: 1e9, warmup_tokens: 1e7,
      eval_every_tokens: 5e6, save_every_tokens: 5e6, log_every_tokens: 1e6, lr_decay_tokens: 1e9, ca_lambda_decay_tokens: 1e9 });
    expect(previewTraining(budgetPreview, budgetFields, { ...smaller, warmup_tokens: 2e7, eval_every_tokens: 1234 }))
      .toMatchObject({ warmup_tokens: 2e7, eval_every_tokens: 1234 });
    expect(saved.warmup_tokens).toBeNull();
    expect(saved.eval_every_tokens).toBe(0);
    expect(previewEvaluator(budgetPreview, budgetFields, { ...smaller, warmup_tokens: 0 }).parameter("warmup_tokens")).toBe(0);
  });
  it("never reuses a count for invalid input, unknown projects, nonintegral or nonfinite results", () => {
    expect(parameterCount(preview, fields, {}, true)).toBeNull();
    expect(parameterCount(undefined, fields, {})).toBeNull();
    for (const expression of [null, -1, 1.5, ["/", 1, 0], ["sqrt", -1], ["param", "missing"], ["eval", "alert(1)"]] as const) {
      expect(parameterCount({ ...preview, parameter_count: expression as any }, fields, {})).toBeNull();
    }
  });
  it("bounds loops and detects cycles without executing strings", () => {
    expect(parameterCount({ ...preview, parameter_count: ["sum_layers", 1000000, 1] }, fields, {})).toBeNull();
    expect(parameterCount({ ...preview, variables: { loop: ["var", "loop"] }, parameter_count: ["var", "loop"] }, fields, {})).toBeNull();
    expect(parameterCount({ ...preview, automatic: { channels: { sentinel: 0, value: ["param", "channels"] } } }, fields, {})).toBeNull();
  });
  it("supports conditional sharing including legacy booleans and named masks", () => {
    const formula: ParameterPreview = { version: 1, parameter_count: ["if", ["selected", ["param", "shared"], "W1"], 10, 80] };
    for (const shared of [true, "all", "W1,W3", ["W1", "W3"], " w1,w3 "]) expect(parameterCount(formula, fields, { shared })).toBe(10);
    for (const shared of [false, "none", "W2"]) expect(parameterCount(formula, fields, { shared })).toBe(80);
    expect(parameterCount({ ...formula, parameter_count: ["sum_layers", 2, formula.parameter_count] }, fields, { shared: ["W1", "W3"] })).toBe(20);
    expect(parameterCount({ version: 1, parameter_count: ["if", ["param", "shared"], 10, 80] }, fields, { shared: null })).toBe(80);
  });
  it("matches Python round ties to even and formats compact units", () => {
    expect(parameterCount({ version: 1, parameter_count: ["+", ["round", 2.5], ["round", 3.5]] }, [], {})).toBe(6);
    expect(formatParameterCount(99110000)).toBe("99.11M");
    expect(formatParameterCount(1024)).toBe("1.02K");
    expect(formatParameterCount(1230000000)).toBe("1.23B");
  });
});

it("shows resolved per-layer geometry without overwriting stored parameters", async () => {
  const { derivedParameters } = await import("./preview");
  const value: ParameterPreview = { ...preview, derived: { width: {
    when: ["param", "shared"], layers: ["param", "layers"], value: ["layer", "width"],
  } } };
  const training = { width: [0, 1024], shared: true };
  expect(derivedParameters(value, fields, training)).toEqual({ width: [2048, 1024] });
  expect(derivedParameters(value, fields, { width: 0, shared: true })).toEqual({ width: 2048 });
  expect(derivedParameters(value, fields, { width: [1024], shared: true })).toEqual({});
  expect(derivedParameters(value, fields, { width: 0, shared: false })).toEqual({});
  expect(training.width).toEqual([0, 1024]);
});

const mixedFields: Field[] = [
  {key:'layers',kind:'integer',has_default:true,default:2},
  {key:'count',kind:'integer',has_default:true,default:4,layerwise:{length_field:'layers',element_type:'integer'}},
  {key:'dimension',kind:'integer',has_default:true,default:8,layerwise:{length_field:'layers',element_type:'integer',attractor_count_field:'count'}},
];
const mixed: ParameterPreview = {
  version:1,automatic:{dimension:{sentinel:-1,value:8}},
  variables:{d:['attractor','dimension']},
  parameter_count:['sum_layers',['param','layers'],['sum_groups',['layer','count'],['var','d'],['*',['var','d'],['group_size']]]],
  derived:{dimension:{when:true,layers:['param','layers'],value:['attractor_values',['layer','count'],['var','d']]}},
};
it('sums stable dimension groups, resolves each automatic cell and counts every attractor',async()=>{
  const {derivedParameters}=await import('./preview');
  const saved={dimension:[[-1,16,-1,16]]};
  expect(parameterCount(mixed,mixedFields,saved)).toBe(96);
  expect(derivedParameters(mixed,mixedFields,saved)).toEqual({dimension:[8,16,8,16]});
  expect(saved.dimension).toEqual([[-1,16,-1,16]]);
  const shared={...mixed,parameter_count:['sum_layers',['param','layers'],['sum_groups',['layer','count'],['var','d'],['var','d']]] as any};
  expect(parameterCount(shared,mixedFields,saved)).toBe(48);
  expect(parameterCount(shared,mixedFields,{dimension:[[8,16],[16,32,16]],count:[2,3]})).toBe(72);
  expect(derivedParameters(mixed,mixedFields,{dimension:[[8,8],[16,16,16]],count:[2,3]})).toEqual({dimension:[8,16]});
  expect(derivedParameters(mixed,mixedFields,{dimension:8})).toEqual({dimension:8});
});
it('K-first parsing and explicit L rows produce different counts when L equals K',()=>{
  const square={...mixed,variables:{d:['*',['attractor','dimension'],['layer','width']] as any}};
  const schema=[...mixedFields,{key:'width',kind:'integer'} as Field];
  expect(parameterCount(square,schema,{count:2,dimension:[8,16],width:[1,2]})).toBe(72);
  expect(parameterCount(square,schema,{count:2,dimension:[[8],[16]],width:[1,2]})).toBe(80);
});
it('bounds attractor loops and requires valid context and declared axes',()=>{
  for(const expression of [['group_size'],['attractor','dimension'],['sum_groups',4,1,1],['attractor_values',4,1]] as any[])
    expect(parameterCount({...mixed,parameter_count:expression},mixedFields,{})).toBeNull();
  for(const training of [{count:1000000},{count:4,dimension:[1,2,3]},{count:4,dimension:[[[2]]]},{count:4,dimension:[[null]]}])
    expect(parameterCount(mixed,mixedFields,training)).toBeNull();
  expect(parameterCount({...mixed,automatic:{dimension:{sentinel:-1,value:['attractor','dimension']}}},mixedFields,{dimension:-1})).toBeNull();
});

it("reuses derived variables within each layer/member/group context under the preview budget", () => {
  const nestedFields: Field[] = [
    { key: "layers", kind: "integer", has_default: true, default: 16 },
    { key: "count", kind: "integer", has_default: true, default: 8 },
    { key: "dimension", kind: "integer", has_default: true, default: [16,32,16,32,16,32,16,32],
      layerwise: { length_field: "layers", element_type: "integer", attractor_count_field: "count" } },
  ];
  const variables: Record<string, any> = { v0: ["attractor", "dimension"] };
  for (let depth = 1; depth <= 5; depth++) variables[`v${depth}`] = ["+", ...Array.from({length: 6}, () => ["var", `v${depth - 1}`])];
  const repeated: ParameterPreview = {version: 1, variables, parameter_count:
    ["sum_layers", 16, ["sum_groups", 8, ["attractor", "dimension"], ["var", "v5"]]]};
  expect(parameterCount(repeated, nestedFields, {})).toBe(16 * (16 + 32) * 6 ** 5);
});


import { trainableParameterCount } from './preview';
it('previews optional trainable parameters and leaves existing projects unchanged', () => {
  expect(trainableParameterCount({version:1,parameter_count:100,trainable_parameter_count:['if',['param','enabled'],8,0]}, [], {enabled:true})).toBe(8);
  expect(trainableParameterCount({version:1,parameter_count:100,trainable_parameter_count:['if',['param','enabled'],8,0]}, [], {enabled:false})).toBe(0);
  expect(trainableParameterCount({version:1,parameter_count:100}, [], {})).toBeNull();
});

it('cuts only trailing layers while keeping full-length per-layer arrays valid',()=>{
 const p:ParameterPreview={version:1,parameter_count:['sum_layers',4,
  ['if',['<=',['layer_index'],['-',4,['param','cutoff']]],['layer','lambda'],0]]};
 const f:Field[]=[{key:'cutoff',kind:'integer',has_default:true,default:0},{key:'lambda',kind:'number',has_default:true,default:0}];
 expect(parameterCount(p,f,{lambda:[1,2,3,4],cutoff:0})).toBe(10);
 expect(parameterCount(p,f,{lambda:[1,2,3,4],cutoff:1})).toBe(6);
 expect(parameterCount(p,f,{lambda:[1,2,3,4],cutoff:4})).toBe(0);
 expect(parameterCount(p,f,{lambda:[1,2],cutoff:1})).toBeNull();
 expect(parameterCount({version:1,parameter_count:['layer_index']},f,{})).toBeNull();
});
