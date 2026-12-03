"""Held DC-link exchange for the LLC_TOOLS switching plant."""

from dataclasses import dataclass
import math

from .llc_pwl import LLCParameters, LLCPWLPlant, _free_primary_voltage


_TIME_TOL_S = 1e-13


@dataclass(frozen=True)
class LLCPortSample:
    bus_current_a: float
    bus_power_w: float
    output_voltage_v: float
    state: tuple[float, float, float, float]
    bridge_v: float
    rectifier_mode: int
    primary_winding_v: float
    tbprd: int
    energy_j: float
    pwm_edges: int
    rectifier_events: int

    @property
    def ir_a(self) -> float:
        return self.state[0]


class LLCPort:
    def __init__(
        self,
        parameters: LLCParameters = LLCParameters(),
        *,
        frequency_hz: float = 90000.0,
        tbclk_hz: float = 120e6,
        deadtime_s: float = 300e-9,
    ) -> None:
        if not all(math.isfinite(value) and value > 0 for value in (frequency_hz, tbclk_hz)):
            raise ValueError("PWM frequency and clock must be finite and positive")
        self.tbprd = round(tbclk_hz / (2 * frequency_hz))
        self.half_period_s = self.tbprd / tbclk_hz
        if self.tbprd < 1 or not 0 <= deadtime_s < self.half_period_s:
            raise ValueError("dead time must fit within a positive PWM half period")
        self.deadtime_s = deadtime_s
        self.plant = LLCPWLPlant(parameters)
        self._end_s = None
        self._enabled = False
        self._epoch_s = 0.0
        self._half_index = 0
        self._blanking = False

    def _advance(self, stop_s: float, bridge_v: float) -> float:
        if self.plant.bridge_v != bridge_v:
            self.plant.set_bridge(bridge_v)
        initial_vcr = self.plant.state[1]
        self.plant.advance_to(stop_s)
        # Integrate bridge_v times Ir using dVCr/dt = Ir / Cr.
        return float(bridge_v * self.plant.parameters.cr_f * (self.plant.state[1] - initial_vcr))

    def exchange(
        self, time_s: float, duration_s: float, bus_v: float, enable: bool, load_ohm: float
    ) -> LLCPortSample:
        if not all(math.isfinite(value) for value in (time_s, duration_s, bus_v, load_ohm)):
            raise ValueError("exchange input must be finite")
        if time_s < 0 or duration_s <= 0 or bus_v < 0 or load_ohm <= 0:
            raise ValueError("invalid exchange time, bus voltage, or load")
        if self._end_s is None:
            self.plant.advance_to(time_s)
        elif abs(time_s - self._end_s) > _TIME_TOL_S:
            raise ValueError("DC-link exchange windows must be contiguous")

        end_s = time_s + duration_s
        start_s = self._end_s if self._end_s is not None else time_s
        if end_s <= start_s:
            raise ValueError("exchange window is too short at this time")
        if self.plant.load_ohm != load_ohm:
            self.plant.set_load(load_ohm)

        edges = 0
        energy_j = 0.0
        if not enable:
            self._advance(end_s, 0.0)
        else:
            if not self._enabled:
                self._epoch_s = time_s
                self._half_index = 0
                self._blanking = self.deadtime_s > 0.0
                edges = 1
            left_s = start_s
            while left_s < end_s:
                half_start_s = self._epoch_s + self._half_index * self.half_period_s
                event_s = (
                    half_start_s + self.deadtime_s if self._blanking
                    else self._epoch_s + (self._half_index + 1) * self.half_period_s
                )
                if event_s > left_s:
                    right_s = min(end_s, event_s)
                    polarity = -1 if self._half_index % 2 else 1
                    voltage = 0.0 if self._blanking else polarity * bus_v / 2.0
                    energy_j += self._advance(right_s, voltage)
                    left_s = right_s
                    if right_s == end_s:
                        break
                if self._blanking:
                    self._blanking = False
                else:
                    self._half_index += 1
                    self._blanking = self.deadtime_s > 0.0
                    edges += 1

        self._enabled = bool(enable)
        self._end_s = end_s
        parameters = self.plant.parameters
        if self.plant.mode:
            primary_v = float(self.plant.mode) * parameters.turns_ratio * (
                self.plant.output_voltage_v + parameters.rectifier_drop_v)
        else:
            primary_v = _free_primary_voltage(parameters, self.plant.bridge_v, self.plant.state)
        result = LLCPortSample(
            bus_current_a=energy_j / (bus_v * duration_s) if bus_v > 0 else 0.0,
            bus_power_w=energy_j / duration_s,
            output_voltage_v=self.plant.output_voltage_v,
            state=tuple(map(float, self.plant.state)),
            bridge_v=self.plant.bridge_v,
            rectifier_mode=int(self.plant.mode),
            primary_winding_v=float(primary_v),
            tbprd=self.tbprd,
            energy_j=energy_j,
            pwm_edges=edges,
            rectifier_events=len(self.plant.rectifier_events),
        )
        # A streaming exchange owns only the current state and its counters.
        self.plant._segments.clear()
        self.plant.rectifier_events.clear()
        if len(self.plant._cache) > 18:
            self.plant._cache.clear()
        return result
