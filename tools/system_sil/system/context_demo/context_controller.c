#include "context_controller.h"
#include "board_hal.h"

PowerNode g_power_node;

static void set_mode(PowerNode *node, PowerMode mode)
{
    node->mode = mode;
    node->entered_us = node->now_us;
}

static void TripTask(PowerNode *node)
{
#ifndef OMIT_CONTEXT_TRIP
    node->fault = 1;
    node->latched = 1;
    node->precharge = 0;
    node->step = 0;
    BoardBlockGates();
    set_mode(node, MODE_FAULT);
#else
    (void)node;
#endif
}

static void StateTask(PowerNode *node)
{
    const uint16_t bus = BoardReadBusCode();
    const uint16_t output = BoardReadOutputCode();
    if (node->latched != 0) {
        BoardBlockGates();
        if ((node->request == 0) && (node->reset != 0)) {
            node->fault = 0;
            node->latched = 0;
            set_mode(node, MODE_STOP);
        }
        return;
    }
    if ((node->request == 0) && (node->mode != MODE_STOP)) {
        node->precharge = 0;
        node->step = 0;
        BoardBlockGates();
        set_mode(node, MODE_STOP);
        return;
    }
    switch (node->mode) {
    case MODE_STOP:
        if (node->request != 0) {
            node->precharge = 1;
            set_mode(node, MODE_PRECHARGE);
        }
        break;
    case MODE_PRECHARGE:
        if (bus >= 2200u) {
            node->step = 1;
            BoardSetPfcGate(1);
            set_mode(node, MODE_PFC_START);
        }
        break;
    case MODE_PFC_START:
        if (bus >= 3110u) {
            node->step = 2;
            BoardSetDabGate(1);
            set_mode(node, MODE_DAB_START);
        }
        break;
    case MODE_DAB_START:
        if (output >= 3050u) {
            node->step = 3;
            set_mode(node, MODE_ACTIVE);
        }
        break;
    default:
        break;
    }
}

static void PfcTask(PowerNode *node)
{
    const uint16_t bus = BoardReadBusCode();
    int watts = 0;
    if ((node->mode == MODE_PFC_START) || (node->mode == MODE_DAB_START) ||
        (node->mode == MODE_ACTIVE)) {
        const int error = 3277 - (int)bus;
        watts = 1160 + error;
        if (watts < 0) {
            watts = 0;
        } else if (watts > 5000) {
            watts = 5000;
        }
    }
    BoardWritePfcWatts((uint16_t)watts);
}

static void DabTask(PowerNode *node)
{
    const uint16_t output = BoardReadOutputCode();
    int shift = 0;
    if ((node->mode == MODE_DAB_START) || (node->mode == MODE_ACTIVE)) {
        const int error = (int)node->target_code - (int)output;
        shift = 1900 + error;
        if (shift < 0) {
            shift = 0;
        } else if (shift > 8000) {
            shift = 8000;
        }
    }
    BoardWriteShiftQ15((uint16_t)shift);
}

void FirmwareStart(PowerNode *node)
{
    node->mode = MODE_STOP;
    node->step = 0u;
    node->fault = 0;
    node->precharge = 0;
    node->latched = 0;
    node->request = 0;
    node->reset = 0;
    node->now_us = 0u;
    node->entered_us = 0u;
    node->target_code = 3072u;
    BoardBlockGates();
    BoardRegister(3u, StateTask);
    BoardRegister(5u, PfcTask);
    BoardRegister(6u, DabTask);
    BoardRegister(9u, TripTask);
#ifdef DUPLICATE_CONTEXT_CALLBACK
    BoardRegister(9u, TripTask);
#endif
}

void FirmwareReceive(PowerNode *node, int request, int reset, uint64_t now_us)
{
    node->request = request;
    node->reset = reset;
    node->now_us = now_us;
}
