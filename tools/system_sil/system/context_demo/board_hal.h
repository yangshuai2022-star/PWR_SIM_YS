#ifndef CONTEXT_DEMO_BOARD_HAL_H
#define CONTEXT_DEMO_BOARD_HAL_H

#include <stdint.h>

struct PowerNode;
typedef void (*BoardCallback)(struct PowerNode *node);

uint16_t BoardReadBusCode(void);
uint16_t BoardReadOutputCode(void);
void BoardWritePfcWatts(uint16_t watts);
void BoardWriteShiftQ15(uint16_t shift_q15);
void BoardSetPfcGate(int level);
void BoardSetDabGate(int level);
void BoardBlockGates(void);
void BoardRegister(unsigned channel, BoardCallback callback);

#endif
