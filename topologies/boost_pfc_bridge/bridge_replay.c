#include "bridge_plant.h"

#include <errno.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

enum { PULSES=5 };
typedef struct { double time; int on; } Edge;

static double next_sample(unsigned sample)
{
    const unsigned coarse_before = 100175, fine_count = 62500;
    if (sample < coarse_before) {
        return sample*1e-6;
    }
    if (sample < coarse_before+fine_count) {
        return coarse_before*1e-6+(sample-coarse_before)*2e-9;
    }
    return 100300e-6 + (sample-coarse_before-fine_count)*1e-6;
}

static int read_edge(FILE *file, double min_time, double duration, int previous, Edge *edge)
{
    char line[256], extra;
    if (!fgets(line,sizeof(line),file)) {
        *edge=(Edge){INFINITY,previous};
        return !ferror(file);
    }
    if (sscanf(line,"%lf,%d %c",&edge->time,&edge->on,&extra)!=2 ||
        !isfinite(edge->time) || edge->time<=min_time || edge->time>duration ||
        (edge->on!=0 && edge->on!=1) || (previous>=0 && previous==edge->on)) {
        fputs("Invalid or nonalternating gate edge\n",stderr);
        return 0;
    }
    return 1;
}

static int read_seed(FILE *file, BoostPlant *plant, double *filtered, double stop)
{
    double values[10];
    for (unsigned i=0; i<sizeof(values)/sizeof(values[0]); ++i) {
        if (fscanf(file,"%lf",&values[i])!=1 || !isfinite(values[i])) return 0;
    }
    int channel, exact;
    if (fscanf(file,"%d%d",&channel,&exact)!=2 || (channel!=0 && channel!=1) ||
        (exact!=0 && exact!=1) || values[0]<0.0 || values[0]>=stop ||
        values[9]<0.0 || values[9]>1.0) return 0;
    const BoostObservation obs={.il=values[1],.bus=values[2],.vac=values[3],
        .rect=values[4],.drain=values[5],.icoss=values[6]};
    plant->time=values[0];
    plant->channel_on=channel;
    if (exact) {
        plant->state[BOOST_IL]=obs.il;
        plant->state[BOOST_BUS]=obs.bus;
        plant->state[BOOST_RECT_CAP]=values[7];
        plant->state[BOOST_DRAIN_CAP]=values[8];
    } else {
        boost_seed_from_observation(plant,&obs);
    }
    *filtered=values[9];
    return 1;
}

static void wave_sample(FILE *wave, const BoostPlant *plant, const BoostObservation *obs,
                        int logic, double filtered)
{
    fprintf(wave,"%.17g,%.17g,%.17g,%.17g,%.17g,%.17g,%d,%.17g,%.17g,%.17g,%.17g,%.17g,%d,%.17g,%u,%.17g\n",
            plant->time, obs->vac, obs->rect, obs->bus, obs->il_sense, obs->drain, logic, obs->icoss,
            obs->iac, obs->il, obs->ipre, filtered, plant->channel_on, obs->load_w, obs->diodes, obs->drain_slope);
}

static int replay(FILE *wave, FILE *events, FILE *grid, FILE *gate_file, FILE *seed, FILE *channel_file,
                  int pulsed, double tolerance, double stop)
{
    const double tau = 20e-9;
    Edge edges[2*PULSES];
    for (unsigned pulse=0; pulse<PULSES; ++pulse) {
        double t = 100.1763e-3 + pulse*25e-6;
        edges[2*pulse] = (Edge){t,1};
        edges[2*pulse+1] = (Edge){t+1.2e-6,0};
    }
    unsigned idx=0, sample=0;
    Edge edge = pulsed ? edges[0] : (Edge){INFINITY,0};
    BoostPlant plant;
    boost_init(&plant,tolerance);
    double gate_value_at_start=0.0, channel_time=INFINITY;
    int logic=0;
    if (seed && !read_seed(seed,&plant,&gate_value_at_start,stop)) {
        fputs("Invalid replay checkpoint\n",stderr);
        return 0;
    }
    double gate_start=plant.time;
    if (gate_file) {
        Edge initial;
        char header[64];
        if (!fgets(header,sizeof(header),gate_file) ||
            strncmp(header,"time_s,logic_gate",17) ||
            !read_edge(gate_file,-INFINITY,stop,-1,&initial) ||
            initial.time!=gate_start || (!seed && initial.on!=0) ||
            !read_edge(gate_file,initial.time,stop,initial.on,&edge)) {
            fputs("Gate CSV requires time_s,logic_gate and a matching initial state\n",stderr);
            return 0;
        }
        logic=initial.on;
        if (plant.channel_on!=logic) {
            channel_time=fmax(gate_start,gate_start + tau*log((gate_value_at_start-logic)/(0.5-logic)));
        }
    }
    Edge channel_edge;
    if (channel_file) {
        Edge initial;
        char header[64];
        if (!fgets(header,sizeof(header),channel_file) ||
            strncmp(header,"time_s,channel",14) ||
            !read_edge(channel_file,-INFINITY,stop,-1,&initial) ||
            initial.time!=gate_start || initial.on!=plant.channel_on ||
            !read_edge(channel_file,initial.time,stop,initial.on,&channel_edge)) {
            fputs("Channel events do not match the checkpoint\n",stderr);
            return 0;
        }
        channel_time=channel_edge.time;
    }
    fputs("time_s,vac_v,rect_v,bus_v,il_a,vds_v,logic_gate,icoss_a,iin_a,inductor_state_a,precharge_a,gate_filtered,channel,load_w,diode_mask,vds_slope_v_s\n",wave);
    fputs("time_s,event,before,after,window_s,vds_before_v,vds_after_v,icoss_before_a,icoss_after_a\n",events);
    clock_t began=clock();
    double output=gate_start;
    if (grid && (fscanf(grid,"%lf",&output)!=1 || output!=gate_start)) {
        fputs("Sample grid must start at the initial time\n",stderr);
        return 0;
    }
    while (1) {
        double logic_time=edge.time;
        double load_corner=plant.time<0.02475 ? 0.02475 : INFINITY;
        double target=fmin(fmin(output,load_corner),fmin(logic_time,channel_time));
        double max_step=((pulsed && plant.time>=100170e-6) || (gate_file && (gate_start>0.0 || logic_time-plant.time<10e-6))) ? 100e-9 : 1e-6;
        if (!boost_advance(&plant,target,max_step,events)) {
            fprintf(stderr,"Cannot advance at %.15g s towards %.15g s\n",plant.time,target);
            return 0;
        }
        double filtered=logic+(gate_value_at_start-logic)*exp(-(target-gate_start)/tau);
        if (target==logic_time) {
            int previous=logic;
            logic=edge.on;
            if (gate_file) {
                if (!read_edge(gate_file,target,stop,logic,&edge)) {
                    return 0;
                }
            } else {
                ++idx;
                edge=idx<2*PULSES ? edges[idx] : (Edge){INFINITY,logic};
            }
            gate_start=target;
            gate_value_at_start=filtered;
            if (!channel_file) {
                channel_time=plant.channel_on==logic ? INFINITY :
                    target + tau*log((filtered-logic)/(0.5-logic));
            }
            fprintf(events,"%.17g,logic,%d,%d,0,,,,\n",target,previous,logic);
        }
        const int switched=target==channel_time;
        if (switched) {
            int previous=plant.channel_on;
            BoostObservation left, right;
            boost_observe(&plant,&left);
            if (channel_file) wave_sample(wave,&plant,&left,logic,filtered);
            plant.channel_on=channel_file ? channel_edge.on : logic;
            boost_observe(&plant,&right);
            if (channel_file) wave_sample(wave,&plant,&right,logic,filtered);
            plant.increment=fmin(plant.increment,2e-10);
            if (channel_file) {
                if (!read_edge(channel_file,target,stop,plant.channel_on,&channel_edge)) return 0;
                channel_time=channel_edge.time;
            } else {
                channel_time=INFINITY;
            }
            fprintf(events,"%.17g,channel,%d,%d,0,%.17g,%.17g,%.17g,%.17g\n",
                    target,previous,plant.channel_on,left.drain,right.drain,left.icoss,right.icoss);
            if (left.diodes!=right.diodes) {
                fprintf(events,"%.17g,diodes,%u,%u,0,,,,\n",target,left.diodes,right.diodes);
            }
        }
        if (target==output) {
            if (!channel_file || !switched) {
                BoostObservation obs;
                boost_observe(&plant,&obs);
                wave_sample(wave,&plant,&obs,logic,filtered);
            }
            ++sample;
            if (target==stop) {
                break;
            }
            if (!grid) {
                output=fmin(stop,next_sample(sample));
            } else if (fscanf(grid,"%lf",&output)!=1 || !isfinite(output) ||
                       output<=target || output>stop) {
                fputs("Sample grid must be strictly increasing through stop time\n",stderr);
                return 0;
            }
        }
    }
    fprintf(stderr,"%u samples, %lu accepted and %lu rejected steps, %.3f CPU seconds\n",
            sample,plant.accepted,plant.rejected,(double)(clock()-began)/CLOCKS_PER_SEC);
    return !ferror(wave) && !ferror(events);
}

int main(int argc, char **argv)
{
    if (argc<4 || argc>9) {
        fputs("usage: bridge_replay passive|pulsed|GATE.csv WAVE.csv EVENTS.csv [tolerance_scale [GRID.txt [stop_s [CHECKPOINT.txt [CHANNEL.csv]]]]]\n",stderr);
        return 2;
    }
    char *tail=NULL;
    errno=0;
    double tolerance=argc>=5 ? strtod(argv[4],&tail) : 1.0;
    if (errno || (tail && (*tail || tail==argv[4])) || !isfinite(tolerance) || tolerance<0.001 || tolerance>100.0) {
        fputs("Tolerance scale must be in [0.001,100]\n",stderr);
        return 2;
    }
    if (!strcmp(argv[2],argv[3]) || !strcmp(argv[1],argv[2]) || !strcmp(argv[1],argv[3]) ||
        (argc>=6 && (!strcmp(argv[5],argv[2]) || !strcmp(argv[5],argv[3]))) ||
        (argc>=8 && (!strcmp(argv[7],argv[2]) || !strcmp(argv[7],argv[3]))) ||
        (argc>=9 && (!strcmp(argv[8],argv[2]) || !strcmp(argv[8],argv[3])))) {
        fputs("Use distinct input, waveform and event files\n",stderr);
        return 2;
    }
    FILE *wave=fopen(argv[2],"w"), *events=fopen(argv[3],"w");
    FILE *grid=argc>=6 ? fopen(argv[5],"r") : NULL;
    if (argc>=6 && !grid) {
        perror(argv[5]);
    }
    const int synthetic=strcmp(argv[1],"pulsed")==0;
    const int custom=!synthetic && strcmp(argv[1],"passive")!=0;
    FILE *gate_file=custom ? fopen(argv[1],"r") : NULL;
    if (custom && !gate_file) {
        perror(argv[1]);
    }
    tail=NULL;
    errno=0;
    FILE *seed=argc>=8 ? fopen(argv[7],"r") : NULL;
    FILE *channel_file=argc>=9 ? fopen(argv[8],"r") : NULL;
    if (argc>=8 && !seed) perror(argv[7]);
    if (argc>=9 && !channel_file) perror(argv[8]);
    const double stop=argc>=7 ? strtod(argv[6],&tail) : 0.101;
    int valid=!errno && (!tail || (*tail=='\0' && tail!=argv[6])) &&
              isfinite(stop) && stop>0.0 && stop<=0.8;
    if (!valid) {
        fputs("Stop time must be in (0,0.8] seconds\n",stderr);
    }
    int ok=wave && events && (argc<6 || grid) && (!custom || gate_file) &&
        (argc<8 || (custom && seed)) && (argc<9 || channel_file) && valid &&
        replay(wave,events,grid,gate_file,seed,channel_file,synthetic,tolerance,stop);
    if (seed) fclose(seed);
    if (channel_file) fclose(channel_file);
    if (grid) {
        fclose(grid);
    }
    if (gate_file) {
        fclose(gate_file);
    }
    if (wave) {
        if (fclose(wave)) {
            ok=0;
        }
    } else {
        perror(argv[2]);
    }
    if (events) {
        if (fclose(events)) {
            ok=0;
        }
    } else {
        perror(argv[3]);
    }
    return !ok;
}
