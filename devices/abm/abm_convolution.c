#include "sim_ys/sim_ys_abm_convolution.h"

#include <math.h>

static const double TWO_PI = 6.283185307179586476925286766559;

static int valid_kernel(const SimAbmConvKernel *kernel)
{
    return kernel != NULL && kernel->impulse != NULL && kernel->lag_intervals > 0u &&
           isfinite(kernel->support_s) && kernel->support_s > 0.0;
}

SimAbmStatus SIM_YS_CALL sim_abm_conv_kernel_init(
    SimAbmConvKernel *kernel, const SimAbmFreqTable *table, const SimAbmConvConfig *config,
    double *impulse_samples, size_t impulse_capacity)
{
    if (kernel == NULL || table == NULL || config == NULL || impulse_samples == NULL ||
        config->frequency_intervals == 0u || config->lag_intervals == 0u ||
        impulse_capacity <= config->lag_intervals ||
        !isfinite(config->f_min_hz) || !isfinite(config->f_max_hz) ||
        config->f_min_hz < 0.0 || config->f_max_hz <= config->f_min_hz ||
        !isfinite(config->support_s) || config->support_s <= 0.0) {
        return SIM_ABM_INVALID;
    }
    SimAbmFreqTable checked_table;
    SimAbmStatus status = sim_abm_freq_configure(&checked_table, table->points, table->count,
                                                 table->format, table->delay_s);
    if (status != SIM_ABM_OK) return status;
    if (config->f_min_hz < table->points[0].frequency_hz ||
        config->f_max_hz > table->points[table->count - 1u].frequency_hz) {
        return SIM_ABM_DOMAIN;
    }

    const double df = (config->f_max_hz - config->f_min_hz) /
                      (double)config->frequency_intervals;
    const double dt = config->support_s / (double)config->lag_intervals;
    if (df <= 0.0 || dt <= 0.0 || !isfinite(config->f_max_hz * config->support_s) ||
        config->f_min_hz + 0.5 * df <= config->f_min_hz ||
        config->f_max_hz - 0.5 * df >= config->f_max_hz) {
        return SIM_ABM_RANGE;
    }

    for (size_t k = 0; k <= config->lag_intervals; ++k) {
        impulse_samples[k] = 0.0;
    }
    /* Hermitian extension gives 2 * Re(H(f) exp(j*2*pi*f*t)) for f > 0. */
    for (size_t j = 0; j < config->frequency_intervals; ++j) {
        double frequency = config->f_min_hz + ((double)j + 0.5) * df;
        SimAbmComplex response;
        status = sim_abm_freq_eval(&checked_table, frequency, &response);
        if (status != SIM_ABM_OK) return status;
        const double real = 2.0 * (df * response.real);
        const double imag = 2.0 * (df * response.imag);
        if (!isfinite(real) || !isfinite(imag)) return SIM_ABM_RANGE;
        for (size_t k = 0; k <= config->lag_intervals; ++k) {
            double lag = k == config->lag_intervals ? config->support_s : (double)k * dt;
            double angle = TWO_PI * remainder(frequency * lag, 1.0);
            impulse_samples[k] += real * cos(angle) - imag * sin(angle);
        }
    }
    for (size_t k = 0; k <= config->lag_intervals; ++k) {
        if (!isfinite(impulse_samples[k])) return SIM_ABM_RANGE;
    }
    *kernel = (SimAbmConvKernel){impulse_samples, config->support_s, config->lag_intervals};
    return SIM_ABM_OK;
}

SimAbmStatus SIM_YS_CALL sim_abm_conv_history_init(
    SimAbmConvHistory *history, const SimAbmConvKernel *kernel, SimAbmConvSample *sample_buffer,
    size_t sample_capacity, double time_s, double input, double prehistory)
{
    if (history == NULL || !valid_kernel(kernel) || sample_buffer == NULL ||
        sample_capacity < 2u || !isfinite(time_s) || !isfinite(input) || !isfinite(prehistory)) {
        return SIM_ABM_INVALID;
    }
    sample_buffer[0] = (SimAbmConvSample){time_s, input};
    *history = (SimAbmConvHistory){kernel, sample_buffer, sample_capacity, 0u, 1u,
                                  time_s, prehistory};
    return SIM_ABM_OK;
}

static int valid_history(const SimAbmConvHistory *history)
{
    return history != NULL && valid_kernel(history->kernel) && history->samples != NULL &&
           history->capacity >= 2u && history->first < history->capacity &&
           history->count > 0u && history->count <= history->capacity;
}

static size_t sample_index(const SimAbmConvHistory *history, size_t offset)
{
    const size_t until_wrap = history->capacity - history->first;
    return offset < until_wrap ? history->first + offset : offset - until_wrap;
}

static const SimAbmConvSample *sample_at(const SimAbmConvHistory *history, size_t offset)
{
    return &history->samples[sample_index(history, offset)];
}

SimAbmStatus SIM_YS_CALL sim_abm_conv_accept(
    SimAbmConvHistory *history, double time_s, double input)
{
    if (!valid_history(history) || !isfinite(time_s) || !isfinite(input)) {
        return SIM_ABM_INVALID;
    }
    double age = time_s - sample_at(history, history->count - 1u)->time_s;
    if (!isfinite(age)) return SIM_ABM_RANGE;
    if (age <= 0.0) return SIM_ABM_DOMAIN;

    size_t drop = 0u;
    while (drop + 1u < history->count &&
           time_s - sample_at(history, drop + 1u)->time_s >= history->kernel->support_s) {
        ++drop;
    }
    if (history->count - drop >= history->capacity) return SIM_ABM_RANGE;
    history->first = sample_index(history, drop);
    history->count -= drop;
    history->samples[sample_index(history, history->count)] = (SimAbmConvSample){time_s, input};
    ++history->count;
    return SIM_ABM_OK;
}

typedef struct {
    size_t cell;
    double lag;
    double cell_width;
    double output;
    double slope;
} ConvIntegral;

static double interpolate(double a, double b, double fraction)
{
    return (1.0 - fraction) * a + fraction * b;
}

static void integrate_segment(const SimAbmConvKernel *kernel, ConvIntegral *integral,
                              double oldest_lag, double newest_input, double oldest_input,
                              int is_trial)
{
    const double start_lag = integral->lag;
    const double stop_lag = fmin(oldest_lag, kernel->support_s);
    const double input_width = oldest_lag - start_lag;
    while (integral->lag < stop_lag) {
        const size_t cell = integral->cell;
        double cell_start = (double)cell * integral->cell_width;
        double cell_end = cell + 1u == kernel->lag_intervals
            ? kernel->support_s : (double)(cell + 1u) * integral->cell_width;
        double lag_a = integral->lag;
        double lag_b = fmin(cell_end, stop_lag);
        double kernel_width = cell_end - cell_start;
        double h_a = interpolate(kernel->impulse[cell], kernel->impulse[cell + 1u],
                                 (lag_a - cell_start) / kernel_width);
        double h_b = interpolate(kernel->impulse[cell], kernel->impulse[cell + 1u],
                                 (lag_b - cell_start) / kernel_width);
        double frac_a = (lag_a - start_lag) / input_width;
        double frac_b = (lag_b - start_lag) / input_width;
        double u_a = interpolate(newest_input, oldest_input, frac_a);
        double u_b = interpolate(newest_input, oldest_input, frac_b);
        /* Both factors are linear between the merged lag and history knots. */
        double sixth = (lag_b - lag_a) / 6.0;
        double left = sixth * h_a;
        double right = sixth * h_b;
        double weight_a = 2.0 * left + right;
        double weight_b = left + 2.0 * right;
        integral->output += weight_a * u_a + weight_b * u_b;
        if (is_trial) {
            integral->slope += weight_a * (1.0 - frac_a) + weight_b * (1.0 - frac_b);
        }
        integral->lag = lag_b;
        if (lag_b == cell_end) ++integral->cell;
    }
}

SimAbmStatus SIM_YS_CALL sim_abm_conv_eval(
    const SimAbmConvHistory *history, double time_s, double trial_input,
    double *output, double *slope)
{
    if (!valid_history(history) || !isfinite(time_s) || !isfinite(trial_input) || output == NULL) {
        return SIM_ABM_INVALID;
    }
    const SimAbmConvKernel *kernel = history->kernel;
    size_t sample_offset = history->count - 1u;
    const SimAbmConvSample *newest = sample_at(history, sample_offset);
    double age = time_s - newest->time_s;
    if (!isfinite(age)) return SIM_ABM_RANGE;
    if (age < 0.0) return SIM_ABM_DOMAIN;

    ConvIntegral integral = {.cell_width = kernel->support_s / (double)kernel->lag_intervals};
    if (age > 0.0) {
        integrate_segment(kernel, &integral, age, trial_input, newest->input, 1);
    }
    while (sample_offset > 0u && integral.lag < kernel->support_s) {
        const SimAbmConvSample *older = sample_at(history, --sample_offset);
        age = time_s - older->time_s;
        if (!isfinite(age)) return SIM_ABM_RANGE;
        integrate_segment(kernel, &integral, age, newest->input, older->input, 0);
        newest = older;
    }
    if (integral.lag < kernel->support_s) {
        if (newest->time_s != history->initial_time_s) return SIM_ABM_RANGE;
        integrate_segment(kernel, &integral, kernel->support_s,
                          history->prehistory, history->prehistory, 0);
    }
    if (!isfinite(integral.output) || !isfinite(integral.slope)) return SIM_ABM_RANGE;
    *output = integral.output;
    if (slope != NULL) *slope = integral.slope;
    return SIM_ABM_OK;
}

int SIM_YS_CALL sim_abm_conv_source_eval(
    void *ctx, double time_s, const double *inputs, size_t count,
    double *value, double *partials)
{
    return count == 1u && inputs != NULL &&
           sim_abm_conv_eval(ctx, time_s, inputs[0], value, partials) == SIM_ABM_OK;
}
