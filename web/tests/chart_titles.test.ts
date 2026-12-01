import { describe, expect, it } from 'vitest';
import { normalizeChartTitle } from '../src/features/analysis/ChartTitleInputs';
import { chartConfiguration } from '../src/features/analysis/ExperimentChart';
describe('split chart titles', () => {
  it('preserves a legacy title whole and migrates only once', () => {
    const migrated=normalizeChartTitle({metric:'val_ppl',title:'llt5B val_ppl 图'});
    expect(migrated.titlePrefix).toBe('llt5B val_ppl 图');
    expect(normalizeChartTitle(migrated)).toEqual(migrated);
    expect(normalizeChartTitle({...migrated,metric:'R_mean'}).title).toBe('llt5B val_ppl 图 R_mean 图');
  });
  it('remembers overrides per metric, including blank suffix, and joins trimmed parts', () => {
    const settings={metric:'val_ppl',titlePrefix:' llt5B ',titleOverrides:{val_ppl:' 验证集困惑度 ',R_min:''}};
    expect(normalizeChartTitle(settings).title).toBe('llt5B 验证集困惑度');
    expect(normalizeChartTitle({...settings,metric:'R_mean'}).title).toBe('llt5B R_mean 图');
    expect(normalizeChartTitle({...settings,metric:'R_min'}).title).toBe('llt5B');
    expect(normalizeChartTitle({...settings,titlePrefix:''}).title).toBe('验证集困惑度');
  });
  it('uses the same derived title for canvas and PNG chart configuration', () => {
    const settings=normalizeChartTitle({metric:'R_mean',titlePrefix:'llt5B',xAxis:'tokens',xLabel:'tokens',yLabel:'R_mean',xScale:'linear' as const,yScale:'linear' as const,width:1536,height:1044,pixelRatio:1});
    expect(chartConfiguration([],settings).options.plugins.title.text).toBe('llt5B R_mean 图');
  });
});
