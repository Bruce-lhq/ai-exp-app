def test_tail_log_reads_latest_complete_lines_without_changing_offsets(tmp_path):
    from ai_exp_remote.files import read_file
    raw=b'old line\n'+b'x'*120+b'\nlatest result\n'
    (tmp_path/'train.log').write_bytes(raw)
    tail=read_file({'path':str(tmp_path),'name':'train.log','tail':True,'limit':32})
    assert tail['content']=='latest result\n' and tail['next_offset']==len(raw)
    head=read_file({'path':str(tmp_path),'name':'train.log','offset':0,'limit':9})
    assert head['content']=='old line\n' and head['next_offset']==9
