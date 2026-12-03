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

int sim_logic_not(int a);
int sim_logic_and(int a, int b);
int sim_logic_or(int a, int b);
int sim_logic_nand(int a, int b);
int sim_logic_nor(int a, int b);
int sim_logic_xor(int a, int b);
int sim_logic_xnor(int a, int b);

int sim_logic_mux2(int sel, int d0, int d1);
int sim_logic_mux4(int sel2, int d0, int d1, int d2, int d3);
int sim_logic_majority3(int a, int b, int c);

SimEdgeType sim_logic_edge_detect(int prev_val, int curr_val);

#ifdef __cplusplus
}
#endif

#endif /* SIM_DEVICES_LOGIC_COMB_LOGIC_H */
