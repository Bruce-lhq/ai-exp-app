"""Schema-declared representation equivalence for strict-resume comparisons."""


def comparable_parameters(training, fields):
    result = dict(training)
    definitions = {field['key']: field for field in fields}

    def layers(value, field):
        rule = field.get('layerwise')
        if not rule:
            return value
        length_key = rule['length_field']
        count = training.get(length_key, definitions.get(length_key, {}).get('default'))
        selected = training.get(rule.get('discriminator', 'backbone'),
                                definitions.get(rule.get('discriminator', 'backbone'), {}).get('default'))
        if count == 0:
            count = rule.get('length_defaults', {}).get(selected)
        if not isinstance(count, int) or isinstance(count, bool) or count < 1:
            raise ValueError(length_key + ': invalid layer count')
        if rule.get('attractor_count_field'):
            count_key = rule['attractor_count_field']
            counts = training.get(count_key, definitions.get(count_key, {}).get('default'))
            counts = counts if isinstance(counts, list) else [counts] * count
            if len(counts) != count or any(not isinstance(k, int) or isinstance(k, bool) or k < 1 for k in counts):
                raise ValueError(count_key + ': invalid attractor counts')
            if not isinstance(value, list):
                rows = [[value]] * count
            elif not value:
                raise ValueError(field['key'] + ': empty dimension list')
            elif any(isinstance(item, list) for item in value):
                if not all(isinstance(item, list) for item in value) or len(value) not in (1, count):
                    raise ValueError(field['key'] + ': invalid nested dimension list')
                rows = value * count if len(value) == 1 else value
            elif all(k == len(value) for k in counts):
                rows = [value] * count
            elif len(value) == count:
                rows = [[item] for item in value]
            else:
                raise ValueError(field['key'] + ': invalid K/L dimension list')
            result = []
            for row, k in zip(rows, counts):
                if len(row) not in (1, k) or any(isinstance(item, (bool, list, dict)) or item is None for item in row):
                    raise ValueError(field['key'] + ': invalid attractor values')
                result.append(tuple(row * k if len(row) == 1 else row))
            return tuple(result)
        if isinstance(value, list):
            if len(value) != count:
                raise ValueError(field['key'] + ': invalid layer list length')
            values = value
        else:
            values = [value] * count
        for item in values:
            if isinstance(item, (bool, list, dict)) or item is None:
                raise ValueError(field['key'] + ': invalid numeric layer value')
        return tuple('inf' if rule.get('allow_inf') and (item == float('inf') or isinstance(item,str) and item.strip().lower() == 'inf') else item for item in values)

    for key, field in definitions.items():
        for entry in field.get('aliases', []):
            alias = {'key': entry} if isinstance(entry, str) else entry
            old = alias['key']
            selected = training.get('backbone', definitions.get('backbone', {}).get('default'))
            if old not in result or alias.get('backbones') and selected not in alias['backbones']:
                continue
            if alias.get('nonzero_precedence'):
                previous = layers(result[old], field)
                current = layers(result.get(key, field.get('default')), field)
                if isinstance(previous, tuple):
                    result[key] = [old_value if old_value != 0 else new_value for old_value, new_value in zip(previous, current)]
                else:
                    result[key] = previous if previous != 0 else current
            elif key not in result:
                result[key] = result[old]
            result.pop(old)
        if key in result:
            result[key] = layers(result[key], field)
            selection = field.get('multi_select')
            if selection:
                options = selection['options']
                raw = result[key]
                text = str(raw).strip().lower()
                label = selection.get('single', {}).get('label', '').lower()
                if raw is True or text in {'all', 'true', '1', 'yes', 'on'} or label and text == label:
                    selected = set(options)
                elif raw is False or text in {'none', 'false', '0', 'no', 'off', ''}:
                    selected = set()
                else:
                    selected = set(raw if isinstance(raw, list) else str(raw).split(','))
                    if any(not isinstance(item, str) for item in selected):
                        raise ValueError(key + ': invalid selection')
                    selected = {item.strip() for item in selected}
                if not selected <= set(options):
                    raise ValueError(key + ': invalid selection')
                result[key] = tuple(option for option in options if option in selected)
    return result
