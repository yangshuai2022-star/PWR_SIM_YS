#ifndef SIM_DEVICES_LOGIC_COMB_LOGIC_H
#define SIM_DEVICES_LOGIC_COMB_LOGIC_H

#ifdef __cplusplus
extern "C" {
#endif

typedef enum {
    SIM_EDGE_NONE = 0,
    SIM_EDGE_RISING = 1,
    SIM_EDGE_FALLING = 2
} SimEdgeType;

/* Stateless gates. Zero is false and any nonzero input is true.
 * Return a normalized 0 or 1. Example sim_logic_nand(1, 1) returns 0. */
int sim_logic_not(int a);
int sim_logic_and(int a, int b);
int sim_logic_or(int a, int b);
int sim_logic_nand(int a, int b);
int sim_logic_nor(int a, int b);
int sim_logic_xor(int a, int b);
int sim_logic_xnor(int a, int b);

/* mux2 selects d0 for sel == 0 and d1 otherwise. mux4 selects d0..d3
 * using sel2 & 3. Both return a normalized bit.
 * Example sim_logic_mux4(2, 0, 0, 9, 0) returns 1. */
int sim_logic_mux2(int sel, int d0, int d1);
int sim_logic_mux4(int sel2, int d0, int d1, int d2, int d3);

/* Returns 1 when at least two inputs are true. */
int sim_logic_majority3(int a, int b, int c);

/* Compares levels from two samples and returns a rising, falling or no-edge event.
 * Save curr_val for the next call. Example sim_logic_edge_detect(0, 7) returns
 * SIM_EDGE_RISING. */
SimEdgeType sim_logic_edge_detect(int prev_val, int curr_val);

#ifdef __cplusplus
}
#endif

#endif /* SIM_DEVICES_LOGIC_COMB_LOGIC_H */
