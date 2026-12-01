import { describe, expect, it } from 'vitest';
import { fieldChoices } from './values';
import type { Field } from '../../app/api';

const field = { key:'function', kind:'string', default:'simple', has_default:true, choices:['simple','complex'],
  choices_when:{field:'position',cases:{inner:['simple']},allow_on_resume:true} } as Field;
describe('conditional choices for historical strict resume', () => {
  it('limits new inner configurations and keeps outer choices', () => {
    expect(fieldChoices(field,{position:'inner'})).toEqual(['simple']);
    expect(fieldChoices(field,{position:'outer'})).toEqual(['simple','complex']);
  });
  it('preserves old choices only when the rule explicitly permits resume', () => {
    expect(fieldChoices(field,{position:'inner'},true)).toEqual(['simple','complex']);
    const strict = {...field,choices_when:{...field.choices_when!,allow_on_resume:false}};
    expect(fieldChoices(strict,{position:'inner'},true)).toEqual(['simple']);
  });
});
