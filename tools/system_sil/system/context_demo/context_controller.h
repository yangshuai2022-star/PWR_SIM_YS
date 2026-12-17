#ifndef CONTEXT_DEMO_CONTEXT_CONTROLLER_H
#define CONTEXT_DEMO_CONTEXT_CONTROLLER_H

#include <stdint.h>

typedef enum {
    MODE_STOP = 2,
    MODE_PRECHARGE = 9,
    MODE_PFC_START = 17,
    MODE_DAB_START = 31,
    MODE_ACTIVE = 44,
    MODE_FAULT = 91
} PowerMode;

typedef struct PowerNode {
    PowerMode mode;
    unsigned step;
    int fault;
    int precharge;
    int latched;
    int request;
    int reset;
    uint64_t now_us;
    uint64_t entered_us;
    uint16_t target_code;
} PowerNode;

extern PowerNode g_power_node;

void FirmwareStart(PowerNode *node);
void FirmwareReceive(PowerNode *node, int request, int reset, uint64_t now_us);

#endif
