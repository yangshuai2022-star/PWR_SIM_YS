#ifndef DEMO_APP_H
#define DEMO_APP_H
#include <stdint.h>
typedef struct {
    int state,step,reason,precharge,pfc,dab,lock;
    double input_w,phase,target,ctrl_i;
} PowerStatus;
extern PowerStatus power;
void Boot(void);
void FaultISR(void);
void FrameRx(int enable,int reset,uint64_t time_us);
void StateTask(uint64_t time_us,double vac,double bus,double output,int pin);
void PFC_ISR(double bus,double output);
void DAB_ISR(double bus,double output,uint64_t time_us);
#endif
