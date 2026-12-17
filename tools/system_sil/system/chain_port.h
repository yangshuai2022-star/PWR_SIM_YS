#ifndef SIL_CHAIN_PORT_H
#define SIL_CHAIN_PORT_H
#include <stdint.h>
typedef struct {
    uint64_t ns;
    double vac_rms, bus_v, output_v;
    int pin;
} ChainInput;
typedef struct {
    int system,stage,fault,feed,pfc_enable,dab_enable,latched;
    double pfc_w,shift,reference_v,ctrl_i,ctrl_aux;
} ChainOutput;
void chain_init(void);
void chain_trip(uint64_t ns);
void chain_receive(uint64_t ns,int request,int reset);
void chain_supervise(const ChainInput *in);
void chain_pfc(const ChainInput *in);
void chain_dab(const ChainInput *in);
ChainOutput chain_read(void);
#endif
