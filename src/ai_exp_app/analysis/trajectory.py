def effective_trajectory(records, attempts):
    if not attempts:
        return records
    kept = {}
    known = {a['id'] for a in attempts}
    grouped = {identity: [] for identity in known}
    for row in records:
        if row.get('attempt_id') in known:
            grouped[row['attempt_id']].append(row)
    step_boundaries = any(a.get('resume_step') is not None for a in attempts)
    for index, attempt in enumerate(attempts):
        axis = 'tokens' if attempt.get('resume_tokens') is not None else 'step'
        boundary = attempt.get('resume_tokens') if axis == 'tokens' else attempt.get('resume_step')
        if index and boundary is not None:
            kept = {key: row for key, row in kept.items() if row.get(axis) is None or row[axis] <= boundary}
        for row in grouped[attempt['id']]:
            key = ((row['metric'], 'tokens', row['tokens']) if row.get('tokens') is not None else
                   (row['metric'], 'step', row['step']) if step_boundaries and row.get('step') is not None else object())
            # A replacement takes its latest observation's position, as before.
            kept.pop(key, None)
            kept[key] = row
    return [*kept.values(), *(r for r in records if r.get('attempt_id') not in known)]
