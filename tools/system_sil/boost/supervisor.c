/* Example application. No includes from the simulator. */
#include "supervisor.h"

enum { OFF=0, RUN=1, FAULT=2 };
static int state, latch;
void Power_Init(void) { state=OFF; latch=0; }
void Power_Trip(void) { latch=1; }
void Power_Task(int request,int reset,int fault)
{
    if (reset && !fault) latch=0;
    state=latch ? FAULT : (request ? RUN : OFF);
}
int Power_State(void) { return state; }
int Power_Enabled(void) { return state==RUN && !latch; }
int Power_Latched(void) { return latch; }
