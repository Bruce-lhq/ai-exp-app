import json
from datetime import datetime, timezone
import os
from pathlib import Path

import pytest

from ai_exp_app.file_index import find_files, import_index
from ai_exp_app.file_scan import scan


CONNECTION = {'connection_mode': 'ssh', 'ssh_alias': 'cloud', 'remote_root': '/agent'}


def build(tmp_path, roots, identity='first', excludes=(), complete=None):
    result = tmp_path / ('result-' + identity)
    metadata = scan({'version': 1, 'roots': list(map(str, roots)), 'excludes': list(map(str, excludes))}, result / 'outputs', identity)
    if complete is False:
        metadata.update(complete=False, error_count=1, errors=[{'path': str(roots[0]) + '/denied', 'error': 'denied'}])
        (result / 'outputs/catalog.json').write_text(json.dumps(metadata))
    imported = import_index(tmp_path / 'index', result, identity, CONNECTION)
    return result, imported


def test_complete_catalog_supports_offline_widening_pagination_and_filters(tmp_path):
    cloud = tmp_path / 'cloud'
    cloud.mkdir()
    for name, content in [('a.txt', 'a'), ('b.txt', 'bbbb'), ('c.py', 'print(1)')]:
        (cloud / name).write_text(content)
    build(tmp_path, [cloud])
    for path in cloud.iterdir():
        path.unlink()
    cloud.rmdir()  # Search must use the saved catalog, with no filesystem/cloud refresh.
    first = find_files(tmp_path / 'index', connection=CONNECTION, name='*.txt', limit=1)
    assert first['coverage_complete'] and first['truncated'] and first['total'] == 2
    assert first['items'][0]['path'] == str(cloud / 'a.txt')
    second = find_files(tmp_path / 'index', connection=CONNECTION, kind='file', offset=1, limit=1)
    assert second['total'] == 3 and second['items'][0]['path'] == str(cloud / 'b.txt')
    filtered = find_files(tmp_path / 'index', connection=CONNECTION, name='[!a]*.txt', min_size=3, max_size=5,
                          modified_after=0, modified_before=first['scanned_at'], path=str(cloud) + '/*')
    assert [item['name'] for item in filtered['items']] == ['b.txt']


def test_scope_coverage_and_connection_mismatch_are_not_empty_matches(tmp_path):
    cloud = tmp_path / 'cloud'
    omitted = cloud / 'omitted'
    omitted.mkdir(parents=True)
    build(tmp_path, [cloud], excludes=[omitted])
    assert find_files(tmp_path / 'index', connection=CONNECTION)['scope']['excludes'] == [str(omitted)]
    with pytest.raises(ValueError, match='unindexed'):
        find_files(tmp_path / 'index', connection=CONNECTION, roots=[str(cloud)])
    assert find_files(tmp_path / 'index', connection=CONNECTION, roots=[str(cloud)], excludes=[str(omitted)])['coverage_complete']
    with pytest.raises(ValueError, match='outside'):
        find_files(tmp_path / 'index', connection=CONNECTION, roots=[str(tmp_path / 'cloud2')])
    with pytest.raises(ValueError, match='different cloud'):
        find_files(tmp_path / 'index', connection={**CONNECTION, 'ssh_alias': 'other'}, index_id='first')
    with pytest.raises(ValueError, match='No file index'):
        find_files(tmp_path / 'none', connection=CONNECTION)


def test_extra_exclusions_narrow_the_inherited_index_scope(tmp_path):
    cloud = tmp_path / 'cloud'
    cache, old = cloud / 'cache', cloud / 'old'
    cache.mkdir(parents=True)
    old.mkdir()
    (cloud / 'keep.txt').write_text('keep')
    (old / 'old.txt').write_text('old')
    build(tmp_path, [cloud], excludes=[cache])
    result = find_files(tmp_path / 'index', connection=CONNECTION, excludes=[str(old)])
    assert result['coverage_complete']
    assert result['scope']['roots'] == [str(cloud)]
    assert set(result['scope']['excludes']) == {str(cache), str(old)}
    assert {item['path'] for item in result['items']} == {str(cloud), str(cloud / 'keep.txt')}


def test_latest_covering_index_is_selected_without_merging_snapshots(tmp_path):
    a, b = tmp_path / 'a', tmp_path / 'b'
    a.mkdir()
    b.mkdir()
    build(tmp_path, [a], 'first')
    build(tmp_path, [b], 'second')
    assert find_files(tmp_path / 'index', connection=CONNECTION)['snapshot_id'] == 'second'
    assert find_files(tmp_path / 'index', connection=CONNECTION, roots=[str(a)])['snapshot_id'] == 'first'
    with pytest.raises(ValueError, match='outside'):
        find_files(tmp_path / 'index', connection=CONNECTION, roots=[str(a), str(b)])
    with pytest.raises(ValueError, match='outside'):
        find_files(tmp_path / 'index', connection=CONNECTION, index_id='second', roots=[str(a)])


def test_partial_scan_is_reported_even_with_no_matches(tmp_path):
    cloud = tmp_path / 'cloud'
    cloud.mkdir()
    build(tmp_path, [cloud], complete=False)
    result = find_files(tmp_path / 'index', connection=CONNECTION, name='missing')
    assert not result['coverage_complete'] and result['error_count'] == 1 and result['items'] == []


def test_import_failure_is_atomic_and_task_identity_must_match(tmp_path):
    cloud = tmp_path / 'cloud'
    cloud.mkdir()
    result, _ = build(tmp_path, [cloud])
    before = (tmp_path / 'index/first.sqlite3').read_bytes()
    with pytest.raises(ValueError, match='identity'):
        import_index(tmp_path / 'index', result, 'different', CONNECTION)
    with (result / 'outputs/catalog.jsonl').open('a') as stream:
        stream.write(json.dumps({'path': '/outside', 'name': 'outside'}) + '\n')
    with pytest.raises(ValueError, match='out-of-scope'):
        import_index(tmp_path / 'index', result, 'first', CONNECTION)
    assert (tmp_path / 'index/first.sqlite3').read_bytes() == before
    assert not list((tmp_path / 'index').glob('.import-*'))


def test_symlink_descendants_are_not_treated_as_indexed(tmp_path):
    cloud, outside = tmp_path / 'cloud', tmp_path / 'outside'
    cloud.mkdir()
    outside.mkdir()
    (cloud / 'link').symlink_to(outside, target_is_directory=True)
    build(tmp_path, [cloud])
    result = find_files(tmp_path / 'index', connection=CONNECTION, kind='symlink')
    assert result['items'][0]['path'] == str(cloud / 'link')
    with pytest.raises(ValueError, match='symbolic link'):
        find_files(tmp_path / 'index', connection=CONNECTION, roots=[str(cloud / 'link/sub')])


def test_internal_task_directory_is_excluded_and_not_claimed_as_covered(tmp_path):
    cloud = tmp_path / 'cloud'
    work = cloud / '.task'
    work.mkdir(parents=True)
    result = tmp_path / 'result'
    scan({'version': 1, 'roots': [str(cloud)]}, result / 'outputs', 'internal', [str(work)])
    import_index(tmp_path / 'index', result, 'internal', CONNECTION)
    indexed = find_files(tmp_path / 'index', connection=CONNECTION)
    assert indexed['internal_excludes'] == [str(work)]
    assert all(item['path'] != str(work) for item in indexed['items'])
    with pytest.raises(ValueError, match='internally excluded'):
        find_files(tmp_path / 'index', connection=CONNECTION, roots=[str(work / 'outputs')])


def test_default_excluded_directories_are_not_claimed_as_indexed_roots(tmp_path):
    cloud = tmp_path / 'cloud'
    omitted = cloud / '.venv'
    omitted.mkdir(parents=True)
    build(tmp_path, [cloud])
    indexed = find_files(tmp_path / 'index', connection=CONNECTION, roots=[str(cloud)])
    assert indexed['coverage_complete'] and indexed['internal_excludes'] == [str(omitted)]
    with pytest.raises(ValueError, match='internally excluded'):
        find_files(tmp_path / 'index', connection=CONNECTION, roots=[str(omitted)])
    with pytest.raises(ValueError, match='internally excluded'):
        find_files(tmp_path / 'index', connection=CONNECTION, roots=[str(omitted / 'lib')])
    # An explicit empty difference is still a valid query.
    assert find_files(tmp_path / 'index', connection=CONNECTION,
                      roots=[str(omitted)], excludes=[str(omitted)])['total'] == 0


def test_legacy_catalog_keeps_dependency_files_and_gets_iso_times(tmp_path):
    cloud = tmp_path / 'cloud'
    library = cloud / '.venv' / 'checkpoint.py'
    library.parent.mkdir(parents=True)
    library.write_text('legacy index includes dependencies')
    os.utime(library, (1700000000.25, 1700000000.25))
    result = tmp_path / 'legacy'
    metadata = scan({'version': 1, 'roots': [str(cloud)], 'include_all': True}, result / 'outputs', 'legacy')
    metadata.pop('internal_excludes')  # Old catalogs may omit this field.
    (result / 'outputs/catalog.json').write_text(json.dumps(metadata))
    import_index(tmp_path / 'index', result, 'legacy', CONNECTION)
    found = find_files(tmp_path / 'index', connection=CONNECTION, roots=[str(library.parent)], kind='file')
    assert found['internal_excludes'] == []
    item = found['items'][0]
    assert item['path'] == str(library) and item['size_bytes'] == library.stat().st_size
    assert item['modified_at'] == 1700000000.25
    assert item['modified_iso'] == '2023-11-14T22:13:20.250000Z'
    assert datetime.fromisoformat(item['modified_iso']).tzinfo == timezone.utc


def test_out_of_range_legacy_timestamp_keeps_numeric_value(tmp_path):
    cloud = tmp_path / 'cloud'
    cloud.mkdir()
    result, _ = build(tmp_path, [cloud])
    catalog = result / 'outputs/catalog.jsonl'
    row = json.loads(catalog.read_text())
    row['modified_at'] = 1e20
    catalog.write_text(json.dumps(row) + '\n')
    import_index(tmp_path / 'index', result, 'first', CONNECTION)
    item = find_files(tmp_path / 'index', connection=CONNECTION)['items'][0]
    assert item['modified_at'] == 1e20 and item['modified_iso'] is None


def test_many_internal_exclusions_do_not_expand_sql_query(tmp_path):
    cloud = tmp_path / 'cloud'
    cloud.mkdir()
    result, _ = build(tmp_path, [cloud])
    manifest = result / 'outputs/catalog.json'
    metadata = json.loads(manifest.read_text())
    metadata['internal_excludes'] = [str(cloud / f'project-{number}' / '.venv') for number in range(1100)]
    manifest.write_text(json.dumps(metadata))
    import_index(tmp_path / 'index', result, 'first', CONNECTION)
    found = find_files(tmp_path / 'index', connection=CONNECTION)
    assert found['total'] == 1 and len(found['internal_excludes']) == 1100


@pytest.mark.parametrize('arguments', [{'min_size': -1}, {'min_size': 4, 'max_size': 2}, {'offset': -1},
                                       {'limit': 0}, {'kind': 'unknown'}, {'modified_after': float('nan')}])
def test_invalid_filters_fail_before_search(tmp_path, arguments):
    with pytest.raises(ValueError):
        find_files(tmp_path / 'index', connection=CONNECTION, **arguments)
