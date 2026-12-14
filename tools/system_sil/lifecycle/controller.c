/* Host application example. No simulator dependency. */
#include "controller.h"
#include <math.h>
enum { OFF,PRECHARGE,READY,START,RUN,FAULT,RECOVER,STOPPING };
enum { BLOCK,SOFT,REGULATE };
enum { HEALTHY,TRIPPED,WAIT_CLEAR };
static int sys,stage,fault,feed,latch;
static uint64_t entered;
static unsigned pulse;
static double ref,integral;

static void block(void)
{
    pulse=0;
    ref=integral=0;
    stage=BLOCK;
}
static void change(int state,uint64_t ns)
{
    entered=ns;
    sys=state;
}
void App_Init(void)
{
    change(OFF,0);
    feed=latch=fault=0;
    block();
}
void Fault_Trip(double time_s,int reason)
{
    (void)time_s;
    (void)reason;
    fault=TRIPPED;
    latch=1;
    block();
}
void System_Task(uint64_t ns,int request,int pin,double bus)
{
    if (latch) {
        feed=0;
        if (sys!=FAULT || fault==TRIPPED) {
            change(FAULT,ns);
            fault=WAIT_CLEAR;
        }
        if (pin) entered=ns;
        if (!pin && ns-entered>=50000000) {
            latch=0;
            fault=HEALTHY;
            change(RECOVER,ns);
        }
        return;
    }
    if (!request && sys!=OFF && sys!=STOPPING) {
        block();
        feed=0;
        change(STOPPING,ns);
        return;
    }
    switch (sys) {
    case OFF:
        if (request) { feed=1; change(PRECHARGE,ns); }
        break;
    case PRECHARGE:
        if (bus>=42) { feed=2; change(READY,ns); }
        break;
    case READY:
        if (ns-entered>=2000000 && bus>=46) {
            change(START,ns);
            stage=SOFT;
        }
        break;
    case START:
        if (stage==REGULATE) change(RUN,ns);
        break;
    case RECOVER:
        if (ns-entered>=10000000) { feed=1; change(PRECHARGE,ns); }
        break;
    case STOPPING:
        if (ns-entered>=3000000) change(OFF,ns);
        break;
    default:
        break;
    }
}
void Power_Loop(uint64_t ns,double bus,double current,double output)
{
    if (!Enable() || bus<1) { pulse=0; return; }
    if (stage==SOFT) {
        ref=fmin(12,12.0*(ns-entered)/50000000.0);
        if (ref>=12 && fabs(output-12)<0.1) stage=REGULATE;
    }
    double error=ref-output;
    integral=fmax(-2,fmin(2,integral+0.012*error));
    double valley=ref/6.0-ref*(1-ref/bus)*1e-5/220e-6;
    double drive=ref+0.08*ref/6.0+integral+0.8*error-1.2*(current-valley);
    pulse=(unsigned)lround(fmin(0.65,fmax(0,drive/bus))*4000.0)*5;
}
int System_State(void) { return sys; }
int Stage_State(void) { return stage; }
int Fault_State(void) { return fault; }
int Feed(void) { return feed; }
int Enable(void) { return !latch && (sys==START || sys==RUN); }
int Latch(void) { return latch; }
unsigned Pulse(void) { return pulse; }
double Reference(void) { return ref; }
