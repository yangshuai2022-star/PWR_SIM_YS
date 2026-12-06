#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "sim_ys/sim_ys_wfs.h"
#include "controller.h"
#include "events.h"
#include "plant.h"

typedef struct {
    const char *name, *unit;
} Probe;

static const Probe probes[] = {
    {"vac","V"}, {"isrc","A"}, {"il","A"}, {"vout","V"}, {"cs","V"}, {"fb","V"},
    {"vcomp","V"}, {"vc","V"}, {"ramp","V"}, {"sw","V"}, {"duty","1"},
    {"m1","1"}, {"m2","1"}, {"heavy_load","1"}, {"fault","1"}, {"preset","1"},
    {"drain","1"}, {"enhance","1"}, {"vcc","V"}
};
enum { probe_count = sizeof probes / sizeof probes[0] };

static int capture(WfsWriter *w,int axis,const int *ids,double t,const double *v)
{
    if (!wfs_writer_append_time(w,axis,t)) return 0;
    for (int i=0;i<probe_count;i++)
        if (!isfinite(v[i]) || !wfs_writer_append_f64(w,ids[i],v[i])) return 0;
    return 1;
}

static int write_gate(WfsWriter *w,int axis,int id,double t,int value)
{
    return wfs_writer_append_time(w,axis,t) && wfs_writer_append_u8(w,id,(uint8_t)value);
}
int main(int argc,char **argv)
{
    const int raw=(argc==6 && strcmp(argv[4],"--raw-rows")==0);
    if (argc!=4 && !raw) {fprintf(stderr,"usage: run output.wfs duration_s step_ns [--raw-rows BINARY]\n"); return 2;}
    const double duration=strtod(argv[2],NULL), dt=strtod(argv[3],NULL)*1e-9;
    if (!(isfinite(duration) && duration>0 && duration<=10 && dt>=1e-9 && dt<=500e-9)) return 2;
    const long long steps=llround(duration/dt);
    FILE *rows=raw?fopen(argv[5],"wb"):NULL;
    if (raw && !rows) { perror(argv[5]); return 2; }
    int stride=(int)llround(10e-6/dt);
    UccPlant p={0}; UccCtrl c={0}; UccEvents e={0};
    double fb=0,last_rise=-1,last_fall=-1,duty=0;
    int prev_gate=0;
    unsigned long edges=0;
    const double windows[][2]={{.78,.82},{.94,.98}};
    struct Window { double length,vsum,vsq,isq,pin,high,ilpeak,energy_out; } stats[2]={{0},{0}};
    const double rlo=11350, rhi=1.8e6;
    const double fb_alpha=-expm1(-dt/((rhi*rlo/(rhi+rlo))*100e-12));
    WfsWriter *w=wfs_writer_create("UCC28180 continuous behavioral reconstruction",3);
    if (!w) return 2;
    int ax=wfs_writer_add_axis(w,110000), gx=wfs_writer_add_axis(w,150000),ids[probe_count];
    if (ax<0 || gx<0) return 2;
    for (int i=0;i<probe_count;i++) {
        WfsChannelDesc d={probes[i].name,probes[i].name,probes[i].unit,"PFC",i>=13,0,WFS_F64};
        if((ids[i]=wfs_writer_add_channel(w,ax,&d))<0) return 2;
    }
    WfsChannelDesc gd={"q1_gate","Q1 applied switch state","logic","PWM",1,1,WFS_U8};
    int gid=wfs_writer_add_channel(w,gx,&gd);
    if (gid<0 || !write_gate(w,gx,gid,0,0)) return 2;
    const char *overview[]={"vout","il","vac","duty","heavy_load"};
    const char *gateplot[]={"q1_gate"}, *cmp[]={"ramp","vc"}, *ilplot[]={"il"}, *swplot[]={"sw"};
    WfsPageDesc op={.title="Startup and load",.columns=1,.pane_count=5};
    for (size_t i=0;i<5;i++) { op.pane_signals[i]=&overview[i]; op.pane_signal_counts[i]=1; }
    WfsPageDesc dp={.title="Switching near AC crest",.columns=1,.has_bounds=1,.start_s=.725,.stop_s=.72506,
        .pane_count=4,.pane_signals={cmp,gateplot,swplot,ilplot},.pane_signal_counts={2,1,1,1}};
    if (!wfs_writer_add_page(w,&op) || (duration>.72506 && !wfs_writer_add_page(w,&dp))) return 2;
    for (long long k=0;k<=steps;k++) {
        const double t=(double)k*dt;
        const double vcc=(k>=llround(.1/dt))?20.:0.;
        int zoom=(t>=.72494 && t<=.72508) || (t>=.90494 && t<=.90508)
                  || (t>=.101 && t<.10115);
        const int overview_due=(k%stride==0 || k==steps || zoom);
        if (raw || overview_due) {
            double v[]={p.vac,p.isrc,p.il,p.vout,p.cs,fb,c.vcomp,c.vc,e.ramp,p.sw,duty,c.m1,c.m2,
                k==0?1:p.load_on,e.fault,e.preset,e.drain,e.enhance,vcc};
            if (raw && (fwrite(&t,sizeof(t),1,rows)!=1 || fwrite(v,sizeof(*v),probe_count,rows)!=probe_count)) {
                perror("raw waveform"); return 3;
            }
            int valid=!overview_due || capture(w,ax,ids,t,v);
            if(!valid) {fprintf(stderr,"invalid trace at %.12g\n",t); return 3;}
        }
        if (k==steps) break;
        const double end=(double)(k+1)*dt;
        ucc_events_step(&e,t,end-t,vcc,fb,p.cs,c.vc,ucc_ramp_slope(&c),ucc_ramp_peak(&c));
        if (e.gate_edge_overflow) { fprintf(stderr,"too many gate edges at %.12g\n",t); return 3; }
        double cursor=t;
        for (int j=0;j<e.gate_edges;j++) {
            const double edge=e.gate_edges_s[j];
            if (edge>cursor && !ucc_plant_step(&p,cursor,edge-cursor,prev_gate)) {
                fprintf(stderr,"plant failed before gate edge at %.12g\n",edge); return 3;
            }
            prev_gate=!prev_gate;
            if (prev_gate) {
                if(last_rise>=0 && last_fall>last_rise) duty=(last_fall-last_rise)/(edge-last_rise);
                last_rise=edge;
            } else last_fall=edge;
            if (!write_gate(w,gx,gid,edge,prev_gate)) return 2;
            edges++;
            cursor=edge;
        }
        if (prev_gate!=e.gate) return 3;
        if (end>cursor && !ucc_plant_step(&p,cursor,end-cursor,e.gate)) {
            fprintf(stderr,"plant failed t=%.12g\n",t); return 3;
        }
        if (t>=.78 && t<.98) {
            int j=(t<.82)?0:1;
            if (t>=windows[j][0] && t<windows[j][1]) {
                struct Window *b=&stats[j];
                b->length+=dt; b->vsum+=p.vout*dt; b->vsq+=p.vac*p.vac*dt;
                b->isq+=p.isrc*p.isrc*dt; b->pin+=p.vac*p.isrc*dt; b->high+=e.gate_high_s;
                b->ilpeak=fmax(b->ilpeak,p.il); b->energy_out+=p.vout*p.vout*(.001+p.load_on/100.001)*dt;
            }
        }
        fb += fb_alpha*(p.fb-fb);
        ucc_ctrl_step(&c,dt,fb,p.cs,e.enhance,e.drain,e.fault,e.preset);
    }
    if(!write_gate(w,gx,gid,steps*dt,e.gate) || !wfs_writer_finish(w,argv[1])) return 4;
    wfs_writer_destroy(w);
    if (raw && fclose(rows)!=0) { perror("raw waveform"); return 4; }
    printf("duration_s=%.12g dt_ns=%.8g coupled_steps=%lld q1_edges=%lu end_vout=%.9g end_il=%.9g\n",
           steps*dt,dt*1e9,steps,edges,p.vout,p.il);
    for (int j=0;j<2;j++) {
        const struct Window *b=&stats[j];
        if (b->length>0)
            printf("window_ms=%.0f..%.0f mean_vout=%.8f ilpeak=%.8f duty=%.8f PF=%.8f Pin=%.8f Pload=%.8f\n",
                windows[j][0]*1e3,windows[j][1]*1e3,b->vsum/b->length,b->ilpeak,b->high/b->length,
                b->pin/sqrt(b->vsq*b->isq),b->pin/b->length,b->energy_out/b->length);
    }
    SimStats ss;
    memset(&ss, 0, sizeof(ss));
    if (p.solver != NULL) {
        sim_ys_solver_stats(p.solver, &ss);
    }
    printf("TR-BDF2 accepted=%llu error_rejects=%llu newton_rejects=%llu event_rejects=%llu min_step_s=%.8g max_step_s=%.8g\n",
           (unsigned long long)ss.accepted_steps,(unsigned long long)ss.rejected_error,
           (unsigned long long)ss.rejected_newton,(unsigned long long)ss.rejected_event,ss.min_step_used,ss.max_step_used);
    ucc_plant_destroy(&p);
    return 0;
}
