#include <stdint.h>
extern uint16_t ReadBusADC(void);
extern void PwmInhibit(void);
extern void PwmApply(uint16_t command);
extern void Interrupt_register(int channel, void (*handler)(void));

typedef enum { IDLE=3, FILL=7, RAMP=11, ACTIVE=18, BLOCKED=50 } Mode;
static Mode mode;
static uint16_t demand;
static int fault_latched;

static void DriverTrip(void)
{
#if !MASK_IRQ
    fault_latched = 1;
    PwmInhibit();
#endif
}

static void Loop50k(void)
{
    if (fault_latched || mode != ACTIVE) {
        PwmInhibit();
        return;
    }
    PwmApply(demand);
}

static void Supervisor(void)
{
    const uint16_t bus = ReadBusADC();
    if (fault_latched) {
        mode = BLOCKED;
        return;
    }
    switch (mode) {
    case IDLE: mode = FILL; break;
    case FILL:
        if (bus >= READY_CODE) mode = RAMP;
        break;
    case RAMP:
        if (demand >= 500u) mode = ACTIVE;
        break;
    default: break;
    }
}

void BoardBoot(void)
{
    mode = IDLE;
    Interrupt_register(3, DriverTrip);
    Interrupt_register(5, Loop50k);
    Interrupt_register(6, Supervisor);
}
