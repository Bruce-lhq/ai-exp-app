import json
import pytest
from ai_exp_remote.preview import read_preview, validate_preview
from ai_exp_remote.projects import read_schema

PREVIEW = {'version': 1, 'parameter_count': ['*', ['param', 'width'], 100],
           'automatic': {'width': {'sentinel': 0, 'value': 512}}}


def test_preview_supports_inline_and_project_relative_json(tmp_path):
    (tmp_path / 'preview.json').write_text(json.dumps(PREVIEW))
    assert read_preview(tmp_path, 'preview.json') == PREVIEW
    assert read_preview(tmp_path, PREVIEW) == PREVIEW
    assert read_preview(tmp_path, None) is None
    assert validate_preview({'version': 1, 'parameter_count': ['if', False, 1, None]})


def test_preview_accepts_nullable_automatic_marker_without_rewriting_it(tmp_path):
    preview = {'version': 1, 'parameter_count': 100,
               'automatic': {'warmup_tokens': {'sentinel': None,
                             'value': ['floor', ['*', 0.01, ['param', 'max_tokens']]]}}}
    (tmp_path / 'preview.json').write_text(json.dumps(preview))
    assert read_preview(tmp_path, 'preview.json') == preview
    assert validate_preview(preview)['automatic']['warmup_tokens']['sentinel'] is None


@pytest.mark.parametrize('sentinel', [True, False, 'auto', [], {}, float('inf'), float('nan')])
def test_preview_rejects_invalid_automatic_markers(sentinel):
    with pytest.raises(ValueError):
        validate_preview({'version': 1, 'parameter_count': 100,
                          'automatic': {'width': {'sentinel': sentinel, 'value': 512}}})


@pytest.mark.parametrize('value', ['/tmp/preview.json', '../preview.json', {'version': 2, 'parameter_count': 1},
                                  {'version': 1, 'parameter_count': ['eval', '1']},
                                  {'version': 1, 'parameter_count': float('nan')}])
def test_preview_rejects_external_paths_and_unsupported_expressions(tmp_path, value):
    with pytest.raises((ValueError, OSError)):
        read_preview(tmp_path, value)


def test_preview_rejects_symlink_escape_size_and_complexity(tmp_path):
    outside = tmp_path.parent / 'outside-preview.json'
    outside.write_text(json.dumps(PREVIEW))
    (tmp_path / 'link.json').symlink_to(outside)
    with pytest.raises(ValueError):
        read_preview(tmp_path, 'link.json')
    (tmp_path / 'large.json').write_text(' ' * 262145)
    with pytest.raises(ValueError):
        read_preview(tmp_path, 'large.json')
    with pytest.raises(ValueError):
        validate_preview({'version': 1, 'parameter_count': ['+', *range(10001)]})


def test_read_schema_caches_preview_with_selected_code_and_invalid_preview_does_not_break_editor(tmp_path):
    profile = {'version': 1, 'parameters': [{'name': 'width', 'type': 'integer', 'default': 0}], 'preview': 'preview.json'}
    (tmp_path / 'workbench.project.json').write_text(json.dumps(profile))
    (tmp_path / 'preview.json').write_text(json.dumps(PREVIEW))
    result = read_schema({'path': str(tmp_path)})
    assert result['preview'] == PREVIEW
    assert result['warnings'] == []
    before = result['schema_fingerprint']
    (tmp_path / 'preview.json').write_text(json.dumps({**PREVIEW, 'parameter_count': 100}))
    assert read_schema({'path': str(tmp_path)})['schema_fingerprint'] != before
    (tmp_path / 'preview.json').write_text('{invalid')
    result = read_schema({'path': str(tmp_path)})
    assert result['fields'][0]['key'] == 'width'
    assert result['preview'] is None
    assert '参数量预览不可用' in result['warnings'][0]['message']


def test_derived_geometry_uses_the_same_bounded_expression_protocol():
    value = {'version': 1, 'parameter_count': 10, 'derived': {'dimension': {
        'when': True, 'layers': ['param', 'layers'], 'value': ['*', 4, ['layer', 'dimension']]}}}
    assert validate_preview(value) == value
    with pytest.raises(ValueError):
        validate_preview({**value, 'derived': {'dimension': {'value': 2}}})
    with pytest.raises(ValueError):
        validate_preview({**value, 'derived': {'dimension': {'when': True, 'layers': 2, 'value': ['eval', 'code']}}})


def test_preview_accepts_bounded_attractor_group_vocabulary():
    from ai_exp_remote.preview import validate_preview
    document = {'version': 1,
                'variables': {'d': ['attractor', 'dimension', 8]},
                'parameter_count': ['sum_layers', 2, ['sum_groups', 4, ['var', 'd'], ['*', ['group_size'], ['var', 'd']]]],
                'derived': {'dimension': {'when': True, 'layers': 2, 'value': ['attractor_values', 4, ['var', 'd']]}}}
    assert validate_preview(document) is document


def test_conditional_visibility_is_project_metadata_and_does_not_drop_parameters(tmp_path):
    from ai_exp_app.parameters.validation import validate_parameters
    profile={'version':1,'parameters':[
        {'name':'use_lora','type':'string','default':'lora','choices':['false','lora','pissa','eva'],
         'value_aliases':[{'from':True,'to':'lora'},{'from':False,'to':'false'}]},
        {'name':'eva_rho','type':'number','default':1,'constraints':{'min':1},
         'visible_when':{'field':'use_lora','values':['eva']}}]}
    (tmp_path/'workbench.project.json').write_text(json.dumps(profile))
    fields=read_schema({'path':str(tmp_path)})['fields']
    assert fields[1]['visible_when']=={'field':'use_lora','values':['eva']}
    for old,mode in [(True,'lora'),(False,'false'),('pissa','pissa'),('eva','eva')]:
        result=validate_parameters(fields,{'training':{'use_lora':old,'eva_rho':2}})
        assert not result['errors']
        assert result['parameters']['training']=={'use_lora':mode,'eva_rho':2}
    assert validate_parameters(fields,{'training':{'use_lora':'eva','eva_rho':.5}})['errors']
