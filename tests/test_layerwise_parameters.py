import json
import pytest
from ai_exp_app.parameters.validation import coerce, validate_parameters
from ai_exp_remote.parser_probe import fields

RULE = {'length_field': 'num_layers', 'element_type': 'integer',
        'discriminator': 'backbone', 'length_defaults': {'example_model': 2}}
FIELD = {'key': 'width', 'kind': 'integer', 'default': 0, 'has_default': True,
         'layerwise': RULE, 'aliases': [{'key': 'old_width', 'nonzero_precedence': True, 'backbones': ['example_model']}]}
SCHEMA = [{'key': 'num_layers', 'kind': 'integer', 'default': 0, 'has_default': True},
          {'key': 'backbone', 'kind': 'string', 'default': 'example_model', 'has_default': True}, FIELD]


def test_units_lists_and_original_representation():
    data = {'training': {'num_layers': 2, 'backbone': 'example_model', 'width': ['2K', 4096]}}
    result = validate_parameters(SCHEMA, data)
    assert not result['errors']
    assert result['parameters']['training']['width'] == [2000, 4096]
    assert data['training']['width'] == ['2K', 4096]
    assert coerce(FIELD, 2048) == 2048
    assert coerce(FIELD, '["2K",4096]') == [2000, 4096]


@pytest.mark.parametrize('value', [[1], [], [1, 2, 3], [True, 2], [[1], 2], [None, 2], ['NaN', 2], [1.5, 2]])
def test_bad_lists_do_not_silently_repair(value):
    result = validate_parameters(SCHEMA, {'training': {'width': value}})
    assert any(e['field'] == 'width' for e in result['errors'])


def test_infinity_and_backbone_defaults():
    field = {**FIELD, 'layerwise': {**RULE, 'element_type': 'number', 'allow_inf': True, 'backbones': ['example_model']}}
    result = validate_parameters([*SCHEMA[:2], field], {'training': {'width': ['inf', .5]}})
    assert not result['errors']
    assert json.dumps(result['parameters'], allow_nan=False)
    assert result['parameters']['training']['width'] == ['inf', .5]
    result = validate_parameters([*SCHEMA[:2], field], {'training': {'width': ['inf', .5], 'backbone': 'other'}})
    assert '不支持' in result['errors'][0]['message']


def test_legacy_alias_preserves_effective_width_and_does_not_mutate_history():
    data = {'training': {'old_width': [0, 1024], 'width': [2048, 4096]}}
    result = validate_parameters(SCHEMA, data)
    assert not result['errors']
    assert result['parameters']['training']['width'] == [2048, 1024]
    assert 'old_width' not in result['parameters']['training']
    assert any('迁移' in w['message'] for w in result['warnings'])
    assert data['training']['width'] == [2048, 4096]
    result = validate_parameters(SCHEMA, {'training': {'old_width': 0, 'width': 2048}})
    assert result['parameters']['training']['width'] == 2048
    result = validate_parameters(SCHEMA, {'training': {'old_width': 1024, 'width': 2048, 'backbone': 'other_model'}})
    assert result['parameters']['training']['width'] == 2048


def test_probe_hides_legacy_action_and_carries_numeric_element_type(tmp_path):
    (tmp_path/'train.py').write_text('''import argparse
import nonexistent_training_dependency

def build_parser():
    p = argparse.ArgumentParser()
    old = p.add_argument('--old-width', type=int, default=0)
    old.workbench_hidden = True
    a = p.add_argument('--width', type=str, default=0)
    a.workbench_layerwise = {'length_field':'num_layers','element_type':'integer'}
    a.workbench_aliases = [{'key':'old_width','nonzero_precedence':True}]
    tau = p.add_argument('--tau', type=float, default=float('inf'))
    tau.workbench_layerwise = {'length_field':'num_layers','element_type':'number','allow_inf':True}
    return p
''')
    result = fields(tmp_path)
    assert len(result) == 2
    assert result[1]['default'] == 'inf'
    json.dumps(result, allow_nan=False)
    assert result[0]['kind'] == 'integer'
    assert result[0]['aliases'][0]['key'] == 'old_width'


def test_cli_arrays_are_json_not_python_repr(tmp_path):
    from ai_exp_remote.launcher import build_launch
    field = {**FIELD, 'flags': ['--width']}
    run = {'run_id':'test', 'remote_path':'/runs/test', 'snapshot': {'path':str(tmp_path)},
           'parameters': {'training': {'width': [1, 'inf']}},
           'schema': {'fields':[field], 'integration': {'command':['python','train.py']}}}
    result = build_launch({'python':'python'}, run, [0])
    assert json.loads(result['parameter_argv'][1]) == [1, 'inf']
    assert result['parameter_argv'][1] == '[1, "inf"]'


def test_explicit_integration_carries_list_metadata_and_defaults():
    from ai_exp_remote.projects import schema_fields
    profile = {'parameters':[{'name':'width','type':'integer','default':[1,2], 'layerwise':RULE},
                             {'name':'tau','type':'number','default':'inf','layerwise':{**RULE,'allow_inf':True}},
                             {'name':'old','type':'integer','hidden':True}]}
    result = schema_fields(profile, None)
    assert [f['key'] for f in result] == ['width','tau']
    assert result[0]['layerwise'] == RULE
    assert result[0]['default'] == [1,2]
    assert result[1]['default'] == 'inf'


def test_probe_constraints_validate_every_layer_and_scalar(tmp_path):
    (tmp_path/'train.py').write_text('''import argparse

def build_parser():
    p = argparse.ArgumentParser()
    p.add_argument('--num-layers', type=int, default=2)
    a = p.add_argument('--strength', type=float, default=0.5)
    a.workbench_layerwise = {'length_field':'num_layers','element_type':'number'}
    a.workbench_constraints = {'min':0,'max':1}
    return p
''')
    schema=fields(tmp_path)
    assert schema[1]['constraints']=={'min':0,'max':1}
    for value in ([-1,.5],[.5,2],-1,2):
        result=validate_parameters(schema,{'training':{'strength':value}})
        assert result['errors'][0]['field']=='strength'
    result=validate_parameters(schema,{'training':{'strength':[0,1]}})
    assert not result['errors']


def test_strict_positive_constraint_rejects_zero_on_each_layer():
    field={**FIELD,'constraints':{'exclusive_min':0}}
    for value in (0,[0,1],[1,0]):
        with pytest.raises(ValueError, match='必须大于 0'):
            coerce(field,value)
    assert coerce(field,[1,2])==[1,2]


def test_legacy_scalar_infinity_null_is_repaired_without_mutating_original():
    field = {**FIELD, 'default': 'inf',
             'layerwise': {**RULE, 'element_type': 'number', 'allow_inf': True}}
    original = {'training': {'num_layers': 2, 'width': None}}
    result = validate_parameters([*SCHEMA[:2], field], original)
    assert not result['errors']
    assert result['parameters']['training']['width'] == 'inf'
    assert {'field': 'width', 'message': '旧缓存空值已恢复为源码默认值 inf'} in result['warnings']
    assert original['training']['width'] is None

    for value in ([None, 1], '[null, 1]'):
        result = validate_parameters([*SCHEMA[:2], field], {'training': {'width': value}})
        assert any(error['field'] == 'width' and '第 1 层' in error['message'] for error in result['errors'])
        assert not any('旧缓存' in warning['message'] for warning in result['warnings'])

    for nonlegacy in ({**field, 'default': 1},
                      {**field, 'layerwise': {**field['layerwise'], 'allow_inf': False}},
                      FIELD):
        result = validate_parameters([*SCHEMA[:2], nonlegacy], original)
        assert any(error['field'] == 'width' and '不能为空' in error['message'] for error in result['errors'])
        assert original['training']['width'] is None

DIMENSION = {**FIELD, 'key': 'dimension', 'layerwise': {**RULE, 'attractor_count_field': 'count'}}
DIM_SCHEMA = [*SCHEMA[:2], {'key': 'count', 'kind': 'integer', 'default': 2, 'has_default': True,
                          'layerwise': RULE}, DIMENSION]


@pytest.mark.parametrize('value', [64, [64, 128], [[64, 128]], [[64], [128]], [[64, '2K'], [128]]])
def test_attractor_dimensions_keep_nested_values_for_presets_history_and_queue(value):
    result = validate_parameters(DIM_SCHEMA, {'training': {'dimension': value, 'num_layers': 2}})
    assert not result['errors']
    assert result['parameters']['training']['dimension'] == ([[64, 2000], [128]] if value == [[64, '2K'], [128]] else value)


def test_attractor_axes_choose_k_before_l_and_allow_layerwise_counts():
    from ai_exp_app.parameters.validation import attractor_rows
    assert attractor_rows([64, 128], 2, 2) == [[64, 128], [64, 128]]
    assert attractor_rows([64, 128], 2, 3) == [[64] * 3, [128] * 3]
    assert attractor_rows([64, 128], 3, 2) == [[64, 128]] * 3
    assert attractor_rows([[64, 128], [256]], 2, [2, 3]) == [[64, 128], [256] * 3]
    result = validate_parameters(DIM_SCHEMA, {'training': {'dimension': [[64, 128], [256]], 'num_layers': 2, 'count': [2, 3]}})
    assert not result['errors']


@pytest.mark.parametrize('value', [[], [1, 2, 3], [[1], 2], [[1, 2, 3]], [[1], [2], [3]], [[[1]]], [[True]], [[None]], [[1.5]]])
def test_attractor_dimensions_reject_invalid_shape_and_elements(value):
    result = validate_parameters(DIM_SCHEMA, {'training': {'dimension': value, 'num_layers': 2}})
    assert any(error['field'] == 'dimension' for error in result['errors'])


def test_nested_attractor_cli_payload_is_json(tmp_path):
    from ai_exp_remote.launcher import build_launch
    run = {'run_id': 'nested', 'remote_path': '/runs/nested', 'snapshot': {'path': str(tmp_path)},
           'parameters': {'training': {'dimension': [[64, 128], [256]]}},
           'schema': {'fields': [{**DIMENSION, 'flags': ['--dimension']}],
                      'integration': {'command': ['python', 'train.py']}}}
    assert json.loads(build_launch({'python': 'python'}, run, [0])['parameter_argv'][1]) == [[64, 128], [256]]


def test_nested_dimensions_json_import_export_and_last_editor_are_offline(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from ai_exp_app.db import Store
    from ai_exp_app.projects.api import create_router
    store = Store(tmp_path / 'db')
    code = {'kind': 'working_tree', 'ref': None}
    store.put('projects', 'p', {'id': 'p', 'name': 'demo', 'code': code, 'config': {}})
    store.put('schemas', 'p', {'fields': DIM_SCHEMA, 'code': code, 'config': {}})
    monkeypatch.setattr('ai_exp_app.projects.api.remote', lambda *a, **kw: pytest.fail('cached import must not need SSH'))
    app = FastAPI(); app.include_router(create_router(store)); client = TestClient(app)
    document = {'training': {'num_layers': 2, 'count': [2, 3], 'dimension': [[64, '2K'], [128]]}, 'runtime': {'gpu_count': 1}}
    response = client.post('/api/projects/p/presets/import', json={'name': 'nested', 'document': document})
    assert response.status_code == 201, response.text
    saved = response.json()
    assert saved['parameters']['training']['dimension'] == [[64, 2000], [128]]
    exported = client.get('/api/projects/p/presets/' + saved['id'] + '/export').json()
    assert exported['parameters'] == saved['parameters']
    store.put('last_runs', 'p', {'parameters': exported['parameters']})
    assert client.get('/api/projects/p/editor-initial').json()['training']['dimension'] == [[64, 2000], [128]]
    assert document['training']['dimension'] == [[64, '2K'], [128]]
