/* Example B2 External Controller Plugin for PWR_SIM_YS (--ctrl-plugin).
   Compiles standalone without private core/ solver headers.

   ABI reference, build commands, netlist attachment and failure modes:
   examples/sil_plugin/README.md.

   mna_netlist_runner fills SimAdcFrame like this (see README section 2):
     values[0] = physical ADC reading (Vout for user_config/template_mna)
     values[1] = soft-start reference (not an ADC channel)
   The 2P2Z coefficients below are tuned for Ts = 10 us (100 kHz). */

#include "sim_ys/sim_controller_abi.h"

#include <stddef.h>

typedef struct {
    double vout;
    double vref;
    double d1;
    double d2;
    double y_prev;
    int sat_prev;
} PluginPiState;

static PluginPiState g_pi;

static int plugin_init(void *ctrl_ctx, const SimControllerTiming *timing)
{
    (void)ctrl_ctx;
    (void)timing;
    g_pi.vout = 0.0;
    g_pi.vref = 0.0;
    g_pi.d1 = 0.0;
    g_pi.d2 = 0.0;
    g_pi.y_prev = 0.0;
    g_pi.sat_prev = 0;
    return 1;
}

static void plugin_reset(void *ctrl_ctx)
{
    (void)ctrl_ctx;
    g_pi.d1 = 0.0;
    g_pi.d2 = 0.0;
    g_pi.y_prev = 0.0;
    g_pi.sat_prev = 0;
}

static void plugin_on_adc_sample(void *ctrl_ctx, const SimAdcFrame *adc)
{
    (void)ctrl_ctx;
    /* Template mapping: values[0] = Vout, values[1] = Vref. */
    if (adc != NULL && adc->channel_count >= 2u) {
        g_pi.vout = adc->values[0];
        g_pi.vref = adc->values[1];
    }
}

static void plugin_on_fast_isr(void *ctrl_ctx, double time_s, SimActuationFrame *out)
{
    (void)ctrl_ctx;
    (void)time_s;
    /* 100 kHz Tustin 2P2Z compensator matching baseline Buck VMC */
    const double b0 = 9.292158683e-2;
    const double b1 = -1.650579357e-1;
    const double b2 = 7.315602006e-2;
    const double a1 = -1.182626938;
    const double a2 = 1.826269380e-1;
    const double u_min = 0.02;
    const double u_max = 0.90;

    double err = g_pi.vref - g_pi.vout;
    double y_raw = b0 * err + g_pi.d1;
    double next_d1 = b1 * err - a1 * y_raw + g_pi.d2;
    double next_d2 = b2 * err - a2 * y_raw;

    int sat = 0;
    int freeze = 0;
    double y_out = y_raw;
    if (y_out > u_max) {
        y_out = u_max;
        sat = 1;
        if (g_pi.sat_prev && y_raw >= g_pi.y_prev) {
            freeze = 1;
        }
    } else if (y_out < u_min) {
        y_out = u_min;
        sat = 1;
        if (g_pi.sat_prev && y_raw <= g_pi.y_prev) {
            freeze = 1;
        }
    }
    if (!freeze) {
        g_pi.d1 = next_d1;
        g_pi.d2 = next_d2;
        g_pi.y_prev = y_raw;
    }
    g_pi.sat_prev = sat;

    if (out != NULL) {
        out->pwm_count = 1u;
        out->duty[0] = y_out;
        out->gate_enable[0] = 1u;
    }
}

static const SimControllerVTable g_vt = {
    SIM_CONTROLLER_ABI_VERSION,
    "sample_buck_vmc_2p2z_plugin",
    plugin_init,
    plugin_on_adc_sample,
    plugin_on_fast_isr,
    NULL,
    NULL,
    plugin_reset
};

SIM_YS_PLUGIN_API const SimControllerVTable * SIM_YS_CALL sim_ys_controller_vtable(void)
{
    return &g_vt;
}
