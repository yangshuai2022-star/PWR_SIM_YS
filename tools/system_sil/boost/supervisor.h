#ifndef SUPERVISOR_H
#define SUPERVISOR_H
void Power_Init(void);
void Power_Trip(void);
void Power_Task(int request,int reset,int fault);
int Power_State(void);
int Power_Enabled(void);
int Power_Latched(void);
#endif
