"""Build an offline time-aligned scope and observed state graphs."""
import csv
import json
from pathlib import Path
from statistics import median
import sys
from run_life import read


def pack(folder):
    result=json.loads((folder/'result.json').read_text(encoding='utf-8'))
    fields='ns bus_v current_a output_v reference_v system stage fault permit latched pin on_ns'.split()
    result['wave']=[[round(r[k],7) for k in fields] for r in read(folder)]
    result['pwm']=[[r['start_ns'],r['on_ns'],r['count']] for r in read(folder,'pwm.csv')]
    result['events']=[r for r in read(folder) if r['event'] not in ('system','control','end')]
    if 'timing_ms' in result:
        result['median']={k:median(v) for k,v in result['timing_ms'].items()}
    return result


def render(folder,other=None,audit=None):
    cases=[pack(folder)]
    if other:
        cases.append(pack(other))
    suite=None
    if audit:
        with (audit/'phase.csv').open() as f:
            phases=list(csv.DictReader(f))
        suite=json.loads((audit/'ten_seconds.json').read_text(encoding='utf-8'))
        suite['phases']=len(phases)
        suite['median']={k:median(v) for k,v in suite['timing_ms'].items()}
    info=json.dumps(dict(cases=cases,suite=suite),ensure_ascii=False,separators=(',',':'),allow_nan=False)
    template=Path(__file__).with_name('life.html.in').read_text(encoding='utf-8')
    (folder/'SIM_YS_R18_4.html').write_text(template.replace('/*PAYLOAD*/',info.replace('<','\\u003c')),encoding='utf-8')


if __name__=='__main__':
    render(*(Path(x) for x in sys.argv[1:]))
