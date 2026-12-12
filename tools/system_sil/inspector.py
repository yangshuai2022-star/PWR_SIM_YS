"""Inspect sparse System SIL traces without adding product-specific limits."""
from bisect import bisect_left, bisect_right
import math


_BASE_COLUMNS = {
    'tick', 'window_n', 'state', 'enable', 'trip', 'contact',
    'mean_v', 'min_v', 'max_v', 'peak_a',
}


def _integer(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(name)
    if not math.isfinite(value) or int(value) != value:
        raise ValueError(name)
    return int(value)


def _validate_rows(rows, duration_ticks):
    if not rows:
        raise ValueError('empty trace')
    expected_start = 0
    for row in rows:
        if _BASE_COLUMNS - row.keys():
            raise ValueError('trace columns')
        for name, value in row.items():
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError('trace value')
            if not math.isfinite(value):
                raise ValueError('trace value')
        tick = _integer(row['tick'], 'tick')
        count = _integer(row['window_n'], 'window_n')
        if count <= 0 or tick - count + 1 != expected_start:
            raise ValueError('trace windows')
        expected_start = tick + 1
    if expected_start != duration_ticks:
        raise ValueError('trace length')


def _state_path(rows):
    states = []
    ticks = []
    for row in rows:
        state = _integer(row['state'], 'state')
        if not states or state != states[-1]:
            states.append(state)
            ticks.append(_integer(row['tick'], 'tick'))
    return states, ticks


def _window_mean(rows, row_ends, start_tick, end_tick):
    """Combine only complete producer windows within the requested range."""
    first = bisect_right(row_ends, start_tick)
    last = bisect_left(row_ends, end_tick)
    if first == len(rows) or last == len(rows) or row_ends[last] != end_tick:
        raise ValueError('partial mean window')
    first_start = row_ends[first] - _integer(rows[first]['window_n'], 'window_n')
    if first_start != start_tick:
        raise ValueError('partial mean window')
    total = sum(row['window_n'] * row['mean_v'] for row in rows[first:last + 1])
    return total / (end_tick - start_tick)


def _first_checkpoint(rows, ticks, case):
    allowed = {'state', 'fault', 'enable', 'relay', 'contact', 'trip', 'pw'}
    for ms, required in sorted(case.get('checks', []), key=lambda item: item[0]):
        if not isinstance(ms, int) or not 0 <= ms < case['duration_ms']:
            raise ValueError('checkpoint')
        if not isinstance(required, dict) or required.keys() - allowed:
            raise ValueError('checkpoint')
        tick = ms * 60
        index = bisect_right(ticks, tick) - 1
        if index < 0:
            raise ValueError('checkpoint coverage')
        row = rows[index]
        if any(row[name] != value for name, value in required.items()):
            return dict(kind='checkpoint', tick=tick, checkpoint_ms=ms,
                        required=required, observed={name: row[name] for name in required})
    return None


def inspect_trace(rows, case):
    """Return first observations of case-defined violations and trace metrics."""
    if not isinstance(case, dict) or not isinstance(case.get('duration_ms'), int):
        raise ValueError('duration_ms')
    duration_ticks = case['duration_ms'] * 60
    if duration_ticks <= 0:
        raise ValueError('duration_ms')
    _validate_rows(rows, duration_ticks)
    ticks = [_integer(row['tick'], 'tick') for row in rows]
    row_ends = [tick + 1 for tick in ticks]

    findings = []
    for row in rows:
        tick = _integer(row['tick'], 'tick')
        if row['enable'] and (row['trip'] or _integer(row['state'], 'state') in (0, 7)):
            finding = dict(kind='enabled_in_inhibited_state', tick=tick,
                           state=_integer(row['state'], 'state'), trip=row['trip'])
            for name in ('enable_after', 'duty', 'state_before', 'vbus_v'):
                if name in row:
                    finding[name] = row[name]
            findings.append(finding)
            break
    for row in rows:
        if row['enable'] and not row['contact']:
            findings.append(dict(kind='enable_without_contact', tick=_integer(row['tick'], 'tick')))
            break

    states, state_ticks = _state_path(rows)
    expected = case.get('path')
    if expected is not None:
        if not isinstance(expected, list) or any(not isinstance(value, int) for value in expected):
            raise ValueError('path')
        mismatch = next((index for index, (actual, wanted) in enumerate(zip(states, expected))
                         if actual != wanted), None)
        if mismatch is None and len(states) != len(expected):
            mismatch = min(len(states), len(expected))
        if mismatch is not None:
            tick = state_ticks[mismatch] if mismatch < len(state_ticks) else _integer(rows[-1]['tick'], 'tick')
            findings.append(dict(kind='state_sequence', tick=tick, expected=expected, observed=states))

    checkpoint = _first_checkpoint(rows, ticks, case)
    if checkpoint:
        findings.append(checkpoint)

    worst_mean_error = None
    for window in case.get('windows', []):
        if not isinstance(window, dict) or set(window) != {'start_ms', 'end_ms', 'mean_v'}:
            raise ValueError('window')
        start_ms, end_ms = window['start_ms'], window['end_ms']
        limits = window['mean_v']
        if (not isinstance(start_ms, int) or not isinstance(end_ms, int) or
                start_ms < 0 or end_ms > case['duration_ms'] or start_ms >= end_ms or
                start_ms % 100 or end_ms % 100 or not isinstance(limits, list) or len(limits) != 2):
            raise ValueError('window')
        low, high = limits
        if not all(isinstance(value, (int, float)) and math.isfinite(value) for value in limits) or low > high:
            raise ValueError('window')
        start_tick, end_tick = start_ms * 60, end_ms * 60
        mean_v = _window_mean(rows, row_ends, start_tick, end_tick)
        error = max(low - mean_v, mean_v - high, 0.0)
        worst_mean_error = max(worst_mean_error or 0.0, error)
        if error and not any(item['kind'] == 'mean_out_of_range' for item in findings):
            findings.append(dict(kind='mean_out_of_range', tick=start_tick, start_ms=start_ms,
                                 end_ms=end_ms, mean_v=mean_v, mean_v_range=limits))

    findings.sort(key=lambda item: (item['tick'], item['kind']))
    return dict(findings=findings, metrics=dict(
        max_v=max(row['max_v'] for row in rows),
        min_v=min(row['min_v'] for row in rows),
        peak_a=max(row['peak_a'] for row in rows),
        worst_mean_error_v=worst_mean_error,
    ))
