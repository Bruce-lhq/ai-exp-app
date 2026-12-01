import json
from pathlib import Path
import os
import subprocess
import sys

import pytest

from ai_exp_app import file_scan


def test_scope_union_difference_and_directory_links_are_not_followed(tmp_path):
    root = tmp_path / 'cloud'
    nested = root / 'nested'
    nested.mkdir(parents=True)
    (nested / 'keep.txt').write_text('data')
    omitted = root / 'skip'
    omitted.mkdir()
    (omitted / 'secret').write_text('not indexed')
    (root / 'skip-other').write_text('included')
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'outside.txt').write_text('outside')
    (root / 'link').symlink_to(outside, target_is_directory=True)
    output = tmp_path / 'results'
    metadata = file_scan.scan({'version': 1, 'roots': [str(root), str(nested)], 'excludes': [str(omitted)]}, output, 'scan')
    rows = [json.loads(line) for line in (output / 'catalog.jsonl').read_text().splitlines()]
    assert metadata['complete'] and metadata['roots'] == [str(root)]
    assert len({row['path'] for row in rows}) == len(rows) == metadata['entry_count']
    assert str(root / 'skip-other') in {row['path'] for row in rows}
    assert not any(row['path'].startswith(str(omitted) + '/') for row in rows)
    assert not any('outside.txt' in row['path'] for row in rows)
    link = next(row for row in rows if row['path'] == str(root / 'link'))
    assert link['type'] == 'symlink' and link['link_target'] == str(outside)


def test_unreadable_subtree_is_recorded_as_incomplete(tmp_path, monkeypatch):
    root = tmp_path / 'cloud'
    denied = root / 'denied'
    denied.mkdir(parents=True)
    original = os.scandir

    def scandir(path):
        if str(path) == str(denied):
            raise PermissionError(13, 'Permission denied', str(path))
        return original(path)

    monkeypatch.setattr(os, 'scandir', scandir)
    metadata = file_scan.scan({'version': 1, 'roots': [str(root)]}, tmp_path / 'out', 'scan')
    assert not metadata['complete'] and metadata['error_count'] == 1
    assert metadata['errors'][0]['path'] == str(denied)
    assert metadata['errors'][0]['errno'] == 13


def test_interruption_does_not_leave_complete_marker(tmp_path, monkeypatch):
    root = tmp_path / 'cloud'
    root.mkdir()
    output = tmp_path / 'out'
    def interrupted(path):
        raise KeyboardInterrupt()
    monkeypatch.setattr(os, 'scandir', interrupted)
    with pytest.raises(KeyboardInterrupt):
        file_scan.scan({'version': 1, 'roots': [str(root)]}, output, 'scan')
    metadata = json.loads((output / 'catalog.json').read_text())
    assert not metadata['complete'] and metadata['error_count'] == 1


def test_uploaded_scanner_runs_without_package_and_excludes_own_task(tmp_path):
    cloud = tmp_path / 'cloud'
    work = cloud / '.task'
    work.mkdir(parents=True)
    (cloud / 'visible.txt').write_text('visible')
    script = work / 'scanner.py'
    script.write_bytes(Path(file_scan.__file__).read_bytes())
    scope = work / 'scope.json'
    scope.write_text(json.dumps({'version': 1, 'roots': [str(cloud)]}))
    result = subprocess.run([sys.executable, '-I', str(script), str(scope)], cwd=work,
        env={**os.environ, 'AI_EXP_TASK_DIR': str(work), 'AI_EXP_TASK_OUTPUT': str(work / 'outputs'), 'AI_EXP_TASK_ID': 'standalone'},
        capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    metadata = json.loads((work / 'outputs/catalog.json').read_text())
    rows = [json.loads(line) for line in (work / 'outputs/catalog.jsonl').read_text().splitlines()]
    assert metadata['internal_excludes'] == [str(work)]
    assert {row['path'] for row in rows} == {str(cloud), str(cloud / 'visible.txt')}


@pytest.mark.parametrize('include_all', [False, True])
def test_dependency_directories_are_excluded_by_default_but_can_be_included(tmp_path, include_all):
    cloud = tmp_path / 'cloud'
    project = cloud / 'project'
    project.mkdir(parents=True)
    omitted = [project / name for name in file_scan.DEFAULT_EXCLUDE_NAMES]
    for directory in omitted:
        directory.mkdir()
        (directory / 'checkpoint.py').write_text('dependency')
    cache = project / '.cache'
    cache.mkdir()
    (cache / 'dataset').write_text('keep data caches')
    excluded = cloud / 'explicit-exclude'
    excluded.mkdir()
    (excluded / 'checkpoint.pt').write_text('skip')
    (cloud / '.git').write_text('a file, not a directory')
    output = tmp_path / 'out'
    metadata = file_scan.scan({'version': 1, 'roots': [str(cloud), str(project)],
                              'excludes': [str(excluded)], 'include_all': include_all}, output, 'scan')
    rows = [json.loads(line) for line in (output / 'catalog.jsonl').read_text().splitlines()]
    paths = {row['path'] for row in rows}
    assert metadata['complete']
    assert set(metadata['internal_excludes']) == (set() if include_all else set(map(str, omitted)))
    assert str(cache / 'dataset') in paths and str(cloud / '.git') in paths
    assert not any(file_scan.within(path, str(excluded)) for path in paths)
    for directory in omitted:
        assert (str(directory / 'checkpoint.py') in paths) is include_all


def test_explicit_dependency_root_is_scanned_but_its_cache_children_are_excluded(tmp_path):
    root = tmp_path / '.venv'
    cache = root / '__pycache__'
    cache.mkdir(parents=True)
    (root / 'checkpoint.py').write_text('included')
    (cache / 'compiled.pyc').write_bytes(b'excluded')
    output = tmp_path / 'out'
    metadata = file_scan.scan({'version': 1, 'roots': [str(root)]}, output, 'scan')
    rows = [json.loads(line) for line in (output / 'catalog.jsonl').read_text().splitlines()]
    assert metadata['internal_excludes'] == [str(cache)]
    assert {row['path'] for row in rows} == {str(root), str(root / 'checkpoint.py')}


def test_user_exclusion_takes_precedence_over_default_directory_exclusion(tmp_path):
    root = tmp_path / 'cloud'
    project = root / 'project'
    (project / '.venv').mkdir(parents=True)
    metadata = file_scan.scan({'version': 1, 'roots': [str(root)], 'excludes': [str(project)]},
                              tmp_path / 'out', 'scan')
    assert metadata['complete'] and metadata['internal_excludes'] == []


@pytest.mark.parametrize('roots', [[], ['relative'], ['/a\0b']])
def test_no_default_root_or_invalid_scope(tmp_path, roots):
    with pytest.raises(ValueError):
        file_scan.scan({'version': 1, 'roots': roots}, tmp_path / 'out', 'scan')
