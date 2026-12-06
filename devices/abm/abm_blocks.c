#include "sim_ys/sim_ys_abm.h"

#include <math.h>
#include <string.h>

#define ABM_PI 3.1415926535897932384626433832795
#define ABM_DB_TO_LOG (0.05 * 2.3025850929940456840)

static SimAbmStatus store_value_slope(double value, double derivative,
                                     double *output, double *slope)
{
    if (!isfinite(value) || (slope && !isfinite(derivative))) {
        return SIM_ABM_RANGE;
    }
    *output = value;
    if (slope) {
        *slope = derivative;
    }
    return SIM_ABM_OK;
}

SimAbmStatus SIM_YS_CALL sim_abm_basic(SimAbmBasicOp op, double a, double b,
                                     double *output, double *partial_a, double *partial_b)
{
    double value;
    double da = 0.0;
    double db = 0.0;

    if (!output || !isfinite(a) || (op != SIM_ABM_CONST && !isfinite(b))) {
        return SIM_ABM_INVALID;
    }
    switch (op) {
    case SIM_ABM_CONST:
        value = a;
        break;
    case SIM_ABM_SUM:
        value = a + b;
        da = 1.0;
        db = 1.0;
        break;
    case SIM_ABM_MULT:
        value = a * b;
        da = b;
        db = a;
        break;
    case SIM_ABM_GAIN:
        value = a * b;
        da = b;
        break;
    case SIM_ABM_DIFF:
        value = a - b;
        da = 1.0;
        db = -1.0;
        break;
    default:
        return SIM_ABM_INVALID;
    }
    if (!isfinite(value)) {
        return SIM_ABM_RANGE;
    }
    *output = value;
    if (partial_a) {
        *partial_a = da;
    }
    if (partial_b) {
        *partial_b = db;
    }
    return SIM_ABM_OK;
}

static SimAbmStatus power_value(SimAbmMathOp op, double input, double exponent,
                                double *output, double *slope)
{
    const int signed_power = op == SIM_ABM_MATH_PWRS;
    const double magnitude = fabs(input);
    double value;
    double derivative = 0.0;

    if (!isfinite(exponent)) {
        return SIM_ABM_INVALID;
    }
    if (magnitude == 0.0) {
        if (exponent < 0.0 || (slope && exponent < 1.0
            && (exponent > 0.0 || signed_power))) {
            return SIM_ABM_DOMAIN;
        }
        value = (!signed_power && exponent == 0.0) ? 1.0 : 0.0;
        derivative = (signed_power && exponent == 1.0) ? 1.0 : 0.0;
    } else {
        value = pow(magnitude, exponent);
        if (slope && exponent != 0.0) {
            derivative = exponent * pow(magnitude, exponent - 1.0);
        }
        if (input < 0.0) {
            if (signed_power) {
                value = -value;
            } else {
                derivative = -derivative;
            }
        }
    }
    return store_value_slope(value, derivative, output, slope);
}

SimAbmStatus SIM_YS_CALL sim_abm_math(SimAbmMathOp op, double input, double exponent,
                                    double *output, double *slope)
{
    double value;
    double derivative;

    if (!output || !isfinite(input)) {
        return SIM_ABM_INVALID;
    }
    switch (op) {
    case SIM_ABM_MATH_ABS:
        value = fabs(input);
        derivative = (double)((input > 0.0) - (input < 0.0));
        break;
    case SIM_ABM_MATH_SQRT:
        if (input < 0.0 || (input == 0.0 && slope)) {
            return SIM_ABM_DOMAIN;
        }
        value = sqrt(input);
        derivative = slope ? 0.5 / value : 0.0;
        break;
    case SIM_ABM_MATH_PWR:
    case SIM_ABM_MATH_PWRS:
        return power_value(op, input, exponent, output, slope);
    case SIM_ABM_MATH_LOG:
    case SIM_ABM_MATH_LOG10:
        if (input <= 0.0) {
            return SIM_ABM_DOMAIN;
        }
        if (op == SIM_ABM_MATH_LOG) {
            value = log(input);
            derivative = 1.0 / input;
        } else {
            value = log10(input);
            derivative = 0.43429448190325182765 / input;
        }
        break;
    case SIM_ABM_MATH_EXP:
        value = exp(input);
        derivative = value;
        break;
    case SIM_ABM_MATH_SIN:
        value = sin(input);
        derivative = cos(input);
        break;
    case SIM_ABM_MATH_COS:
        value = cos(input);
        derivative = -sin(input);
        break;
    case SIM_ABM_MATH_TAN:
        value = tan(input);
        derivative = 1.0 + value * value;
        break;
    case SIM_ABM_MATH_ATAN:
        value = atan(input);
        derivative = 1.0 / (1.0 + input * input);
        break;
    default:
        return SIM_ABM_INVALID;
    }
    return store_value_slope(value, derivative, output, slope);
}

static int valid_limits(double input, double gain, double low, double high, const double *output)
{
    return output && isfinite(input) && isfinite(gain) && isfinite(low)
        && isfinite(high) && low <= high;
}

SimAbmStatus SIM_YS_CALL sim_abm_limit(double input, double gain, double low, double high,
                                     double *output, double *slope)
{
    double signal;
    double value;
    double derivative = 0.0;

    if (!valid_limits(input, gain, low, high, output)) {
        return SIM_ABM_INVALID;
    }
    signal = gain * input;
    if (signal <= low) {
        value = low;
    } else if (signal >= high) {
        value = high;
    } else {
        value = signal;
        derivative = gain;
    }
    return store_value_slope(value, derivative, output, slope);
}

SimAbmStatus SIM_YS_CALL sim_abm_soft_limit(double input, double gain, double low, double high,
                                          double *output, double *slope)
{
    double center;
    double half_span;
    double z;
    double limited;

    if (!valid_limits(input, gain, low, high, output)) {
        return SIM_ABM_INVALID;
    }
    if (low == high) {
        return store_value_slope(low, 0.0, output, slope);
    }
    center = 0.5 * low + 0.5 * high;
    half_span = 0.5 * high - 0.5 * low;
    if (half_span == 0.0) {
        return SIM_ABM_RANGE;
    }
    z = fma(gain, input, -center) / half_span;
    limited = tanh(z);
    return store_value_slope(fma(half_span, limited, center),
                             gain * (1.0 - limited * limited), output, slope);
}

SimAbmStatus SIM_YS_CALL sim_abm_table_configure(SimAbmTable *table,
                                                const SimAbmPoint *points, size_t count)
{
    size_t i;

    if (!table || !points || count == 0U) {
        return SIM_ABM_INVALID;
    }
    for (i = 0U; i < count; ++i) {
        if (!isfinite(points[i].x) || !isfinite(points[i].y)
            || (i > 0U && points[i - 1U].x >= points[i].x)) {
            return SIM_ABM_INVALID;
        }
    }
    table->points = points;
    table->count = count;
    return SIM_ABM_OK;
}

SimAbmStatus SIM_YS_CALL sim_abm_table_eval(const SimAbmTable *table, double input,
                                         double *output, double *slope)
{
    size_t left = 0U;
    size_t right;
    const SimAbmPoint *points;
    double width;
    double fraction;
    double derivative = 0.0;

    if (!table || !table->points || !table->count || !output || !isfinite(input)) {
        return SIM_ABM_INVALID;
    }
    points = table->points;
    right = table->count - 1U;
    if (input < points[left].x) {
        return store_value_slope(points[left].y, 0.0, output, slope);
    }
    if (input >= points[right].x) {
        return store_value_slope(points[right].y, 0.0, output, slope);
    }
    while (right - left > 1U) {
        const size_t middle = left + (right - left) / 2U;
        if (input < points[middle].x) {
            right = middle;
        } else {
            left = middle;
        }
    }
    width = points[right].x - points[left].x;
    if (isfinite(width)) {
        fraction = (input - points[left].x) / width;
        if (slope) {
            const double delta = points[right].y - points[left].y;
            derivative = isfinite(delta) ? delta / width
                : points[right].y / width - points[left].y / width;
        }
    } else {
        width = 0.5 * points[right].x - 0.5 * points[left].x;
        fraction = (0.5 * input - 0.5 * points[left].x) / width;
        if (slope) {
            derivative = (0.5 * points[right].y - 0.5 * points[left].y) / width;
        }
    }
    return store_value_slope((1.0 - fraction) * points[left].y + fraction * points[right].y,
                             derivative, output, slope);
}

static void frequency_polar(SimAbmFreqFormat format, const SimAbmFreqPoint *point,
                            double *log_magnitude, double *phase_rad)
{
    if (format == SIM_ABM_FREQ_REAL_IMAG) {
        const double magnitude = hypot(point->first, point->second);
        *log_magnitude = magnitude == 0.0 ? -INFINITY : log(magnitude);
        *phase_rad = atan2(point->second, point->first);
    } else {
        *log_magnitude = (format == SIM_ABM_FREQ_DB_DEG || format == SIM_ABM_FREQ_DB_RAD)
            ? ABM_DB_TO_LOG * point->first
            : (point->first == 0.0 ? -INFINITY : log(point->first));
        *phase_rad = (format == SIM_ABM_FREQ_DB_DEG || format == SIM_ABM_FREQ_MAG_DEG)
            ? (ABM_PI / 180.0) * point->second : point->second;
    }
}

SimAbmStatus SIM_YS_CALL sim_abm_freq_configure(SimAbmFreqTable *table,
                                               const SimAbmFreqPoint *points, size_t count,
                                               SimAbmFreqFormat format, double delay_s)
{
    size_t i;

    if (!table || !points || count == 0U || !isfinite(delay_s) || delay_s < 0.0
        || format < SIM_ABM_FREQ_DB_DEG || format > SIM_ABM_FREQ_REAL_IMAG) {
        return SIM_ABM_INVALID;
    }
    for (i = 0U; i < count; ++i) {
        double log_magnitude;
        double phase_rad;

        if (!isfinite(points[i].frequency_hz) || points[i].frequency_hz < 0.0
            || !isfinite(points[i].first) || !isfinite(points[i].second)
            || (i > 0U && points[i - 1U].frequency_hz >= points[i].frequency_hz)
            || ((format == SIM_ABM_FREQ_MAG_DEG || format == SIM_ABM_FREQ_MAG_RAD)
                && points[i].first < 0.0)) {
            return SIM_ABM_INVALID;
        }
        frequency_polar(format, &points[i], &log_magnitude, &phase_rad);
        if (!isfinite(exp(log_magnitude)) || !isfinite(phase_rad)) {
            return SIM_ABM_RANGE;
        }
    }
    table->points = points;
    table->count = count;
    table->format = format;
    table->delay_s = delay_s;
    return SIM_ABM_OK;
}

SimAbmStatus SIM_YS_CALL sim_abm_freq_eval(const SimAbmFreqTable *table,
                                         double frequency_hz, SimAbmComplex *output)
{
    const double frequency = fabs(frequency_hz);
    size_t left = 0U;
    size_t right;
    const SimAbmFreqPoint *points;
    double magnitude;
    double log_magnitude;
    double phase_rad;
    double delay_cycles;

    if (!table || !table->points || !table->count || !output || !isfinite(frequency_hz)) {
        return SIM_ABM_INVALID;
    }
    points = table->points;
    right = table->count - 1U;
    if (frequency < points[left].frequency_hz || frequency > points[right].frequency_hz) {
        output->real = 0.0;
        output->imag = 0.0;
        return SIM_ABM_OK;
    }
    while (right - left > 1U) {
        const size_t middle = left + (right - left) / 2U;
        if (frequency < points[middle].frequency_hz) {
            right = middle;
        } else {
            left = middle;
        }
    }
    if (frequency == points[right].frequency_hz) {
        left = right;
    }
    frequency_polar(table->format, &points[left], &log_magnitude, &phase_rad);
    if (frequency == points[left].frequency_hz) {
        magnitude = exp(log_magnitude);
    } else {
        const double fraction = (frequency - points[left].frequency_hz)
            / (points[right].frequency_hz - points[left].frequency_hz);
        double next_log_magnitude;
        double next_phase_rad;

        frequency_polar(table->format, &points[right], &next_log_magnitude, &next_phase_rad);
        if (isinf(log_magnitude) || isinf(next_log_magnitude)) {
            magnitude = (1.0 - fraction) * exp(log_magnitude) + fraction * exp(next_log_magnitude);
        } else {
            magnitude = exp((1.0 - fraction) * log_magnitude + fraction * next_log_magnitude);
        }
        if (table->format == SIM_ABM_FREQ_REAL_IMAG) {
            phase_rad += fraction * remainder(next_phase_rad - phase_rad, 2.0 * ABM_PI);
        } else {
            phase_rad = (1.0 - fraction) * phase_rad + fraction * next_phase_rad;
        }
    }
    delay_cycles = frequency * table->delay_s;
    if (!isfinite(delay_cycles)) {
        return SIM_ABM_RANGE;
    }
    phase_rad = remainder(phase_rad, 2.0 * ABM_PI);
    phase_rad -= 2.0 * ABM_PI * remainder(delay_cycles, 1.0);
    output->real = magnitude * cos(phase_rad);
    output->imag = copysign(1.0, frequency_hz) * magnitude * sin(phase_rad);
    return SIM_ABM_OK;
}

SimAbmStatus SIM_YS_CALL sim_abm_freq_dc_gain(const SimAbmFreqTable *table, double *gain)
{
    double log_magnitude;
    double phase_rad;

    if (!table || !table->points || !table->count || !gain) {
        return SIM_ABM_INVALID;
    }
    if (table->points[0].frequency_hz > 0.0) {
        *gain = 0.0;
        return SIM_ABM_OK;
    }
    frequency_polar(table->format, table->points, &log_magnitude, &phase_rad);
    *gain = exp(log_magnitude);
    return SIM_ABM_OK;
}

static SimAbmStatus configure_companion(SimAbmLaplace *block, const double *numerator,
                                        const double *denominator, size_t order, double rate)
{
    SimAbmLaplace config = {0};
    size_t i;

    config.order = order;
    config.rate_rad_s = rate;
    config.input_rate = rate;
    config.feedthrough = numerator[order];
    for (i = 0U; i < order; ++i) {
        config.denominator[i] = denominator[i];
        config.output_coeff[i] = fma(-config.feedthrough, denominator[i], numerator[i]);
        if (!isfinite(config.output_coeff[i]) || !isfinite(rate * denominator[i])) {
            return SIM_ABM_RANGE;
        }
    }
    memcpy(config.numerator, numerator, (order + 1U) * sizeof(numerator[0]));
    *block = config;
    return SIM_ABM_OK;
}

static double normalized_coefficient(double coefficient, double lead, double rate, int power)
{
    int coefficient_exponent;
    int lead_exponent;
    int rate_exponent;
    double coefficient_fraction;
    double lead_fraction;
    double rate_fraction;

    if (coefficient == 0.0) {
        return 0.0;
    }
    coefficient_fraction = frexp(coefficient, &coefficient_exponent);
    lead_fraction = frexp(lead, &lead_exponent);
    rate_fraction = frexp(rate, &rate_exponent);
    return scalbn((coefficient_fraction / lead_fraction) * pow(rate_fraction, (double)power),
                  coefficient_exponent - lead_exponent + power * rate_exponent);
}

static double automatic_rate(const double *denominator, size_t order)
{
    double max_log_rate = -INFINITY;
    const double lead_log = log(fabs(denominator[order]));
    size_t i;

    for (i = 0U; i < order; ++i) {
        if (denominator[i] != 0.0) {
            const double log_rate = (log(fabs(denominator[i])) - lead_log) / (double)(order - i);
            max_log_rate = fmax(max_log_rate, log_rate);
        }
    }
    return max_log_rate == -INFINITY ? 1.0 : exp(max_log_rate);
}

SimAbmStatus SIM_YS_CALL sim_abm_laplace_configure(SimAbmLaplace *block,
                                                  const double *numerator, size_t numerator_count,
                                                  const double *denominator, size_t denominator_count,
                                                  double scale_rad_s)
{
    double num[SIM_ABM_MAX_LAPLACE_ORDER + 1] = {0};
    double den[SIM_ABM_MAX_LAPLACE_ORDER];
    size_t order;
    size_t i;
    double rate;
    double lead;

    if (!block || !numerator || numerator_count == 0U || !denominator || denominator_count == 0U
        || !isfinite(scale_rad_s) || scale_rad_s < 0.0) {
        return SIM_ABM_INVALID;
    }
    while (denominator_count > 1U && denominator[denominator_count - 1U] == 0.0) {
        --denominator_count;
    }
    while (numerator_count > 1U && numerator[numerator_count - 1U] == 0.0) {
        --numerator_count;
    }
    order = denominator_count - 1U;
    if (order > SIM_ABM_MAX_LAPLACE_ORDER) {
        return SIM_ABM_RANGE;
    }
    lead = denominator[order];
    if (numerator_count > denominator_count || lead == 0.0 || !isfinite(lead)) {
        return SIM_ABM_INVALID;
    }
    for (i = 0U; i < order; ++i) {
        if (!isfinite(denominator[i])) {
            return SIM_ABM_INVALID;
        }
    }
    rate = scale_rad_s == 0.0 ? automatic_rate(denominator, order) : scale_rad_s;
    if (!isfinite(rate) || rate == 0.0) {
        return SIM_ABM_RANGE;
    }
    for (i = 0U; i < order; ++i) {
        den[i] = normalized_coefficient(denominator[i], lead, rate, (int)i - (int)order);
        if (!isfinite(den[i]) || (den[i] == 0.0 && denominator[i] != 0.0)) {
            return SIM_ABM_RANGE;
        }
    }
    for (i = 0U; i < numerator_count; ++i) {
        if (!isfinite(numerator[i])) {
            return SIM_ABM_INVALID;
        }
        num[i] = normalized_coefficient(numerator[i], lead, rate, (int)i - (int)order);
        if (!isfinite(num[i]) || (num[i] == 0.0 && numerator[i] != 0.0)) {
            return SIM_ABM_RANGE;
        }
    }
    return configure_companion(block, num, den, order, rate);
}

SimAbmStatus SIM_YS_CALL sim_abm_laplace_init_equilibrium(const SimAbmLaplace *block,
                                                         double input, double *state)
{
    double first;

    if (!block || !isfinite(input) || (block->order > 0U && !state)) {
        return SIM_ABM_INVALID;
    }
    if (block->order == 0U) {
        return SIM_ABM_OK;
    }
    if (block->denominator[0] == 0.0) {
        return SIM_ABM_SINGULAR;
    }
    first = (block->input_rate / block->rate_rad_s) * (input / block->denominator[0]);
    if (!isfinite(first)) {
        return SIM_ABM_RANGE;
    }
    memset(state, 0, block->order * sizeof(state[0]));
    state[0] = first;
    return SIM_ABM_OK;
}

void SIM_YS_CALL sim_abm_laplace_eval(const SimAbmLaplace *block, const double *state,
                                     double input, double *rhs, double *output)
{
    const size_t order = block->order;
    size_t i;

    if (rhs && order > 0U) {
        double last = block->input_rate * input;
        for (i = 0U; i < order; ++i) {
            last = fma(-block->rate_rad_s * block->denominator[i], state[i], last);
        }
        for (i = 0U; i + 1U < order; ++i) {
            rhs[i] = block->rate_rad_s * state[i + 1U];
        }
        rhs[order - 1U] = last;
    }
    if (output) {
        double value = block->feedthrough * input;
        for (i = 0U; i < order; ++i) {
            value = fma(block->output_coeff[i], state[i], value);
        }
        *output = value;
    }
}

void SIM_YS_CALL sim_abm_laplace_derivatives(const SimAbmLaplace *block, double *df_dx,
                                           double *df_du, double *dy_dx, double *dy_du)
{
    const size_t order = block->order;
    size_t i;

    if (order > 0U) {
        if (df_dx) {
            memset(df_dx, 0, order * order * sizeof(df_dx[0]));
            for (i = 0U; i + 1U < order; ++i) {
                df_dx[i * order + i + 1U] = block->rate_rad_s;
            }
            for (i = 0U; i < order; ++i) {
                df_dx[(order - 1U) * order + i] = -block->rate_rad_s * block->denominator[i];
            }
        }
        if (df_du) {
            memset(df_du, 0, order * sizeof(df_du[0]));
            df_du[order - 1U] = block->input_rate;
        }
        if (dy_dx) {
            memcpy(dy_dx, block->output_coeff, order * sizeof(dy_dx[0]));
        }
    }
    if (dy_du) {
        *dy_du = block->feedthrough;
    }
}

static SimAbmStatus set_complex(SimAbmComplex value, SimAbmComplex *output)
{
    if (!isfinite(value.real) || !isfinite(value.imag)) {
        return SIM_ABM_RANGE;
    }
    *output = value;
    return SIM_ABM_OK;
}

static SimAbmComplex polynomial_step(SimAbmComplex value, double q_imag, double coefficient)
{
    const SimAbmComplex next = {fma(-q_imag, value.imag, coefficient), q_imag * value.real};
    return next;
}

static SimAbmStatus divide_complex(SimAbmComplex numerator, SimAbmComplex denominator,
                                  SimAbmComplex *output)
{
    const double scale = fmax(fabs(denominator.real), fabs(denominator.imag));
    SimAbmComplex ratio;
    double sum_squares;
    double re;
    double im;

    if (scale == 0.0) {
        return SIM_ABM_SINGULAR;
    }
    if (!isfinite(denominator.real) || !isfinite(denominator.imag)) {
        return SIM_ABM_RANGE;
    }
    denominator.real /= scale;
    denominator.imag /= scale;
    sum_squares = denominator.real * denominator.real + denominator.imag * denominator.imag;
    re = denominator.real / sum_squares;
    im = denominator.imag / sum_squares;
    numerator.real /= scale;
    numerator.imag /= scale;
    ratio.real = fma(numerator.real, re, numerator.imag * im);
    ratio.imag = fma(numerator.imag, re, -numerator.real * im);
    return set_complex(ratio, output);
}

SimAbmStatus SIM_YS_CALL sim_abm_laplace_frequency(const SimAbmLaplace *block,
                                                  double frequency_hz, SimAbmComplex *output)
{
    SimAbmComplex numerator = {0.0, 0.0};
    SimAbmComplex denominator = {0.0, 0.0};
    double q_imag;
    double omega_normalized;
    size_t i;

    if (!block || !output || !isfinite(frequency_hz) || block->rate_rad_s <= 0.0) {
        return SIM_ABM_INVALID;
    }
    omega_normalized = (2.0 * ABM_PI) * (frequency_hz / block->rate_rad_s);
    if (fabs(omega_normalized) <= 1.0) {
        q_imag = omega_normalized;
        numerator.real = block->numerator[block->order];
        denominator.real = 1.0;
        for (i = block->order; i > 0U; --i) {
            numerator = polynomial_step(numerator, q_imag, block->numerator[i - 1U]);
            denominator = polynomial_step(denominator, q_imag, block->denominator[i - 1U]);
        }
    } else {
        q_imag = -(block->rate_rad_s / frequency_hz) / (2.0 * ABM_PI);
        for (i = 0U; i < block->order; ++i) {
            numerator = polynomial_step(numerator, q_imag, block->numerator[i]);
            denominator = polynomial_step(denominator, q_imag, block->denominator[i]);
        }
        numerator = polynomial_step(numerator, q_imag, block->numerator[block->order]);
        denominator = polynomial_step(denominator, q_imag, 1.0);
    }
    return divide_complex(numerator, denominator, output);
}

SimAbmStatus SIM_YS_CALL sim_abm_rc_lowpass_configure(SimAbmLaplace *block,
                                                    double cutoff_hz, double dc_gain)
{
    const double numerator[] = {dc_gain, 0.0};
    const double denominator[] = {1.0};
    double rate;

    if (!block || !isfinite(cutoff_hz) || cutoff_hz <= 0.0 || !isfinite(dc_gain)) {
        return SIM_ABM_INVALID;
    }
    rate = (2.0 * ABM_PI) * cutoff_hz;
    if (!isfinite(rate)) {
        return SIM_ABM_RANGE;
    }
    return configure_companion(block, numerator, denominator, 1U, rate);
}

SimAbmStatus SIM_YS_CALL sim_abm_integ_configure(SimAbmLaplace *block, double gain)
{
    SimAbmLaplace config = {0};

    if (!block || !isfinite(gain)) {
        return SIM_ABM_INVALID;
    }
    config.order = 1U;
    config.rate_rad_s = 1.0;
    config.input_rate = gain;
    config.numerator[0] = gain;
    config.output_coeff[0] = 1.0;
    *block = config;
    return SIM_ABM_OK;
}

double SIM_YS_CALL sim_abm_differ(double gain, double input_rate)
{
    return gain * input_rate;
}

SimAbmStatus SIM_YS_CALL sim_abm_differ_configure(SimAbmLaplace *block, double gain, double tau_s)
{
    const double den[] = {1.0};
    double num[] = {0.0, 0.0};
    double rate;

    if (!block || !isfinite(gain) || !isfinite(tau_s) || tau_s <= 0.0) {
        return SIM_ABM_INVALID;
    }
    rate = 1.0 / tau_s;
    num[1] = gain / tau_s;
    if (!isfinite(rate) || !isfinite(num[1])) {
        return SIM_ABM_RANGE;
    }
    return configure_companion(block, num, den, 1U, rate);
}

static SimAbmStatus append_section(SimAbmChebyshev *filter, const double *numerator,
                                   const double *denominator, size_t order, double rate)
{
    SimAbmStatus status;
    size_t i;

    for (i = 0U; i <= order; ++i) {
        if (!isfinite(numerator[i]) || !isfinite(denominator[i])) {
            return SIM_ABM_RANGE;
        }
    }
    status = configure_companion(&filter->sections[filter->section_count], numerator,
                                 denominator, order, rate);
    if (status == SIM_ABM_OK) {
        ++filter->section_count;
        filter->order += order;
    }
    return status;
}

static SimAbmStatus chebyshev_low_high(SimAbmChebyshev *filter, SimAbmChebyshevKind kind,
                                      double rate, double decay, double pole_norm_sq,
                                      int real_pole, double gain)
{
    const size_t order = real_pole ? 1U : 2U;
    const double a0 = real_pole ? decay : pole_norm_sq;
    double num[3] = {0};
    double den[3] = {0};

    if (kind == SIM_ABM_CHEBYSHEV_LOPASS) {
        num[0] = a0 * gain;
        den[0] = a0;
        if (!real_pole) {
            den[1] = 2.0 * decay;
        }
    } else {
        num[order] = gain;
        den[0] = 1.0 / a0;
        if (!real_pole) {
            den[1] = 2.0 * decay / a0;
        }
    }
    den[order] = 1.0;
    return append_section(filter, num, den, order, rate);
}

static SimAbmComplex square_root_complex(double re, double im)
{
    const double magnitude = hypot(re, im);
    SimAbmComplex result;

    if (magnitude == 0.0) {
        result.real = 0.0;
        result.imag = 0.0;
    } else if (re >= 0.0) {
        result.real = sqrt(0.5 * magnitude + 0.5 * re);
        result.imag = im / (2.0 * result.real);
    } else {
        result.imag = copysign(sqrt(0.5 * magnitude - 0.5 * re), im);
        result.real = im / (2.0 * result.imag);
    }
    return result;
}

static SimAbmStatus append_band_section(SimAbmChebyshev *filter, double rate,
                                        int reject, double damping, double norm_sq,
                                        double band_gain, double gain)
{
    const double den[] = {norm_sq, damping, 1.0};
    const double num[] = {reject ? gain : 0.0, reject ? 0.0 : band_gain * gain,
                          reject ? gain : 0.0};

    if (damping <= 0.0 || norm_sq <= 0.0 || (!reject && num[1] == 0.0)) {
        return SIM_ABM_RANGE;
    }
    return append_section(filter, num, den, 2U, rate);
}

static SimAbmStatus chebyshev_band(SimAbmChebyshev *filter, int reject, double rate,
                                  double bw, double decay, double imag, int real_pole,
                                  double gain)
{
    double magnitude;
    double magnitude_sq;
    SimAbmComplex root;
    SimAbmComplex shift;
    SimAbmComplex other;
    double norm_sq;
    double band_gain;
    double scale;
    double re;
    double im;
    SimAbmStatus status;

    if (real_pole) {
        const double damping = reject ? bw / decay : bw * decay;
        return append_band_section(filter, rate, reject, damping, 1.0, damping, gain);
    }

    /* The mapped poles solve q^2 - 2*v*q + 1 = 0. Use the larger root
       and its reciprocal to preserve each conjugate pair independently. */
    norm_sq = decay * decay + imag * imag;
    scale = reject ? (0.5 * bw) / norm_sq : 0.5 * bw;
    band_gain = bw * sqrt(norm_sq);
    re = -scale * decay;
    im = scale * (reject ? -imag : imag);
    shift = square_root_complex(fma(re, re, -(im * im)) - 1.0, 2.0 * re * im);
    root.real = re + shift.real;
    root.imag = im + shift.imag;
    other.real = re - shift.real;
    other.imag = im - shift.imag;
    if (hypot(other.real, other.imag) > hypot(root.real, root.imag)) {
        root = other;
    }
    magnitude = hypot(root.real, root.imag);
    magnitude_sq = magnitude * magnitude;
    if (!isfinite(magnitude_sq) || magnitude_sq == 0.0) {
        return SIM_ABM_RANGE;
    }
    status = append_band_section(filter, rate, reject, -2.0 * root.real, magnitude_sq,
                                 band_gain, gain);
    if (status != SIM_ABM_OK) {
        return status;
    }
    return append_band_section(filter, rate, reject, -2.0 * root.real / magnitude_sq,
                               1.0 / magnitude_sq, band_gain, 1.0);
}

static double bandstop_mapping(double frequency_hz, double center_hz)
{
    return fabs(frequency_hz / center_hz - center_hz / frequency_hz);
}

static SimAbmStatus chebyshev_edges(SimAbmChebyshevKind kind, const double *edges_hz,
                                   size_t edge_count, double *rate, double *bandwidth,
                                   double *natural_stop)
{
    double center;
    size_t i;

    if (!edges_hz || kind < SIM_ABM_CHEBYSHEV_LOPASS || kind > SIM_ABM_CHEBYSHEV_BANDREJ
        || edge_count != ((kind <= SIM_ABM_CHEBYSHEV_HIPASS) ? 2U : 4U)) {
        return SIM_ABM_INVALID;
    }
    for (i = 0U; i < edge_count; ++i) {
        if (!isfinite(edges_hz[i]) || edges_hz[i] <= 0.0
            || (edge_count == 4U && i > 0U && edges_hz[i] <= edges_hz[i - 1U])) {
            return SIM_ABM_INVALID;
        }
    }
    *bandwidth = 1.0;
    if (edge_count == 2U) {
        center = edges_hz[0];
        *natural_stop = (kind == SIM_ABM_CHEBYSHEV_LOPASS)
            ? edges_hz[1] / center : center / edges_hz[1];
    } else if (kind == SIM_ABM_CHEBYSHEV_BANDPASS) {
        center = sqrt(edges_hz[1]) * sqrt(edges_hz[2]);
        *bandwidth = (edges_hz[2] - edges_hz[1]) / center;
        *natural_stop = fmin(bandstop_mapping(edges_hz[0], center),
                             bandstop_mapping(edges_hz[3], center)) / *bandwidth;
    } else {
        center = sqrt(edges_hz[0]) * sqrt(edges_hz[3]);
        *bandwidth = (edges_hz[3] - edges_hz[0]) / center;
        *natural_stop = *bandwidth / fmax(bandstop_mapping(edges_hz[1], center),
                                         bandstop_mapping(edges_hz[2], center));
    }
    *rate = (2.0 * ABM_PI) * center;
    if (*natural_stop <= 1.0) {
        return SIM_ABM_INVALID;
    }
    if (!isfinite(*rate) || *rate == 0.0 || !isfinite(*bandwidth) || *bandwidth == 0.0) {
        return SIM_ABM_RANGE;
    }
    return SIM_ABM_OK;
}

SimAbmStatus SIM_YS_CALL sim_abm_chebyshev_configure(SimAbmChebyshev *filter,
                                                    SimAbmChebyshevKind kind,
                                                    const double *edges_hz, size_t edge_count,
                                                    double ripple_db, double stop_db)
{
    SimAbmChebyshev config = {0};
    double rate;
    double bandwidth;
    double natural_stop;
    double epsilon;
    double order_required;
    double mu;
    size_t n;
    size_t i;
    SimAbmStatus status;

    if (!filter || !isfinite(ripple_db) || !isfinite(stop_db)
        || ripple_db <= 0.0 || stop_db <= ripple_db) {
        return SIM_ABM_INVALID;
    }
    status = chebyshev_edges(kind, edges_hz, edge_count, &rate, &bandwidth, &natural_stop);
    if (status != SIM_ABM_OK) {
        return status;
    }
    epsilon = sqrt(expm1(2.0 * ABM_DB_TO_LOG * ripple_db));
    order_required = acosh(sqrt(expm1(2.0 * ABM_DB_TO_LOG * stop_db)) / epsilon)
        / acosh(natural_stop);
    if (!isfinite(order_required)
        || order_required > (double)SIM_ABM_MAX_CHEBYSHEV_SECTIONS) {
        return SIM_ABM_RANGE;
    }
    n = (size_t)ceil(fmax(1.0, order_required));
    mu = asinh(1.0 / epsilon) / (double)n;

    for (i = 0U; i < (n + 1U) / 2U; ++i) {
        const int real_pole = (2U * i + 1U == n);
        const double theta = (double)(2U * i + 1U) * ABM_PI / (2.0 * (double)n);
        const double real_decay = sinh(mu) * sin(theta);
        const double imag = cosh(mu) * cos(theta);
        const double gain = (i == 0U && n % 2U == 0U) ? exp(-ABM_DB_TO_LOG * ripple_db) : 1.0;
        if (kind <= SIM_ABM_CHEBYSHEV_HIPASS) {
            status = chebyshev_low_high(&config, kind, rate, real_decay,
                                        real_decay * real_decay + imag * imag, real_pole, gain);
        } else {
            status = chebyshev_band(&config, kind == SIM_ABM_CHEBYSHEV_BANDREJ, rate,
                                    bandwidth, real_decay, imag, real_pole, gain);
        }
        if (status != SIM_ABM_OK) {
            return status;
        }
    }
    *filter = config;
    return SIM_ABM_OK;
}

void SIM_YS_CALL sim_abm_chebyshev_eval(const SimAbmChebyshev *filter, const double *state,
                                       double input, double *rhs, double *output)
{
    double value = input;
    size_t i;
    size_t state_offset = 0U;

    for (i = 0U; i < filter->section_count; ++i) {
        const SimAbmLaplace *section = &filter->sections[i];
        sim_abm_laplace_eval(section, state + state_offset, value,
                             rhs ? rhs + state_offset : NULL, &value);
        state_offset += section->order;
    }
    if (output) {
        *output = value;
    }
}

SimAbmStatus SIM_YS_CALL sim_abm_chebyshev_frequency(const SimAbmChebyshev *filter,
                                                    double frequency_hz, SimAbmComplex *output)
{
    SimAbmComplex value = {1.0, 0.0};
    size_t i;

    if (!filter || !output || !isfinite(frequency_hz) || filter->section_count == 0U) {
        return SIM_ABM_INVALID;
    }
    for (i = 0U; i < filter->section_count; ++i) {
        SimAbmComplex gain;
        const SimAbmStatus status = sim_abm_laplace_frequency(&filter->sections[i], frequency_hz,
                                                             &gain);
        if (status != SIM_ABM_OK) {
            return status;
        }
        {
            const double real = fma(value.real, gain.real, -value.imag * gain.imag);
            value.imag = fma(value.imag, gain.real, value.real * gain.imag);
            value.real = real;
        }
    }
    return set_complex(value, output);
}
