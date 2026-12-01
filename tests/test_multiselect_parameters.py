import pytest
from ai_exp_app.parameters.validation import coerce, validate_parameters
from ai_exp_remote.parser_probe import fields

FIELD = {'key': 'sharing', 'kind': 'string', 'default': 'all', 'has_default': True,
         'multi_select': {'options': ['W1','W2','W3'],
                          'single': {'field':'mode','value':'linear','label':'Wf'}}}

@pytest.mark.parametrize('value,expected', [(True,'all'),(False,'none'),('true','all'),
    ('false','none'),('all','all'),('none','none'),('W3,W1','W1,W3'),
    (['W1','W3'],'W1,W3'),('Wf','all'),('W1,W2,W3','all'),([], 'none')])
def test_selection_coercion(value, expected):
    assert coerce(FIELD, value) == expected


def test_selection_rejects_unknown_and_repairs_legacy_bool_without_warning():
    with pytest.raises(ValueError):
        coerce(FIELD, 'W4')
    result = validate_parameters([FIELD], {'training':{'sharing':False}})
    assert result['errors'] == result['warnings'] == []
    assert result['parameters']['training'] == {'sharing':'none'}


def test_argparse_metadata_is_available_without_importing_training(tmp_path):
    (tmp_path/'train.py').write_text('''import argparse
import nonexistent_training_dependency

def build_parser():
    parser = argparse.ArgumentParser()
    action = parser.add_argument('--sharing', default='all', help='formula')
    action.workbench_multi_select = {'options':['W1','W2','W3']}
    return parser
''')
    field = fields(tmp_path)[0]
    assert field['kind'] == 'string'
    assert field['multi_select'] == {'options':['W1','W2','W3']}
    assert field['help'] == 'formula'


def test_conditional_choices_reject_invalid_pair_and_use_dependency_default():
    application={'key':'application','kind':'string','default':'per_block','has_default':True,
                 'choices':['per_step','per_block']}
    position={'key':'position','kind':'string','default':'last','has_default':True,
              'choices':['first','middle','last'],
              'choices_when':{'field':'application','cases':{'per_block':['first','last']}}}
    for training in ({'application':'per_block','position':'middle'},{'position':'middle'}):
        result=validate_parameters([application,position],{'training':training})
        assert result['errors']==[{'field':'position','message':'不在可选值中'}]
    result=validate_parameters([application,position],{'training':{'application':'per_step','position':'middle'}})
    assert not result['errors']
    assert result['parameters']['training']['position']=='middle'
