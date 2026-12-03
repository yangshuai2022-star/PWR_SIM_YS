"""Sampled 50 V control and integer PWM scheduling for the auxiliary-winding LLC plant."""

from dataclasses import dataclass
import math

import numpy as np

from .llc_aux_plant import LLCAuxPlant


TBCLK_HZ = 120_000_000
CONTROL_S = 20e-6
EOC_S = 220e-9
ISR_S = 300e-9
DEAD_COUNTS = 36
TIME_TOL_S = 2e-15


@dataclass(frozen=True)
class PFMConfig:
    reference_v: float = 50.0
    adc_span_v: float = 64.0
    kp: float = 0.006
    ti_s: float = 155e-6
    tbprd_min: int = 500
    tbprd_max: int = 1363
    soft_step: float = 0.001
    soft_ceiling: float = 1.1

    def __post_init__(self):
        positive = (self.reference_v, self.adc_span_v, self.kp, self.ti_s,
                    self.soft_step, self.soft_ceiling)
        if not all(math.isfinite(value) and value > 0.0 for value in positive):
            raise ValueError("PFM parameters must be finite and positive")
        if not DEAD_COUNTS < self.tbprd_min < self.tbprd_max or self.soft_ceiling <= 1.0:
            raise ValueError("Invalid TBPRD or soft-start range")
        if self.reference_v >= self.adc_span_v:
            raise ValueError("PFM voltage reference must be within ADC span")


class PFMControl:
    def __init__(self, config: PFMConfig):
        self.config = config
        self.reset()

    def reset(self):
        self.ramp = np.float32(0.0)
        self.last_error = 0.0
        self.command = 0.0

    def adc(self, voltage_v: float) -> int:
        return max(0, min(4095, math.floor(4096 * voltage_v / self.config.adc_span_v)))

    def step(self, adc_code: int) -> tuple[int, float, float, float]:
        p = self.config
        error = p.reference_v - adc_code * p.adc_span_v / 4096
        integral_gain = p.kp * CONTROL_S / (2 * p.ti_s)
        proposed = self.command + p.kp * (error - self.last_error) + integral_gain * (error + self.last_error)
        voltage = min(1.0, max(0.0, proposed))
        soft = float(self.ramp)
        self.command = min(voltage, soft)
        self.last_error = error
        tbprd = round(p.tbprd_min + (p.tbprd_max - p.tbprd_min) * self.command)
        self.ramp = min(np.float32(p.soft_ceiling), self.ramp + np.float32(p.soft_step))
        return tbprd, voltage, soft, self.command


@dataclass(frozen=True)
class PFMExchange:
    bus_current_a: float
    energy_j: float
    aux_charge_pc: int
    aux_ready: bool
    soft_start_done: bool
    pwm_edges: int


class PFMLLCPort:
    def __init__(self, plant: LLCAuxPlant, config: PFMConfig, aux_nominal_v: float, aux_series_ohm: float):
        self.plant = plant
        self.control = PFMControl(config)
        self.tbprd = self.shadow = config.tbprd_min
        self.aux_ready = False
        self._peak_availability = 0.0
        self._aux_threshold_v = aux_nominal_v + 0.005 * aux_series_ohm
        self._qualifying_cycles = 0
        self._period_seen = False
        self._enabled = False
        self._end_s = None
        self._adc_at = self._eoc_at = self._isr_at = math.inf
        self._adc_code = 0
        self.adc_input_v = 0.0
        self._pwm_at = math.inf
        self._pwm_origin_s = 0.0
        self._pwm_tick = 0
        self._pwm_phase = 0
        self._sign = 0
        self.events: list[tuple] = []
        self.sample_state = (0.0, 0.0, 0.0)

    def _record(self, time_s: float, event: str):
        self.events.append((time_s, event, self._adc_code, *self.sample_state, self.shadow, self.tbprd, self.adc_input_v))

    def _set_enable(self, time_s: float, enable: bool):
        self._enabled = enable
        self.control.reset()
        self.tbprd = self.shadow = self.control.config.tbprd_min
        self.sample_state = (0.0, 0.0, 0.0)
        self._adc_code = 0
        self.adc_input_v = 0.0
        self._eoc_at = self._isr_at = math.inf
        self._sign = self._pwm_phase = self._pwm_tick = 0
        self._pwm_origin_s = time_s
        self._pwm_at = time_s if enable else math.inf
        self._adc_index = math.ceil((time_s - TIME_TOL_S) / CONTROL_S)
        self._adc_at = self._adc_index * CONTROL_S if enable else math.inf
        self.aux_ready = self._period_seen = False
        self._peak_availability = 0.0
        self._qualifying_cycles = 0
        self._record(time_s, "ENABLE" if enable else "DISABLE")

    def _pwm_event(self, time_s: float) -> int:
        phase = self._pwm_phase
        if phase == 0:
            # The last completed switching cycle qualifies the source capability.
            if self._period_seen:
                self._qualifying_cycles = (
                    self._qualifying_cycles + 1 if self._peak_availability >= self._aux_threshold_v else 0
                )
                self.aux_ready = self._qualifying_cycles >= 8
            self._period_seen = True
            self._peak_availability = 0.0
            self.tbprd = self.shadow
            self._record(time_s, "CTR_ZERO")
        self._sign = (0, 1, 0, -1)[phase]
        self._pwm_tick += DEAD_COUNTS if phase % 2 == 0 else self.tbprd - DEAD_COUNTS
        self._pwm_at = self._pwm_origin_s + self._pwm_tick / TBCLK_HZ
        self._pwm_phase = (phase + 1) % 4
        return int(phase % 2 == 0)

    def exchange(self, time_s: float, duration_s: float, bus_v: float, enable: bool, vcc_v: float) -> PFMExchange:
        if not all(math.isfinite(v) for v in (time_s, duration_s, bus_v, vcc_v)):
            raise ValueError("PFM exchange inputs must be finite")
        if time_s < 0 or duration_s <= 0 or bus_v < 0 or vcc_v < 0:
            raise ValueError("Invalid PFM exchange inputs")
        if self._end_s is None:
            self.plant.advance_to(time_s)
        elif not math.isclose(time_s, self._end_s, rel_tol=0.0, abs_tol=1e-13):
            raise ValueError("PFM exchange windows must be contiguous")
        left = time_s if self._end_s is None else self._end_s
        end = time_s + duration_s
        self._end_s = end
        self.plant.set_aux_voltage(vcc_v)
        if enable != self._enabled:
            self._set_enable(left, enable)

        edges = 0
        energy = 0.0
        self.plant.aux_charge_c = 0.0
        while left < end:
            deadline = min(end, self._pwm_at, self._adc_at, self._eoc_at, self._isr_at)
            bridge = self._sign * bus_v / 2.0
            if self.plant.bridge_v != bridge:
                self.plant.set_bridge(bridge)
            if deadline > left:
                vcr_before = self.plant.state[1]
                self.plant.aux_available_peak_v = 0.0
                self.plant.advance_to(deadline)
                self._peak_availability = max(self._peak_availability, self.plant.aux_available_peak_v)
                energy += bridge * self.plant.parameters.cr_f * (self.plant.state[1] - vcr_before)
                left = deadline
            if deadline >= end:
                break
            if self._pwm_at <= deadline + TIME_TOL_S:
                edges += self._pwm_event(deadline)
                bridge = self._sign * bus_v / 2.0
                if self.plant.bridge_v != bridge:
                    self.plant.set_bridge(bridge)
            if self._adc_at <= deadline + TIME_TOL_S:
                self.adc_input_v = self.plant.output_voltage_v
                self._adc_code = self.control.adc(self.adc_input_v)
                self._record(deadline, "ADC")
                self._adc_index += 1
                self._adc_at = self._adc_index * CONTROL_S
                self._eoc_at, self._isr_at = deadline + EOC_S, deadline + ISR_S
            if self._eoc_at <= deadline + TIME_TOL_S:
                self._record(deadline, "EOC")
                self._eoc_at = math.inf
            if self._isr_at <= deadline + TIME_TOL_S:
                self.shadow, voltage, soft, selected = self.control.step(self._adc_code)
                self.sample_state = (voltage, soft, selected)
                self._record(deadline, "ISR")
                self._isr_at = math.inf

        self.plant._segments.clear()
        self.plant.rectifier_events.clear()
        if len(self.plant._cache) > 64:
            self.plant._cache.clear()
        charge_pc = round(self.plant.aux_charge_c * 1e12)
        return PFMExchange(
            energy / (bus_v * duration_s) if bus_v > 0 else 0.0, energy, charge_pc,
            self.aux_ready, enable and self.control.ramp >= np.float32(self.control.config.soft_ceiling),
            edges,
        )
