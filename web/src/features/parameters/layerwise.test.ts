import { expect, test } from 'vitest';
import { displayNumber, parseValue } from './values';
import type { Field } from '../../app/api';
const field: Field = {key:'width',kind:'integer',default:0,has_default:true,
  layerwise:{length_field:'num_layers',element_type:'integer',discriminator:'backbone',length_defaults:{example_model:2}}};
test('lists parse units, remain lists, display valid JSON and accept scalar', () => {
  const config={num_layers:2,backbone:'example_model'};
  expect(parseValue('["2K",4096]',field,config)).toEqual([2000,4096]);
  expect(parseValue('2K',field,config)).toBe(2000);
  expect(parseValue(displayNumber([2000,4096]),field,config)).toEqual([2000,4096]);
  expect(parseValue('[1,2]',field,{...config,num_layers:0})).toEqual([1,2]);
});
test('bad lengths, bools, null, nested and fractional integer items fail', () => {
  for(const value of ['[]','[1]','[1,2,3]','[true,2]','[null,2]','[[1],2]','[1.5,2]'])
    expect(()=>parseValue(value,field,{num_layers:2})).toThrow();
});
test('infinity is an explicit string only for declared fields',()=>{
  const tau={...field,layerwise:{...field.layerwise!,element_type:'number',allow_inf:true}};
  expect(parseValue('["inf",0.5]',tau,{num_layers:2})).toEqual(['inf',0.5]);
  expect(()=>parseValue('["inf",2]',field,{num_layers:2})).toThrow('第 1 层');
});

test('element constraints apply to every layer and scalar',()=>{
  const bounded={...field,constraints:{min:0,max:1},layerwise:{...field.layerwise!,element_type:'number'}};
  for(const text of ['[-1,0.5]','[0.5,2]','-1','2'])expect(()=>parseValue(text,bounded,{num_layers:2})).toThrow();
  expect(parseValue('[0,1]',bounded,{num_layers:2})).toEqual([0,1]);
});

test('strict positive bound rejects zero scalar and any zero element',()=>{
  const positive={...field,constraints:{exclusive_min:0}};
  for(const text of ['0','[0,1]','[1,0]'])expect(()=>parseValue(text,positive,{num_layers:2})).toThrow('必须大于 0');
  expect(parseValue('[1,2]',positive,{num_layers:2})).toEqual([1,2]);
});

const dimensions: Field = {...field, key:'dimension', layerwise:{...field.layerwise!,attractor_count_field:'count'}};
test('attractor dimensions preserve scalar, K-first and explicit nested input with units',()=>{
  const config={num_layers:2,count:2};
  expect(parseValue('[64,128]',dimensions,config)).toEqual([64,128]);
  expect(parseValue('[[64],[128]]',dimensions,config)).toEqual([[64],[128]]);
  expect(parseValue('[["2K",128]]',dimensions,config)).toEqual([[2000,128]]);
  expect(parseValue(displayNumber([[2000,128],[64]]),dimensions,config)).toEqual([[2000,128],[64]]);
  expect(parseValue('[64,128]',dimensions,{num_layers:3,count:2})).toEqual([64,128]);
  expect(parseValue('[64,128]',dimensions,{num_layers:2,count:3})).toEqual([64,128]);
  expect(parseValue('[[64,128],[32]]',dimensions,{num_layers:2,count:[2,3]})).toEqual([[64,128],[32]]);
});
test('invalid mixed axes, rows, elements, layer and attractor counts fail',()=>{
  for(const value of ['[]','[64,128,256]','[[64],128]','[[64,128,256]]','[[64],[128],[256]]','[[[64]]]','[[true]]','[[1.5]]','[[null]]'])
    expect(()=>parseValue(value,dimensions,{num_layers:2,count:2})).toThrow();
  expect(()=>parseValue('[64,128,256]',dimensions,{num_layers:2,count:[2,3]})).toThrow('K');
  expect(()=>parseValue('[[64]]',dimensions,{num_layers:2,count:[2]})).toThrow('attractor');
});
