"""Project-independent selection and transactional gcov bank."""
import shutil
from pathlib import Path
from coverage_core import coverage


def missing(data):
    keys=set()
    for name,unit in data.items():
        old=len(keys)
        for gap in unit['gaps']:
            for side in ('true','false'):
                for index in gap['not_covered_'+side]:
                    keys.add(f"{name}:{gap['line']}:{index}:{side}")
        n,total=unit['conditions']
        if len(keys)-old!=total-n:
            raise ValueError('ambiguous or incomplete gcov keys '+name)
    return keys


def gain(before,after):
    if before.keys()!=after.keys():
        raise ValueError('source drift')
    for f in before:
        for k in ('conditions','lines','branches'):
            a,b=before[f][k],after[f][k]
            if a[1]!=b[1] or b[0]<a[0]:
                raise ValueError('coverage drift '+f)
    a,b=missing(before),missing(after)
    if b-a:
        raise ValueError('lost condition')
    return sorted(a-b)


def choose(pool,remaining):
    scores={k:len(remaining & v['targets']) for k,v in pool.items()}
    return max((k for k in scores if scores[k]),key=lambda k:scores[k],default=None)


class Bank:
    def __init__(self,base,root,profile):
        self.base=Path(base).resolve()
        self.root=root.resolve()
        self.profile=profile
        self.current=self.root/'current'
        self.pending=self.root/'pending'
        self.current.mkdir(parents=True)
        for f in self.base.glob('*.gcda'):
            shutil.copy2(f,self.current)
        for f in self.base.glob('*.gcno'):
            shutil.copy2(f,self.current)
        self.data=coverage(self.current,profile)

    def trial(self,run):
        if self.pending.exists():
            shutil.rmtree(self.pending)
        shutil.copytree(self.current,self.pending)
        env=dict(GCOV_PREFIX=str(self.pending),GCOV_PREFIX_STRIP=str(len(self.base.parts)-1))
        result=run(env)
        data=coverage(self.pending,self.profile)
        return result,data,gain(self.data,data)

    def accept(self,data):
        shutil.rmtree(self.current)
        self.pending.rename(self.current)
        self.data=data
