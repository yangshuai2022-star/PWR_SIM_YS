/* Host application. All application time is in microseconds. */
#include "app.h"
#include <math.h>
#ifndef WATCHDOG_US
#define WATCHDOG_US 20000
#endif
enum { OFF=0, PRECHARGE=10, BUS_RAMP=20, SOFT_START=30, RUN=40, FAULT=90 };
PowerStatus power;
static uint64_t rx_time,start;
static int cmd,clear_request,received;
static double integral;
static void off(void)
{
    power=(PowerStatus){0};
#ifndef OMIT_INTEGRAL_RESET
    integral=0;
#endif
    power.ctrl_i=integral;
}
void Boot(void)
{
    off();
    cmd=clear_request=received=0;
    rx_time=start=0;
}
static void latch(int reason)
{
    if (power.lock) return;
    off();
    power.lock=1;
    power.state=FAULT;
    power.reason=reason;
}
void FaultISR(void)
{
#ifndef OMIT_TRIP
    latch(1);
#endif
}
void FrameRx(int enable,int reset,uint64_t time_us)
{
    cmd=enable;
    clear_request=reset;
    received=1;
    rx_time=time_us;
}
void StateTask(uint64_t time_us,double vac,double bus,double output,int pin)
{
    int fresh=received && time_us-rx_time<WATCHDOG_US;
    if (pin) latch(1);
    if (cmd && !fresh) latch(2);
    if (power.lock) {
        if (!cmd && clear_request && !pin && fresh) off();
        return;
    }
    if (!cmd) { off(); return; }
    if (vac<170 || (power.dab && bus<320)) { latch(3); return; }
    switch (power.state) {
    case OFF:
        power.state=PRECHARGE;
        power.precharge=1;
        break;
    case PRECHARGE:
        if (bus>=270) {
            power.precharge=0;
            power.state=BUS_RAMP;
            power.step=1;
            power.pfc=1;
        }
        break;
    case BUS_RAMP:
        if (bus>=385) {
            power.state=SOFT_START;
            power.step=2;
            power.dab=1;
            start=time_us;
        }
        break;
    case SOFT_START:
        if (power.target>=48 && fabs(output-48)<0.5) {
            power.state=RUN;
            power.step=3;
        }
        break;
    default: break;
    }
}
void PFC_ISR(double bus,double output)
{
    double input=8*bus/9*power.phase*(1-power.phase)*output+55*(400-bus);
    power.input_w=power.pfc ? fmin(2000,fmax(0,input)) : 0;
}
void DAB_ISR(double bus,double output,uint64_t time_us)
{
    if (!power.dab || bus<1) { power.phase=0; return; }
    power.target=48*fmin(1,(time_us-start)/50000.0);
    double error=power.target-output;
    integral=fmax(0,fmin(36,integral+0.018*error));
    power.ctrl_i=integral;
    double i=fmax(0,fmin(36,integral+1.4*error));
    power.phase=0.5*(1-sqrt(fmax(0,1-4*i*9/(8*bus))));
}
