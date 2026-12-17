"""Compare a trusted R12 LI executable with the new one, including sparse extrema."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

project=Path(__file__).resolve().parents[2]/'user_config/projects/li_1k6_tppfc'
sys.path.insert(0,str(project))
from system_test import encode, expand


def main():
    cli=argparse.ArgumentParser()
    cli.add_argument('old',type=Path)
    cli.add_argument('new',type=Path)
    cli.add_argument('--long',action='store_true')
    args=cli.parse_args()
    cases=json.loads((project/'lifecycle.json').read_text())
    cases.update(json.loads((project/'system_cases.json').read_text()))
    env=dict(os.environ,LI_AUDIT_STOP='1',LI_OBSERVE='1',LI_EXTREMA='1')
    env.pop('LI_SYSTEM_TRACE',None)
    env.pop('LI_SNAPSHOT',None)
    for key,raw in cases.items():
        c=expand(raw)
        if c['duration_ms']>10000 and not args.long:
            continue
        data=encode(c).encode()
        a,b=[subprocess.check_output([exe.resolve()],input=data,env=env)
             for exe in (args.old,args.new)]
        if a!=b:
            raise RuntimeError('output mismatch '+key)
        print(key,c['duration_ms'],hashlib.sha256(a).hexdigest(),flush=True)


if __name__=='__main__':
    main()
