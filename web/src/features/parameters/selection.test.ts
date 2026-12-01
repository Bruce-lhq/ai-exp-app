import { expect, test } from 'vitest';
import { selectedOptions } from './values';
const options = ['W1','W2','W3'];
test('legacy bools and canonical masks select the same projections', () => {
  for (const value of [true, 'true', 'all']) expect(selectedOptions(value, options)).toEqual(options);
  for (const value of [false, 'false', 'none']) expect(selectedOptions(value, options)).toEqual([]);
  expect(selectedOptions('W3,W1', options)).toEqual(['W1','W3']);
});
