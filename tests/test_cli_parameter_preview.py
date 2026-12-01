import copy
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from ai_exp_app.parameters.preview import preview_parameters


FIELDS = [{'key': key, 'has_default': True, 'default': value} for key, value in
          [('channels', 0), ('layers', 2), ('width', 0), ('shared', True)]]
PREVIEW = {'version': 1, 'automatic': {
    'channels': {'sentinel': 0, 'value': 512},
    'width': {'sentinel': 0, 'value': ['*', 4, ['param', 'channels']]}},
    'variables': {'per_layer': ['*', ['param', 'channels'], ['layer', 'width']]},
    'parameter_count': ['sum_layers', ['param', 'layers'], ['var', 'per_layer']],
    'trainable_parameter_count': ['if', ['param', 'shared'], 8, 0],
    'derived': {'width': {'when': ['param', 'shared'], 'layers': ['param', 'layers'], 'value': ['layer', 'width']}}}
MIXED_FIELDS = [{'key': 'layers', 'has_default': True, 'default': 2},
                {'key': 'count', 'has_default': True, 'default': 4},
                {'key': 'dimension', 'has_default': True, 'default': 8,
                 'layerwise': {'attractor_count_field': 'count'}}]
MIXED = {'version': 1, 'automatic': {'dimension': {'sentinel': -1, 'value': 8}},
         'variables': {'d': ['attractor', 'dimension']},
         'parameter_count': ['sum_layers', ['param', 'layers'], ['sum_groups', ['layer', 'count'], ['var', 'd'], ['*', ['var', 'd'], ['group_size']]]],
         'derived': {'dimension': {'when': True, 'layers': ['param', 'layers'], 'value': ['attractor_values', ['layer', 'count'], ['var', 'd']]}}}


def test_defaults_layers_automatic_and_derived_do_not_mutate_input():
    training = {'width': [0, 1024]}
    original = copy.deepcopy(training)
    result = preview_parameters({'fields': FIELDS, 'preview': PREVIEW}, training)
    assert result['parameter_count'] == 512 * (2048 + 1024)
    assert result['trainable_parameter_count'] == 8
    assert result['derived'] == {'width': [2048, 1024]}
    assert result['resolved_training'] == {'channels': 512, 'width': [0, 1024]}
    assert training == original
    assert not result['warnings']


@pytest.mark.parametrize('preview', [None, [], {'version': True, 'parameter_count': 10}, {'version': 2}, {'version': 1, 'parameter_count': ['eval', 'not code']},
    {'version': 1, 'parameter_count': ['sum_layers', 1000000, 1]},
    {'version': 1, 'parameter_count': ['var', 'loop'], 'variables': {'loop': ['var', 'loop']}},
    {'version': 1, 'parameter_count': ['sum_layers', 4096, ['sum_layers', 4096, 1]]}])
def test_missing_invalid_cyclic_and_unbounded_previews_warn(preview):
    result = preview_parameters({'fields': [], 'preview': preview}, {})
    assert result['parameter_count'] is None
    assert result['warnings']


def test_null_and_zero_schedule_sentinels_and_manual_override():
    fields = [{'key': k, 'has_default': True, 'default': v} for k, v in
              [('max_tokens', 1000000000), ('warmup', None), ('every', 0)]]
    preview = {'version': 1, 'parameter_count': 10, 'automatic': {
        'warmup': {'sentinel': None, 'value': ['floor', ['*', .01, ['param', 'max_tokens']]]},
        'every': {'sentinel': 0, 'value': ['floor', ['*', .005, ['param', 'max_tokens']]]}}}
    result = preview_parameters({'fields': fields, 'preview': preview}, {'warmup': 0})
    assert result['resolved_training'] == {'warmup': 0, 'every': 5000000}
    assert result['trainable_parameter_count'] is None
    assert not result['warnings']


def test_automatic_cycles_leave_saved_intent_and_warn():
    preview = {'version': 1, 'automatic': {'width': {'sentinel': 0, 'value': ['param', 'width']}},
               'parameter_count': ['param', 'width']}
    result = preview_parameters({'fields': FIELDS, 'preview': preview}, {'width': 0})
    assert result['parameter_count'] is None
    assert result['resolved_training'] == {'width': 0}
    assert any('循环' in warning for warning in result['warnings'])


def test_nonfinite_automatic_result_is_not_emitted_as_json():
    preview = {'version': 1, 'parameter_count': ['param', 'width'], 'automatic': {
        'width': {'sentinel': 0, 'value': ['*', 1e200, 1e200]}}}
    result = preview_parameters({'fields': FIELDS, 'preview': preview}, {'width': 0})
    assert result['parameter_count'] is None
    assert result['resolved_training']['width'] == 0
    assert result['warnings']
    json.dumps(result, allow_nan=False)


def test_variables_are_memoized_per_layer_member_and_group():
    fields = [{'key': 'count', 'has_default': True, 'default': 8},
              {'key': 'dimension', 'has_default': True, 'default': [16, 32] * 4,
               'layerwise': {'attractor_count_field': 'count'}}]
    variables = {'v0': ['attractor', 'dimension']}
    for depth in range(1, 6):
        variables['v' + str(depth)] = ['+'] + [['var', 'v' + str(depth - 1)]] * 6
    preview = {'version': 1, 'variables': variables,
               'parameter_count': ['sum_layers', 16, ['sum_groups', 8, ['attractor', 'dimension'], ['var', 'v5']]]}
    result = preview_parameters({'fields': fields, 'preview': preview}, {})
    assert result['parameter_count'] == 16 * (16 + 32) * 6 ** 5
    assert not result['warnings']


def cases():
    result = [{'schema': {'fields': FIELDS, 'preview': PREVIEW}, 'training': training} for training in
              [{}, {'channels': 256}, {'width': [0, 1024]}, {'width': [1024]}, {'shared': False}]]
    result += [{'schema': {'fields': MIXED_FIELDS, 'preview': MIXED}, 'training': training} for training in
               [{}, {'dimension': [[-1, 16, -1, 16]]}, {'dimension': [[8, 8], [16, 16, 16]], 'count': [2, 3]},
                {'dimension': [8, 16], 'count': 2}, {'dimension': [[8], [16]], 'count': 2}, {'count': 1000000}]]
    expressions = [None, -1, 1.5, ['/', 1, 0], ['sqrt', -1], ['param', 'missing'], ['pow', 2, 1024],
                  ['+', ['round', 2.5], ['round', 3.5]], ['+', 5, ['%', -5, 2]],
                  ['-', 4, ['raw', 'channels']], ['param', 'missing', 7],
                  ['sum_layers', 2, ['layer', 'missing', 3]], ['sum_layers', 3, ['layer_index']],
                  ['+', ['min', 4, 5], ['max', 2, 6], ['floor', 2.9], ['ceil', 2.1], ['sqrt', 9]],
                  ['if', ['and', ['<', 1, 2], ['<=', 2, 2], ['>', 3, 2], ['>=', 3, 3], ['not', False]], 1, 0],
                  ['if', ['or', False, ['==', 1, 1.0]], 1, 0], ['if', ['!=', True, 1], 1, 0],
                  ['if', ['param', 'width'], 1, 0], ['sum_groups', 2, 1, 1], ['group_size'], ['attractor', 'dimension']]
    result += [{'schema': {'fields': FIELDS, 'preview': {'version': 1, 'parameter_count': exp}}, 'training': {'width': []}} for exp in expressions]
    result += [{'schema': {'fields': [], 'preview': {'version': 1, 'parameter_count': ['if', ['selected', ['param', 's'], 'W1'], 10, 80]}},
                'training': {'s': selected}} for selected in [True, False, 'all', 'none', ' w1,w3 ', ['W1', 'W3'], 'WF', 1, 0]]
    return result


def test_matches_browser_evaluator_for_shared_cases(tmp_path):
    root = Path(__file__).resolve().parents[1]
    compiler = root / 'web/node_modules/typescript'
    if not shutil.which('node') or not compiler.exists():
        pytest.skip('Browser parity check requires the existing frontend development dependencies')
    script = r'''
const fs = require('fs'), path = require('path');
const ts = require(process.argv[1]), root = process.argv[2], out = process.argv[3];
for (const name of ['values','preview']) {
 let code = ts.transpileModule(fs.readFileSync(path.join(root,'web/src/features/parameters',name+'.ts'),'utf8'),
   {compilerOptions:{module:ts.ModuleKind.ESNext,target:ts.ScriptTarget.ES2022}}).outputText;
 fs.writeFileSync(path.join(out,name+'.mjs'),code.replace('"./values"','"./values.mjs"'));
}
(async()=>{
 const p=await import('file://'+path.join(out,'preview.mjs'));
 const cases=JSON.parse(fs.readFileSync(0,'utf8'));
 console.log(JSON.stringify(cases.map(({schema:s,training:t})=>({
   parameter_count:p.parameterCount(s.preview,s.fields,t),
   trainable_parameter_count:p.trainableParameterCount(s.preview,s.fields,t),
   derived:p.derivedParameters(s.preview,s.fields,t),resolved_training:p.previewTraining(s.preview,s.fields,t)}))));
})();
'''
    examples = cases()
    run = subprocess.run(['node', '-e', script, str(compiler), str(root), str(tmp_path)],
                         input=json.dumps(examples), capture_output=True, text=True, check=True, timeout=30)
    expected = json.loads(run.stdout)
    for case, browser in zip(examples, expected, strict=True):
        actual = preview_parameters(case['schema'], case['training'])
        assert {k: v for k, v in actual.items() if k != 'warnings'} == browser, case
