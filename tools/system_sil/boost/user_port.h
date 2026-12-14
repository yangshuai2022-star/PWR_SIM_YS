#ifndef SIM_YS_USER_PORT_H
#define SIM_YS_USER_PORT_H
#include <stdint.h>
/* Adapter provides these functions. User logic owns its state, latch and
 * restart policy. The bridge never writes the application state number. */
typedef struct {
    uint64_t ns;
    double current_a, switch_v;
    int run, reset, trip_pin;
} UserInputs;
typedef struct {
    int state, permit, latched;
} UserStatus;
void user_init(void);
void user_task(const UserInputs *in);
void user_trip(double time_s);
UserStatus user_read(void);
#endif
