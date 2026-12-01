import {expect, test} from 'vitest';
import {formatStorage} from './StorageSummary';

test('storage sizes select units automatically and preserve unavailable values', () => {
  expect(formatStorage(undefined)).toBe('—');
  expect(formatStorage(0)).toBe('0 B');
  expect(formatStorage(2500000)).toBe('2.5 MB');
  expect(formatStorage(2500000000)).toBe('2.5 GB');
  expect(formatStorage(2500000000000)).toBe('2.5 TB');
});
