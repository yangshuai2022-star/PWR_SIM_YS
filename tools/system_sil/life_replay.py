"""Independent state replay from actual PWM edges, loads, feed and ZCD records."""
from functools import lru_cache
from heapq import merge
from run_life import read,expand
import numpy as np
from scipy.linalg import expm


@lru_cache(maxsize=4096)
def transition(dt,feed,load,mode):
    g=(0.,1/22,4.)[feed]
    a=np.zeros((4,4))
    a[0]=[-(g+1/220)/.001,-int(mode==1)/.001,0,48*g/.001]
    if mode:
        a[1]=[int(mode==1)/220e-6,-.08/220e-6,-1/220e-6,0]
    a[2]=[0,1/470e-6,-1/(470e-6*load),0]
    return expm(dt*1e-9*a)


def edges(out):
    for start,stop in expand(out):
        yield start,1,None
        yield stop,2,None


def verify(out,p):
    x=np.array([0.,0.,0.,1.])
    prev=0
    mode=feed=n=0
    load=6
    peak=0
    worst=np.zeros(3)
    records=((r['ns'],0,r) for r in read(out))
    for t,kind,row in merge(records,edges(out),key=lambda z:z[0]):
        if t!=prev:
            x=transition(t-prev,feed,load,mode)@x
            prev=t
            peak=max(x[1],peak)
            if x[1]<-1e-6 or x[1]>p['oc_a']+1e-6:
                raise ValueError(('missed current boundary',t,x))
        if kind:
            mode=kind
            continue
        n+=1
        worst=np.maximum(worst,np.abs(x[:3]-[row['bus_v'],row['current_a'],row['output_v']]))
        feed=int(row['feed'])
        load=row['load_ohm']
        if row['event']=='zcd':
            if abs(x[1])>1e-6:
                raise ValueError('invalid ZCD')
            mode=0
            x[1]=0
        if row['event']=='oc' and abs(x[1]-p['oc_a'])>1e-6:
            raise ValueError('invalid OC')
    if not np.all(worst<=1e-6):
        raise ValueError(('state replay',worst))
    return dict(records=n,max_bus_v=worst[0],max_current_a=worst[1],max_output_v=worst[2],peak_a=peak)
