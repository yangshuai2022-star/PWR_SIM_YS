#ifndef EXAMPLE_SUPERVISOR_H
#define EXAMPLE_SUPERVISOR_H
#include <stdint.h>
void App_Init(void);
void System_Task(uint64_t ns,int request,int pin,double bus);
void Power_Loop(uint64_t ns,double bus,double current,double output);
void Fault_Trip(double time_s,int reason);
int System_State(void);
int Stage_State(void);
int Fault_State(void);
int Feed(void);
int Enable(void);
int Latch(void);
unsigned Pulse(void);
double Reference(void);
#endif
