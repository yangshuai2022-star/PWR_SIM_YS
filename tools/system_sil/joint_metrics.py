"""Extract disturbance and recovery measurements from sparse System SIL rows."""
from bisect import bisect_left, bisect_right

from inspector import _integer, _validate_rows


_COLUMNS = {'tick', 'window_n', 'min_v', 'max_v', 'peak_a', 'state', 'pw', 'fault', 'vbus_v'}


def _validate(rows, case):
    if not isinstance(case, dict) or not rows:
        raise ValueError('case')
    duration_ticks = _integer(rows[-1]['tick'], 'tick') + 1
    if 'duration_ms' in case:
        duration = _integer(case['duration_ms'], 'duration_ms')
        if duration <= 0:
            raise ValueError('duration_ms')
        duration_ticks = duration * 60
    _validate_rows(rows, duration_ticks)
    ticks = []
    for row in rows:
        if _COLUMNS - row.keys():
            raise ValueError('trace columns')
        tick = _integer(row['tick'], 'tick')
        ticks.append(tick)
    for field in ('min_v_tick', 'max_v_tick', 'peak_a_tick'):
        present = [field in row for row in rows]
        if any(present) and not all(present):
            raise ValueError(field)
        if all(present):
            for row in rows:
                location = _integer(row[field], field)
                first = _integer(row['tick'], 'tick') - _integer(row['window_n'], 'window_n') + 1
                if not first <= location <= row['tick']:
                    raise ValueError(field)
    events = []
    for name in ('disturbance_tick', 'restore_tick'):
        if name not in case:
            raise ValueError(name)
        tick = _integer(case[name], name)
        index = bisect_left(ticks, tick)
        if tick < 0 or tick >= duration_ticks or index == len(ticks) or ticks[index] != tick:
            raise ValueError('event sample')
        events.append(tick)
    if events[0] >= events[1]:
        raise ValueError('event order')
    return ticks


def _tick_range(rows, matching, tick_field):
    if all(tick_field in row for row in rows):
        locations = []
        for index in matching:
            row = rows[index]
            location = _integer(row[tick_field], tick_field)
            first = _integer(row['tick'], 'tick') - _integer(row['window_n'], 'window_n') + 1
            if not first <= location <= row['tick']:
                raise ValueError(tick_field)
            locations.append(location)
        return [min(locations), max(locations)]
    return [
        int(rows[matching[0]]['tick'] - rows[matching[0]]['window_n'] + 1),
        int(rows[matching[-1]]['tick']),
    ]


def _metric(rows, indexes, field, selector):
    value = selector(rows[index][field] for index in indexes)
    matching = [index for index in indexes if rows[index][field] == value]
    return value, _tick_range(rows, matching, field + '_tick')


def _metrics(rows, start_index, start_tick):
    indexes = list(range(start_index, len(rows)))
    if not indexes:
        raise ValueError('no post-event samples')
    min_v, min_v_ticks = _metric(rows, indexes, 'min_v', min)
    max_v, max_v_ticks = _metric(rows, indexes, 'max_v', max)
    peak_a, peak_a_ticks = _metric(rows, indexes, 'peak_a', max)
    return dict(start_tick=start_tick, min_v=min_v, min_v_ticks=min_v_ticks,
                max_v=max_v, max_v_ticks=max_v_ticks,
                peak_a=peak_a, peak_a_ticks=peak_a_ticks)


def _first_fault(rows):
    row = next((row for row in rows if row['fault'] != 0), None)
    if row is None:
        return None
    return dict(tick=int(row['tick']), code=int(row['fault']))


def _first_falling(rows, field, start_index):
    previous = rows[start_index - 1][field] if start_index else 0
    for index in range(start_index, len(rows)):
        if previous != 0 and rows[index][field] == 0:
            return index
        previous = rows[index][field]
    return None


def _release_metrics(rows, ticks, case, disturbance_tick, restore_tick):
    _integer(case['relay_release_ticks'], 'relay_release_ticks')
    if any(field not in row for row in rows for field in ('relay', 'contact', 'peak_a_tick')):
        raise ValueError('release columns')
    restore_index = bisect_left(ticks, restore_tick)
    if (restore_index == 0 or ticks[restore_index - 1] != restore_tick - 1 or
            _integer(rows[restore_index]['window_n'], 'window_n') != 1):
        raise ValueError('restore isolation')
    command_index = _first_falling(rows, 'relay', bisect_right(ticks, disturbance_tick))
    open_index = None if command_index is None else _first_falling(rows, 'contact', command_index)
    if rows[restore_index]['contact'] == 0:
        overlap = 0
    else:
        restore_open_index = _first_falling(rows, 'contact', restore_index + 1)
        overlap = None if restore_open_index is None else int(rows[restore_open_index]['tick'] - restore_tick)
    restore_peak, restore_ticks = _metric(rows, list(range(restore_index, len(rows))), 'peak_a', max)
    cycle = {}
    if 'recovery_end_tick' in case:
        last_tick = _integer(case['recovery_end_tick'], 'recovery_end_tick')
        last_index = bisect_left(ticks, last_tick)
        if last_tick < restore_tick or last_index == len(ticks) or ticks[last_index] != last_tick:
            raise ValueError('recovery window must end on a producer sample')
        value, positions = _metric(rows, range(restore_index, last_index + 1), 'peak_a', max)
        cycle = dict(cycle_peak_a=value, cycle_peak_tick=positions[0])
    return dict(
        **cycle,
        command_tick=None if command_index is None else int(rows[command_index]['tick']),
        open_tick=None if open_index is None else int(rows[open_index]['tick']),
        overlap_ticks=overlap,
        restore_peak_a=restore_peak,
        restore_peak_tick=restore_ticks[0],
        restore_peak_ticks=restore_ticks,
    )


def _last_pw_on_edge(rows, disturbance_index):
    previous = 0
    edge = None
    for row in rows[:disturbance_index + 1]:
        if row['pw'] == 1 and previous != 1:
            edge = row
        previous = row['pw']
    return edge


def _context(row):
    return {key: int(row[key]) for key in ('state', 'fault', 'enable', 'contact', 'relay')
            if key in row}


def joint_metrics(rows, case):
    """Measure post-disturbance and post-restoration behavior without limits.

    The top-level extrema exclude the disturbance sample. Tick intervals are
    inclusive. Exact locations are used when the producer supplies them.
    """
    ticks = _validate(rows, case)
    disturbance_tick = int(case['disturbance_tick'])
    restore_tick = int(case['restore_tick'])
    post = _metrics(rows, bisect_right(ticks, disturbance_tick), disturbance_tick + 1)
    recovery = _metrics(rows, bisect_right(ticks, restore_tick), restore_tick + 1)
    disturbance_index = bisect_left(ticks, disturbance_tick)
    restore_index = bisect_left(ticks, restore_tick)
    initial = _last_pw_on_edge(rows, disturbance_index)
    # Each change of state, gate, contact or fault closes a producer window.
    peak_index = bisect_right(ticks, post['peak_a_ticks'][0]) - 1
    if 'peak_a_tick' in rows[0]:
        post['peak_context'] = _context(rows[peak_index])
    post['restore_context'] = _context(rows[restore_index])
    if 'peak_a_tick' in rows[0]:
        post['peak_after_restore_ticks'] = post['peak_a_ticks'][0] - restore_tick
    if rows[restore_index]['state'] == 6:
        run_index = restore_index
    else:
        run_index = next((index for index in range(restore_index + 1, len(rows))
                          if rows[index]['state'] == 6), None)
    return dict(
        **post,
        recovery=recovery,
        initial_bus=None if initial is None else dict(tick=int(initial['tick']), v=initial['vbus_v']),
        first_fault=_first_fault(rows),
        run_return=None if run_index is None else dict(
            tick=int(rows[run_index]['tick']), delay_ticks=int(rows[run_index]['tick'] - restore_tick)),
        **({"release": _release_metrics(rows, ticks, case, disturbance_tick, restore_tick)}
           if 'relay_release_ticks' in case else {}),
    )
