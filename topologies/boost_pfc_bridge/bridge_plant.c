#include "bridge_plant.h"

#include <math.h>
#include <string.h>

static const double default_line_peak = 311.1269837220809;
static const double line_omega = 314.1592653589793;
static const double v_forward = 0.8, g_reverse = 1e-9, g_slope = 100.0 - 1e-9;
static const double rect_g = 1000.0, coss_g = 1.0;
static const double rect_c = 1e-6, drain_c = 220e-12, bus_c = 390e-6;
#ifndef PFC_NATIVE_INDUCTANCE_H
#define PFC_NATIVE_INDUCTANCE_H 350e-6
#endif
static const double inductance = PFC_NATIVE_INDUCTANCE_H, inductor_r = 0.05, inductor_g = 1e-9;
static const double gamma = 0.2928932188134524756;

typedef double State[BOOST_STATES];
typedef double Matrix[BOOST_STATES][BOOST_STATES];
typedef struct { double knee, delta; } Hinge;

static double load_filtered(double t)
{
    const double first = 0.02475, last = 1.49975, tau = 10e-6;
    if (t <= first) {
        return -10.0 * expm1(-t/tau);
    }
    const double h = fmin(t, last) - first;
    const double p = 10.0 + 400.0*(h + tau*expm1(-h/tau));
    return t <= last ? p : p + (p - 600.0)*expm1(-(t-last)/tau);
}

static double current(double v)
{
    return g_reverse*v + g_slope*fmax(v-v_forward, 0.0);
}

static double conductance(double v)
{
    return v > v_forward ? 100.0 : g_reverse;
}

/* Invert a monotone continuous PWL function with the active branch's slope. */
static double invert(double g, double rhs, const Hinge *point, unsigned count)
{
    double root = rhs/g;
    for (unsigned k = 0; k < count && root > point[k].knee; ++k) {
        double at_knee = g*(root - point[k].knee);
        g += point[k].delta;
        root = point[k].knee + at_knee/g;
    }
    return root;
}

static void evaluate(const BoostPlant *plant, double time, const State x, State f, Matrix j,
                     BoostObservation *out)
{
    const double line_peak = plant->ac_connected ? plant->line_peak : 0.0;
    double phase = line_omega*time;
    double vin = line_peak*sin(phase);
    double b = x[BOOST_BUS], i = x[BOOST_IL];
    double g_mos = plant->channel_on ? 50.0 : g_reverse;
    double g_load = g_mos + 1.0/30000.0;

    /* Bridge symmetry eliminates AC common mode. Each conducting pair has
       identical voltage, including the two reverse-biased diode branches. */
    double knee_lo = -fabs(vin) - 2.0*v_forward;
    double knee_hi = fabs(vin) - 2.0*v_forward;
    double knee_bus = b + v_forward;
    Hinge front[] = {
        {knee_lo, -0.5*g_slope}, {knee_hi, -0.5*g_slope}, {knee_bus, g_slope}
    };
    for (unsigned k = 2; k > 0 && front[k].knee < front[k-1].knee; --k) {
        Hinge saved = front[k-1];
        front[k-1] = front[k];
        front[k] = saved;
    }
    Hinge back[] = {{-v_forward,-g_slope}, {knee_bus,g_slope}};
    if (back[1].knee < back[0].knee) {
        Hinge saved = back[0];
        back[0] = back[1];
        back[1] = saved;
    }
    /* Opening the AC port removes the bridge drive, leaving the precharge branch. */
    const double front_g0 = plant->ac_connected ? rect_g + 2.0*g_reverse + g_slope : rect_g + g_reverse;
    const double rb = rect_g*x[BOOST_RECT_CAP] + g_reverse*b -
        (plant->ac_connected ? 2.0*v_forward*g_slope : 0.0);
    const double hv_A = plant->supply_mode ? plant->hv_startup_A : 0.0;
    const double db = coss_g*x[BOOST_DRAIN_CAP] + g_reverse*b - v_forward*g_slope - hv_A;
    double rv = 0.0, dv = 0.0, terminal = i;
    /* The winding's parallel conductance couples the two scalar KCLs.
       The fixed-point contraction is <1.002e-9 for these ESRs. */
    for (unsigned k = 0; k < 2; ++k) {
        rv = plant->ac_connected ? invert(front_g0, rb-terminal, front, 3) :
            invert(front_g0, rb-terminal, &(Hinge){knee_bus, g_slope}, 1);
        dv = invert(coss_g + 2.0*g_reverse + g_load + g_slope, db+terminal, back, 2);
        terminal = i + inductor_g*(rv-dv);
    }
    double vrp = (vin-rv)*0.5, vrn = (-vin-rv)*0.5;
    double ip = plant->ac_connected ? current(vrp) : 0.0;
    double in = plant->ac_connected ? current(vrn) : 0.0;
    double pre = current(rv-b), boost = current(dv-b), body = current(-dv);
    double coss_i = terminal - g_load*dv - boost + body - hv_A;
    const double held_watts = plant->supply_mode ? plant->llc_load_W :
        (plant->held_load_enabled ? plant->held_load_w : load_filtered(time));
    const double denominator = fmin(fmax(b, 50.0), 1e6);
    const double load_A = held_watts / denominator + plant->preload_S * b + plant->llc_input_A;

    if (out != NULL) {
        const double gp = plant->ac_connected ? conductance(vrp) : 0.0;
        const double gn = plant->ac_connected ? conductance(vrn) : 0.0;
        const double pre_g = conductance(rv-b), boost_g = conductance(dv-b);
        const double front_g = rect_g + pre_g + (gp+gn)*0.5 + inductor_g;
        const double back_g = coss_g + g_load + boost_g + conductance(-dv) + inductor_g;
        const double d_b = (pre + boost - load_A)/bus_c;
        const double d_i = (rv - dv - inductor_r*i)/inductance;
        const double front_rhs = (gp-gn)*0.5*line_peak*line_omega*cos(phase) +
            rect_g*(ip+in-pre-terminal)/rect_c + pre_g*d_b - d_i;
        const double back_rhs = coss_g*coss_i/drain_c + boost_g*d_b + d_i;
        const double drain_slope = (front_g*back_rhs + inductor_g*front_rhs)/
            (front_g*back_g - inductor_g*inductor_g);
        const double tau = 1e-9;
        double k = line_omega*tau;
        double cap_ac_i = 1e-6*line_peak*line_omega/(1.0+k*k) *
            (cos(phase)+k*sin(phase)-exp(-time/tau));
        *out = (BoostObservation){
            .vac=vin, .rect=rv, .drain=dv, .bus=b, .il=i,
            .il_sense=terminal+pre, .iac=ip-in+cap_ac_i, .icoss=coss_i,
            .ipre=pre, .load_w=held_watts + plant->preload_S*b*b + plant->llc_input_A*b, .drain_slope=drain_slope,
            .diodes=(unsigned)(plant->ac_connected && vrp>v_forward) |
                    ((unsigned)(plant->ac_connected && vrn>v_forward)<<1) |
                    ((unsigned)(rv-b>v_forward)<<2) |
                    ((unsigned)(dv-b>v_forward)<<3) |
                    ((unsigned)(-dv>v_forward)<<4)
        };
    }
    if (f == NULL) {
        return;
    }
    f[BOOST_IL] = (rv - dv - inductor_r*i)/inductance;
    f[BOOST_RECT_CAP] = (ip + in - pre - terminal)/rect_c;
    f[BOOST_DRAIN_CAP] = coss_i/drain_c;
    f[BOOST_BUS] = (pre + boost - load_A)/bus_c;
    if (j == NULL) {
        return;
    }
    double pre_g = conductance(rv-b), boost_g = conductance(dv-b);
    const double g_bridge = plant->ac_connected ? (conductance(vrp) + conductance(vrn))*0.5 : 0.0;
    double front_g = rect_g + pre_g + g_bridge + inductor_g;
    double back_g = coss_g + g_load + boost_g + conductance(-dv) + inductor_g;
    double determinant = front_g*back_g - inductor_g*inductor_g;
    const State partial_front = {-1.0,rect_g,0.0,pre_g};
    const State partial_back = {1.0,0.0,coss_g,boost_g};
    for (unsigned k = 0; k < BOOST_STATES; ++k) {
        double dr = (back_g*partial_front[k]+inductor_g*partial_back[k])/determinant;
        double dd = (front_g*partial_back[k]+inductor_g*partial_front[k])/determinant;
        j[BOOST_IL][k] = (dr-dd-(k==BOOST_IL ? inductor_r : 0.0))/inductance;
        j[BOOST_RECT_CAP][k] = (dr-(k==BOOST_RECT_CAP ? 1.0 : 0.0))*rect_g/rect_c;
        j[BOOST_DRAIN_CAP][k] = (dd-(k==BOOST_DRAIN_CAP ? 1.0 : 0.0))*coss_g/drain_c;
        const double load_derivative = k == BOOST_BUS ? plant->preload_S -
            (b>50.0 && b<1e6 ? held_watts/(b*b) : 0.0) : 0.0;
        j[BOOST_BUS][k] = (pre_g*(dr-(k==BOOST_BUS ? 1.0 : 0.0)) +
                           boost_g*(dd-(k==BOOST_BUS ? 1.0 : 0.0)) - load_derivative)/bus_c;
    }
}

static void solve(Matrix a, State b)
{
    for (unsigned k = 0; k < BOOST_STATES; ++k) {
        unsigned pivot = k;
        for (unsigned row = k+1; row < BOOST_STATES; ++row) {
            if (fabs(a[row][k]) > fabs(a[pivot][k])) {
                pivot = row;
            }
        }
        if (pivot != k) {
            for (unsigned col = k; col < BOOST_STATES; ++col) {
                double tmp = a[k][col];
                a[k][col] = a[pivot][col];
                a[pivot][col] = tmp;
            }
            double tmp = b[k];
            b[k] = b[pivot];
            b[pivot] = tmp;
        }
        for (unsigned row = k+1; row < BOOST_STATES; ++row) {
            double factor = a[row][k]/a[k][k];
            for (unsigned col = k+1; col < BOOST_STATES; ++col) {
                a[row][col] -= factor*a[k][col];
            }
            b[row] -= factor*b[k];
        }
    }
    for (unsigned k = BOOST_STATES; k > 0; --k) {
        unsigned row = k-1;
        for (unsigned col = k; col < BOOST_STATES; ++col) {
            b[row] -= a[row][col]*b[col];
        }
        b[row] /= a[row][row];
    }
}

static int stage(const BoostPlant *plant, double t, double h, const State base, State end,
                 unsigned *mask)
{
    State f, correction;
    Matrix j;
    BoostObservation obs;
    memcpy(end, base, sizeof(State));
    for (unsigned iteration = 0; iteration < 10; ++iteration) {
        evaluate(plant, t, end, f, j, &obs);
        for (unsigned row = 0; row < BOOST_STATES; ++row) {
            correction[row] = base[row] - end[row] + h*f[row];
            for (unsigned col = 0; col < BOOST_STATES; ++col) {
                j[row][col] = (row==col ? 1.0 : 0.0) - h*j[row][col];
            }
        }
        solve(j, correction);
        double norm = 0.0;
        for (unsigned k = 0; k < BOOST_STATES; ++k) {
            if (!isfinite(correction[k])) {
                return 0;
            }
            norm = fmax(norm, fabs(correction[k])/fmax(1.0, fabs(end[k])));
            end[k] += correction[k];
        }
        if (norm < 4e-13) {
            evaluate(plant, t, end, NULL, NULL, &obs);
            *mask = obs.diodes;
            return 1;
        }
    }
    return 0;
}

static int step(const BoostPlant *plant, double t, double h, const State base, State end,
                unsigned masks[2])
{
    State first, second_base;
    if (!stage(plant, t+gamma*h, gamma*h, base, first, &masks[0])) {
        return 0;
    }
    const double factor = (1.0-gamma)/gamma;
    for (unsigned k = 0; k < BOOST_STATES; ++k) {
        second_base[k] = base[k] + factor*(first[k]-base[k]);
    }
    return stage(plant, t+h, gamma*h, second_base, end, &masks[1]);
}

void boost_init(BoostPlant *plant, double tolerance)
{
    *plant = (BoostPlant){
        .state={0.0,0.0,0.0,default_line_peak}, .increment=20e-9, .tolerance=tolerance,
        .ac_connected=1, .line_peak=default_line_peak
    };
}

void boost_init_supply(BoostPlant *plant, double tolerance, double line_rms,
    double initial_bus, double preload_W)
{
    boost_init(plant, tolerance);
    plant->supply_mode = 1;
    plant->line_peak = line_rms * sqrt(2.0);
    plant->state[BOOST_BUS] = initial_bus;
    plant->preload_S = preload_W/(400.0*400.0);
}

void boost_seed_from_observation(BoostPlant *plant, const BoostObservation *obs)
{
    const double terminal = obs->il + inductor_g*(obs->rect-obs->drain);
    const double bridge = plant->ac_connected ?
        current((obs->vac-obs->rect)*0.5) + current((-obs->vac-obs->rect)*0.5) : 0.0;
    const double rect_current = bridge - current(obs->rect-obs->bus) - terminal;
    plant->state[BOOST_IL] = obs->il;
    plant->state[BOOST_BUS] = obs->bus;
    plant->state[BOOST_RECT_CAP] = obs->rect - rect_current/rect_g;
    plant->state[BOOST_DRAIN_CAP] = obs->drain - obs->icoss/coss_g;
}

void boost_observe(const BoostPlant *plant, BoostObservation *out)
{
    evaluate(plant, plant->time, plant->state, NULL, NULL, out);
}

int boost_advance_guarded(BoostPlant *plant, double stop, double max_step, FILE *events,
    BoostGuard guard, BoostAccepted accepted, void *context, unsigned *crossings)
{
    if (crossings != NULL) {
        *crossings = 0;
    }
    BoostObservation initial;
    boost_observe(plant, &initial);
    unsigned active = initial.diodes;
    while (plant->time < stop) {
        double t = plant->time;
        double h = fmin(stop-t, fmin(plant->increment,max_step));
        if (h <= 0 || t+h == t) {
            return 0;
        }
        State full, middle, fine;
        unsigned coarse_mask[2], left[2], right[2];
        int success = step(plant,t,h,plant->state,full,coarse_mask) &&
            step(plant,t,h*0.5,plant->state,middle,left) &&
            step(plant,t+h*0.5,h*0.5,middle,fine,right);
        if (!success) {
            if (h < 1e-14) {
                return 0;
            }
            plant->rejected++;
            plant->increment = h*0.25;
            continue;
        }
        const State atol = {2e-8, 2e-7, 2e-7, 2e-7};
        double error = 0.0;
        for (unsigned k = 0; k < BOOST_STATES; ++k) {
            double size = atol[k]+1e-7*fmax(fabs(fine[k]),fabs(plant->state[k]));
            error = fmax(error,fabs(fine[k]-full[k])/(3.0*plant->tolerance*size));
        }
        unsigned final = right[1];
        int changed = (coarse_mask[0]!=active || coarse_mask[1]!=active ||
                       left[0]!=active || left[1]!=active || right[0]!=active || final!=active);
        if ((changed && h>5e-12) || (error>1.0 && h>1e-14)) {
            plant->rejected++;
            double factor = error > 1.0 ? fmax(0.1,0.8/cbrt(error)) : 0.5;
            plant->increment = h*factor;
            continue;
        }
        if (error > 1.0) {
            return 0;
        }
        const double finish = h == stop-t ? stop : t+h;
        BoostObservation middle_obs, final_obs;
        unsigned crossing = 0;
        if (guard != NULL || accepted != NULL) {
            evaluate(plant, t+h*0.5, middle, NULL, NULL, &middle_obs);
            evaluate(plant, finish, fine, NULL, NULL, &final_obs);
            if (guard != NULL) {
                const unsigned start_guards = guard(context, &initial);
                crossing = (start_guards ^ guard(context, &middle_obs)) |
                    (start_guards ^ guard(context, &final_obs));
                if (crossing != 0 && h > 2e-12) {
                    plant->rejected++;
                    plant->increment = h*0.5;
                    continue;
                }
            }
            if (accepted != NULL) {
                accepted(context, t, finish, &initial, &middle_obs, &final_obs);
            }
            initial = final_obs;
        }
        plant->time = finish;
        memcpy(plant->state, fine, sizeof(State));
        if (events != NULL && final != active) {
            fprintf(events,"%.17g,diodes,%u,%u,%.6g,,,,\n",plant->time,active,final,h);
        }
        active = final;
        plant->accepted++;
        plant->increment = h*(error > 1e-12 ? fmax(0.3,fmin(3.0,0.85/cbrt(error))) : 3.0);
        if (crossing != 0 && crossings != NULL) {
            *crossings = crossing;
            return 1;
        }
    }
    return 1;
}

int boost_advance(BoostPlant *plant, double stop, double max_step, FILE *events)
{
    return boost_advance_guarded(plant, stop, max_step, events, NULL, NULL, NULL, NULL);
}
