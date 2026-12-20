"""Daily changes and descriptive scatter pairs, preserving observation intervals."""
from math import sqrt, isfinite


def changes(observations, mode):
    """No forward fill; the previous valid source observation defines each interval."""
    if mode not in ('bp', 'percent'):
        raise ValueError('Unknown change unit')
    result = {}
    previous = None
    for day, value in sorted(observations.items()):
        if value is None:
            continue
        if not isfinite(value) or (mode == 'percent' and value <= 0):
            raise ValueError('Invalid source value')
        if previous is not None:
            prev_day, prev_value = previous
            delta = value - prev_value if mode == 'bp' else (value / prev_value - 1) * 100
            result[day] = {'start_day': prev_day, 'end_day': day, 'change': delta,
                           'unit': mode, 'value': value}
        previous = (day, value)
    return result


def correlation(points):
    if len(points) < 3:
        return None
    xs = [p['x'] for p in points]
    ys = [p['y'] for p in points]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    xx = sum((x - mx) ** 2 for x in xs)
    yy = sum((y - my) ** 2 for y in ys)
    if xx == 0 or yy == 0:
        return None
    return max(-1.0, min(1.0, sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sqrt(xx * yy)))


def scatter(left, right, count):
    # A common end date alone is insufficient when one series skipped a holiday.
    points = [{'day': d, 'start_day': left[d]['start_day'],
               'x': left[d]['change'], 'y': right[d]['change']}
              for d in sorted(left.keys() & right.keys())
              if left[d]['start_day'] == right[d]['start_day']]
    if count:
        points = points[-count:]
    return {'points': points, 'n': len(points), 'pearson_r': correlation(points),
            'from': points[0]['start_day'] if points else None,
            'to': points[-1]['day'] if points else None,
            'note': 'Same observation-date intervals; intraday fixing times may differ. Descriptive association, not causality or predictive evidence.'}


def build_comparison(series, definitions):
    """Caller supplies source-controlled values and unit declarations."""
    deltas = {key: changes(values, definitions[key]['change_unit']) for key, values in series.items()}
    days = sorted(set().union(*(v.keys() for v in deltas.values())))
    table = [{'day': day, 'series': {key: values.get(day) for key, values in deltas.items()}}
             for day in days]
    pairs = (('us10_real', 'gold'), ('dollar_index', 'gold'), ('dollar_index', 'usdjpy'))
    plots = {f'{a}__{b}': {str(n): scatter(deltas[a], deltas[b], n) for n in (20, 60, 0)}
             for a, b in pairs if a in deltas and b in deltas}
    return {'definitions': definitions, 'daily_changes': table, 'scatter': plots,
            'missing_policy': 'null; never fill with zero or a previous price',
            'scope': 'Daily observation-date association. Different fixing times prevent a synchronized-close interpretation.'}
