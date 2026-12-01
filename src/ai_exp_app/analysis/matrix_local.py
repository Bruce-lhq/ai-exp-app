"""Read machine-local indexes with a durable, source-scoped fallback."""
import json
import sqlite3
from pathlib import Path

from ..config import Config
from ..machines import profiles

ERRORS = (OSError, ValueError, TypeError, KeyError, sqlite3.Error)
SOURCE_KEYS = ('ssh_alias','remote_root','remote_state_dir','connection_mode')


def remember(store, key, value):
    if store and store.get('matrix_local',key)!=value:
        store.put('matrix_local',key,value)


def workspaces(config,store,warnings):
    errors={}
    key='profiles'
    previous=(store.get('matrix_local',key) or {}) if store else {}
    try:
        registered=profiles(config,errors)
        encoded={name:dict(path=str(v.data_dir),cache=str(v.cache_root),file=str(v.config_file),port=v.port)
                 for name,v in registered.items()}
        for name,err in errors.items():
            if name in previous:
                encoded[name]=previous[name]
            warnings.append(f'{name}: {err}')
        if not encoded and not errors:
            encoded={config.local_settings['ssh_alias']:dict(path=str(config.data_dir),cache=str(config.cache_root),
                                                            file=str(config.config_file),port=config.port)}
        remember(store,key,encoded)
    except ERRORS+(AttributeError,) as exc:
        warnings.append(f'Matrix 设备列表：{str(exc)[:200]}')
        encoded=previous
    return {name:Config(Path(v['path']),Path(v['cache']),config.web_root,v['port'],Path(v['file']))
            for name,v in encoded.items()}


def machine_source(profile,store,warnings):
    """An unreadable configuration can use its old partition only as an offline snapshot."""
    locator=json.dumps([str(profile.data_dir.resolve()),str(profile.cache_root.resolve()),str(profile.config_file)])
    key='source:'+locator
    old=(store.get('matrix_local',key) or {}) if store else {}
    try:
        exists=profile.config_file.is_file()
        if old.get('file') and not exists:
            raise OSError('设备配置文件暂不可用')
        settings=profile.local_settings
        source={k:settings[k] for k in SOURCE_KEYS}
        if not all(isinstance(v,str) for v in source.values()):
            raise ValueError('设备配置格式无效')
        remember(store,key,{'settings':source,'file':exists})
        return source,True
    except ERRORS as exc:
        warnings.append(f'{profile.data_dir.name}: {str(exc)[:200]}')
        return old.get('settings'),False


def local_index(profile,store,kind,reader,warnings):
    source,readable=machine_source(profile,store,warnings)
    if source is None:
        return []
    key=json.dumps([str(profile.data_dir.resolve()),str(profile.cache_root.resolve()),source,kind],sort_keys=True)
    old=(store.get('matrix_local',key) or {}) if store else {}
    if readable:
        path=profile.data_dir/'app.sqlite3'
        try:
            if old.get('rows') and not path.is_file():
                raise OSError('工作区数据库暂不可用')
            rows=reader(path)
            remember(store,key,{'rows':rows})
            return rows
        except ERRORS as exc:
            warnings.append(f'{profile.data_dir.name}: {str(exc)[:200]}')
    return old.get('rows',[])
