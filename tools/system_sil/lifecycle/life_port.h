#ifndef SIL_LIFE_PORT_H
#define SIL_LIFE_PORT_H
#include <stdint.h>

typedef struct {
    uint64_t ns;
    double bus_v,current_a,output_v;
    int request,pin;
} LifeInput;
typedef struct {
    int system,stage,fault;
    int feed,permit,latched;
    unsigned on_ns;
    double reference_v;
} LifeOutput;

void life_init(void);
void life_supervise(const LifeInput *in);
void life_control(const LifeInput *in);
void life_trip(double time_s,int reason);
LifeOutput life_read(void);
#endif
