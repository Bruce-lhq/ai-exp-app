TERMINAL = {'completed', 'stopped', 'failed', 'paused', 'external_exited'}


def should_auto_add(visibility: str, status: str) -> bool:
    return visibility == 'absent' and status in TERMINAL


def history_key(record):
    source = record.get('source', {})
    return ('remote:' + source['path'].rstrip('/') if source.get('kind') == 'remote'
            else 'local:' + record.get('order_id', record['id']))


def ordered_history(store):
    with store.lock:
        rows = store.list('history')
        visible = [r for r in rows if r.get('visibility') not in {'removed', 'tracking'}]
        removed = {history_key(r) for r in rows if r.get('visibility') == 'removed'}
        saved = store.get('preferences', 'history_order') or {'keys': []}
        keys = [key for key in saved['keys'] if key not in removed]
        known = set(keys)
        # Migrate the existing insertion order once; subsequent new entries prepend.
        keys = [history_key(r) for r in reversed(visible) if history_key(r) not in known] + keys
        if saved['keys'] != keys or not store.get('preferences', 'history_order'):
            store.put('preferences', 'history_order', {'keys': keys})
        positions = {key: i for i, key in enumerate(keys)}
        return sorted(visible, key=lambda r: positions[history_key(r)])
