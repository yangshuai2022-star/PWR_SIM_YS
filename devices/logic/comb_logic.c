#include "comb_logic.h"

static int bnorm(int v) {
    return v ? 1 : 0;
}

int sim_logic_not(int a) {
    return a ? 0 : 1;
}

int sim_logic_and(int a, int b) {
    return (bnorm(a) && bnorm(b)) ? 1 : 0;
}

int sim_logic_or(int a, int b) {
    return (bnorm(a) || bnorm(b)) ? 1 : 0;
}

int sim_logic_nand(int a, int b) {
    return (bnorm(a) && bnorm(b)) ? 0 : 1;
}

int sim_logic_nor(int a, int b) {
    return (bnorm(a) || bnorm(b)) ? 0 : 1;
}

int sim_logic_xor(int a, int b) {
    return (bnorm(a) != bnorm(b)) ? 1 : 0;
}

int sim_logic_xnor(int a, int b) {
    return (bnorm(a) == bnorm(b)) ? 1 : 0;
}

int sim_logic_mux2(int sel, int d0, int d1) {
    return sel ? bnorm(d1) : bnorm(d0);
}

int sim_logic_mux4(int sel2, int d0, int d1, int d2, int d3) {
    switch (sel2 & 3) {
    case 0:
        return bnorm(d0);
    case 1:
        return bnorm(d1);
    case 2:
        return bnorm(d2);
    default:
        return bnorm(d3);
    }
}

int sim_logic_majority3(int a, int b, int c) {
    return ((bnorm(a) + bnorm(b) + bnorm(c)) >= 2) ? 1 : 0;
}

SimEdgeType sim_logic_edge_detect(int prev_val, int curr_val) {
    int p = bnorm(prev_val);
    int c = bnorm(curr_val);
    if (!p && c) {
        return SIM_EDGE_RISING;
    }
    if (p && !c) {
        return SIM_EDGE_FALLING;
    }
    return SIM_EDGE_NONE;
}
