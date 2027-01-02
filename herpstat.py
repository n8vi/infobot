"""Read-only Herpstat RAWSTATUS replies."""
from http.client import HTTPException
from math import isfinite

HELP = 'herpstat (herp/fable): enabled outputs. Add status for controller health or 1-6 for output details.'


def outputs(data):
    system = data.get('system')
    count = system.get('numberofoutputs') if isinstance(system, dict) else None
    if type(count) is not int or not 1 <= count <= 6:
        raise ValueError('Invalid Herpstat output count')
    rows = []
    for i in range(1, count + 1):
        row = data.get(f'output{i}')
        if not isinstance(row, dict) or not isinstance(row.get('outputmode'), str) or not row['outputmode']:
            raise ValueError(f'Invalid Herpstat output {i}')
        rows.append(row)
    return rows


def value(row, key):
    n = row.get(key)
    return f'{n:g}' if type(n) in (int, float) and isfinite(n) else '?'


def fault(row):
    code = row.get('errorcode')
    if code == 0:
        return ''
    if code is None:
        return 'Error status unknown'
    return f"Error {code}: {row.get('errorcodedescription') or 'Unknown'}"


def reading(row, detail=False):
    mode = row['outputmode']
    power = value(row, 'poweroutput')
    if mode == 'Disabled':
        return ''
    if mode.startswith('Lighting'):
        state = {'0': 'OFF', '?': '?'}.get(power, 'ON')
        return f'{state} Power {power}%' if detail else state
    temp = value(row, 'probereadingTEMP')
    target = value(row, 'currentsetting')
    if not detail:
        return f'{temp}/{target}F ({power}%)'
    text = (f"{temp}F Target {target}F Power {power}% Min {value(row, 'probereadingTEMPMIN')} "
            f"Max {value(row, 'probereadingTEMPMAX')}")
    if row.get('enablehighlowalarm') == 1:
        text += f" Alarm {value(row, 'lowalarm')}-{value(row, 'highalarm')}F"
    return text


def render(data, arg=''):
    rows = outputs(data)
    enabled = []
    errors = []
    for i, row in enumerate(rows, 1):
        name = row.get('outputnickname') or f'Output {i}'
        mode = row['outputmode']
        error = fault(row)
        if arg == str(i):
            health = error or ('OK' if mode != 'Disabled' else '')
            return ' '.join(filter(None, [f'{name}:', mode, reading(row, True), health]))
        if mode != 'Disabled':
            enabled.append(f'{name} {reading(row)}')
        if error and (arg == 'status' or mode != 'Disabled'):
            errors.append(f'{name} {error}')
    if arg == 'status':
        system = data['system']
        relay = system.get('safetyrelay') or '?'
        if relay == 'OFF (Normal Operation)':
            relay = 'normal'
        parts = [f"{system.get('nickname') or 'Herpstat'} FW {system.get('firmware', '?')}",
                 f'{len(enabled)}/{len(rows)} enabled', f'Relay {relay}',
                 f"{value(system, 'powerresets')} power resets"]
    elif arg:
        return f'Herpstat: choose output 1-{len(rows)}.'
    else:
        parts = enabled or ['No enabled outputs']
    return ' | '.join(errors + parts if errors else parts + ['No errors'])


def reply(args, sources, url):
    arg = ' '.join(args).lower()
    if arg not in ('', 'status', '1', '2', '3', '4', '5', '6'):
        return HELP
    try:
        return render(sources.get('Herpstat', url, ttl=0), arg)
    except TimeoutError:
        return 'Herpstat unavailable: Connection timed out'
    except (OSError, HTTPException, ValueError, OverflowError):
        return 'Herpstat unavailable: Connection failed or invalid response'
