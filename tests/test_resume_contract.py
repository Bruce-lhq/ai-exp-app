from ai_exp_remote.resume import validate_resume_metadata

def test_model_only_not_exact():
    errors=validate_resume_metadata({'model_state':{}},{'world_size':2,'requires_scaler':False})
    assert any('optimizer_state' in e for e in errors)
    assert any('rng_states' in e for e in errors)

def test_all_rank_states_required():
    c=dict(model_state={},optimizer_state={},rng_states=[{}],train_sample_cursors=[0],world_size=2)
    assert len(validate_resume_metadata(c,{'world_size':2}))==2


def test_resume_schema_equivalence_accepts_aliases_and_equal_layer_lists(monkeypatch):
    from ai_exp_remote import resume
    field = {'key':'width','kind':'integer','default':0,'has_default':True,
             'layerwise':{'length_field':'num_layers','element_type':'integer'},
             'aliases':[{'key':'legacy_width','nonzero_precedence':True}]}
    run = {'project':{}, 'snapshot':{'path':'/project'}, 'remote_path':'/runs/a','gpu_count':1,
           'schema':{'integration':{'command':['python','train.py']},'fields':[field,{'key':'num_layers'}]},
           'parameters':{'training':{'num_layers':2,'width':[2048,2048]}}}
    saved = {'num_layers':2,'width':0,'legacy_width':2048}
    monkeypatch.setattr(resume,'verify',lambda *args,**kwargs: {'training':dict(saved),'runtime':{'gpu_count':1}})
    assert resume.validate(run)['training'] == saved
    assert run['parameters']['training']['width'] == [2048,2048]
    saved.update(width=[2048,4096],legacy_width=0)
    import pytest
    from ai_exp_remote.state import AgentError
    with pytest.raises(AgentError,match='训练参数与 checkpoint 不一致'):
        resume.validate(run)


def test_resume_schema_equivalence_uses_effective_default_layer_count_and_rejects_bad_lengths(monkeypatch):
    from ai_exp_remote import resume
    import pytest
    from ai_exp_remote.state import AgentError
    fields=[{'key':'backbone'},{'key':'num_layers'}, {'key':'gamma','layerwise':{
        'length_field':'num_layers','discriminator':'backbone','length_defaults':{'example':2}}}]
    run={'project':{},'snapshot':{'path':'/project'},'remote_path':'/runs/a','gpu_count':1,
         'schema':{'integration':{},'fields':fields},
         'parameters':{'training':{'backbone':'example','num_layers':0,'gamma':[.1,.1]}}}
    saved={'backbone':'example','num_layers':0,'gamma':.1}
    monkeypatch.setattr(resume,'verify',lambda *a,**kw: {'training':dict(saved),'runtime':{'gpu_count':1}})
    resume.validate(run)
    saved['gamma']=[.1]
    with pytest.raises(AgentError):resume.validate(run)


def test_comparable_parameters_keeps_alias_scope_and_infinite_temperature():
    from ai_exp_remote.parameter_values import comparable_parameters
    fields = [{'key':'num_layers','default':2},{'key':'backbone','default':'llt'},
              {'key':'width','default':0,'aliases':[{'key':'old','nonzero_precedence':True,'backbones':['llt']}],
               'layerwise':{'length_field':'num_layers'}},
              {'key':'temperature','layerwise':{'length_field':'num_layers','allow_inf':True}}]
    original={'num_layers':2,'backbone':'llt','old':[0,1024],'width':[2048,4096],'temperature':float('inf')}
    result=comparable_parameters(original,fields)
    assert result['width']==(2048,1024)
    assert result['temperature']==('inf','inf')
    assert original['width']==[2048,4096]
    original['backbone']='s1llt'
    assert comparable_parameters(original,fields)['width']==(2048,4096)


def test_resume_comparison_still_rejects_gpu_missing_fields_and_numeric_changes(monkeypatch):
    import pytest
    from ai_exp_remote import resume
    from ai_exp_remote.state import AgentError
    run={'project':{},'snapshot':{'path':'/project'},'remote_path':'/runs/a','gpu_count':1,
         'schema':{'integration':{},'fields':[]},'parameters':{'training':{'lr':.1}}}
    for saved,gpus in [({'lr':.2},1),({},1),({'lr':.1},2)]:
        monkeypatch.setattr(resume,'verify',lambda *a,**kw: {'training':dict(saved),'runtime':{'gpu_count':gpus}})
        with pytest.raises(AgentError):resume.validate(run)


def test_resume_selection_legacy_boolean_and_projection_order_are_equivalent():
    from ai_exp_remote.parameter_values import comparable_parameters
    fields=[{'key':'sharing','multi_select':{'options':['W1','W2','W3'],
            'single':{'label':'Wf','field':'mode','value':'linear'}}}]
    for value in (True,'true','all','Wf'):
        assert comparable_parameters({'sharing':value},fields)=={'sharing':('W1','W2','W3')}
    assert comparable_parameters({'sharing':'W3,W1'},fields)==comparable_parameters({'sharing':['W1','W3']},fields)


def test_resume_attractor_axes_are_canonical_without_changing_saved_input():
    from ai_exp_remote.parameter_values import comparable_parameters
    fields = [{'key': 'L', 'default': 2}, {'key': 'K', 'default': 2},
              {'key': 'd', 'layerwise': {'length_field': 'L', 'attractor_count_field': 'K'}}]
    assert comparable_parameters({'d': [64, 128]}, fields)['d'] == ((64, 128), (64, 128))
    assert comparable_parameters({'d': [[64], [128]]}, fields)['d'] == ((64, 64), (128, 128))
    assert comparable_parameters({'d': 64}, fields) == comparable_parameters({'d': [[64, 64]]}, fields)
    assert comparable_parameters({'d': [[64, 128], [256]], 'K': [2, 3]}, fields)['d'] == ((64, 128), (256, 256, 256))
    import pytest
    for value in ([], [1, 2, 3], [[1], 2], [[1, 2, 3]], [[[1]]]):
        with pytest.raises(ValueError):comparable_parameters({'d': value}, fields)
