"""Event-driven LLC with a second rectifier feeding the held SUPIC voltage."""

from enum import IntEnum
import math

import numpy as np
from scipy.linalg import expm

from .llc_pwl import (
    LLCParameters,
    LLCPWLPlant,
    RectifierEvent,
    _AffineMode,
    _CLAMP_TOL_V,
    _CURRENT_TOL_A,
    _ROOT_TOL_US,
    _STATE_SCALE,
    _Segment,
    _US,
    _free_primary_voltage,
)


class WindingMode(IntEnum):
    OPEN = 0
    MAIN_POS = 1
    MAIN_NEG = -1
    AUX_POS = 2
    AUX_NEG = -2
    BOTH_POS = 3
    BOTH_NEG = -3


_MAIN, _AUX = 1, 2


def _sign(mode):
    return 1 if mode > 0 else -1


class LLCAuxPlant(LLCPWLPlant):
    """Ideal coupled windings with passive full-wave rectifier paths."""

    def __init__(
        self,
        parameters: LLCParameters,
        *,
        aux_to_main_secondary: float,
        aux_diode_drop_v: float,
        aux_series_ohm: float,
    ) -> None:
        positive = (parameters.output_cap_esr_ohm, aux_to_main_secondary, aux_series_ohm)
        if not all(math.isfinite(value) and value > 0.0 for value in positive):
            raise ValueError("Output ESR, auxiliary turns ratio and path resistance must be positive")
        if not math.isfinite(aux_diode_drop_v) or aux_diode_drop_v < 0.0:
            raise ValueError("Auxiliary diode drop must be finite and nonnegative")
        super().__init__(parameters)
        self._mode = WindingMode.OPEN
        self.aux_ratio = parameters.turns_ratio / aux_to_main_secondary
        self.aux_diode_drop_v = aux_diode_drop_v
        self.aux_series_ohm = aux_series_ohm
        self._aux_vcc_v = 0.0
        self.aux_charge_c = 0.0
        self.aux_available_peak_v = 0.0

    def set_aux_voltage(self, vcc_v: float) -> None:
        if not math.isfinite(vcc_v) or vcc_v < 0.0:
            raise ValueError("Held SUPIC voltage must be finite and nonnegative")
        if vcc_v != self._aux_vcc_v:
            self._aux_vcc_v = vcc_v
            self._rejudge("VCC")

    @property
    def main_mode(self) -> int:
        return _sign(self._mode) if abs(self._mode) & _MAIN else 0

    @property
    def aux_mode(self) -> int:
        return _sign(self._mode) if abs(self._mode) & _AUX else 0

    @property
    def primary_voltage_v(self) -> float:
        return self._primary_voltage(self._state)

    @property
    def output_voltage_v(self) -> float:
        p = self.parameters
        divider = self._load_ohm / (self._load_ohm + p.output_cap_esr_ohm)
        if self.main_mode:
            return self.main_mode * self.primary_voltage_v / p.turns_ratio - p.rectifier_drop_v
        return divider * float(self._state[3])

    @property
    def aux_current_a(self) -> float:
        if not self.aux_mode:
            return 0.0
        return max(0.0, (
            self.aux_mode * self.primary_voltage_v / self.aux_ratio
            - self.aux_diode_drop_v - self._aux_vcc_v
        ) / self.aux_series_ohm)

    def _winding_parameters(self):
        p = self.parameters
        divider = self._load_ohm / (self._load_ohm + p.output_cap_esr_ohm)
        return (
            p.turns_ratio * divider,
            p.turns_ratio * p.rectifier_drop_v,
            1.0 / (p.turns_ratio**2 * divider * p.output_cap_esr_ohm),
            self.aux_ratio * (self._aux_vcc_v + self.aux_diode_drop_v),
            1.0 / (self.aux_ratio**2 * self.aux_series_ohm),
        )

    def _primary_voltage(self, state):
        p = self.parameters
        if not self._mode:
            return _free_primary_voltage(p, self._bridge_v, state)
        gain, drop, main_g, aux_limit, aux_g = self._winding_parameters()
        main_g = main_g if self.main_mode else 0.0
        aux_g = aux_g if self.aux_mode else 0.0
        bias = main_g * (gain * state[3] + drop) + aux_g * aux_limit
        return (state[0] - state[2] + _sign(self._mode) * bias) / (main_g + aux_g)

    def _rejudge(self, reason: str) -> None:
        gain, drop, main_g, aux_limit, aux_g = self._winding_parameters()
        main_limit = gain * self._state[3] + drop
        if main_limit <= aux_limit:
            lower, threshold, other_g = _MAIN, main_limit, main_g
        else:
            lower, threshold, other_g = _AUX, aux_limit, aux_g
        gap = self._state[0] - self._state[2]
        if abs(gap) > _CURRENT_TOL_A:
            both_on = abs(gap) > other_g * abs(main_limit - aux_limit)
            target = _sign(gap) * (_MAIN | _AUX if both_on else lower)
        else:
            target = self._free_mode(lower, threshold)
        self._change_mode(WindingMode(target), reason)

    def _free_mode(self, lower, threshold):
        primary = _free_primary_voltage(self.parameters, self._bridge_v, self._state)
        return _sign(primary) * lower if abs(primary) > threshold + _CLAMP_TOL_V else 0

    def _change_mode(self, target: WindingMode, reason: str) -> None:
        old = self._mode
        if old == target:
            return
        if old * target <= 0:
            p = self.parameters
            state = self._state
            if abs(state[0] - state[2]) > _CURRENT_TOL_A:
                raise RuntimeError("Rectifier changed polarity with nonzero secondary current")
            common = (p.lr_h * state[0] + p.lm_h * state[2]) / (p.lr_h + p.lm_h)
            state[0] = state[2] = common
        self._mode = target
        self.rectifier_events.append(RectifierEvent(self.time_s, old, target, reason))

    def _branch_at_guard(self, index):
        if not self._mode:
            return (_MAIN, -_MAIN, _AUX, -_AUX)[index]
        return _sign(self._mode) * (_MAIN, _AUX)[index]

    def _compile_affine(self):
        p = self.parameters
        main_gain, main_drop, main_g, aux_limit, aux_g = self._winding_parameters()
        drive = np.asarray([-p.series_ohm, -1.0, 0.0, 0.0, self._bridge_v])
        main = np.asarray([0.0, 0.0, 0.0, main_gain, main_drop])
        aux = np.asarray([0.0, 0.0, 0.0, 0.0, aux_limit])
        rhs = np.zeros((4, 5))
        rhs[1, 0] = 1.0 / p.cr_f
        output_resistance = self._load_ohm + p.output_cap_esr_ohm
        rhs[3, 3] = -1.0 / (p.co_f * output_resistance)
        if not self._mode:
            indices = (0, 1, 3)
            rhs[0] = drive / (p.lr_h + p.lm_h)
            primary = p.lm_h * rhs[0]
            guards = [main - primary, main + primary, aux - primary, aux + primary]
            guards = np.asarray(guards) / p.vin_v
        else:
            indices = (0, 1, 2, 3)
            sign = _sign(self._mode)
            gap = np.asarray([1.0, 0.0, -1.0, 0.0, 0.0])
            on_main = main_g if self.main_mode else 0.0
            on_aux = aux_g if self.aux_mode else 0.0
            primary = (gap + sign * (on_main * main + on_aux * aux)) / (on_main + on_aux)
            rhs[0] = (drive - primary) / p.lr_h
            rhs[2] = primary / p.lm_h
            main_margin = main - sign * primary
            aux_margin = aux - sign * primary
            rhs[3] -= self._load_ohm / output_resistance * p.turns_ratio * on_main * main_margin / p.co_f
            # An off branch uses the prospective current upon connection.
            parallel_g = main_g * aux_g / (main_g + aux_g)
            guards = np.stack((
                main_margin * (-main_g if on_main else parallel_g),
                aux_margin * (-aux_g if on_aux else parallel_g),
            )) / _STATE_SCALE[0]
        columns = [*indices, 4]
        scale = _STATE_SCALE[list(indices)]
        augmented_scale = np.r_[scale, 1.0]
        matrix = np.zeros((len(columns), len(columns)))
        matrix[:-1] = rhs[np.ix_(indices, columns)] * augmented_scale / scale[:, None] * _US
        guards = guards[:, columns] * augmented_scale
        basis = None
        try:
            values, vectors = np.linalg.eig(matrix)
            if np.linalg.cond(vectors) <= 1e6:
                basis = (values, vectors, np.linalg.inv(vectors))
        except np.linalg.LinAlgError:
            pass
        return _AffineMode(matrix, guards, indices, basis)

    def _advance_pwl(self, deadline_us):
        key = (self._load_ohm, self._mode, self._bridge_v, self._aux_vcc_v)
        model = self._cache.get(key)
        if model is None:
            model = self._compile_affine()
            self._cache[key] = model
        indices = list(model.indices)
        scale = _STATE_SCALE[indices]
        initial = np.r_[self._state[indices] / scale, 1.0]
        start_us = self._time_us
        opened = not self._mode
        if model.eigenbasis is None:
            stop, dense, root = self._advance_expm(deadline_us, model, initial, scale)
            if root is None:
                final = dense(np.asarray([stop]))[0]
                return stop, dense, root, final
            final = (expm(model.matrix * root.relative_us) @ initial)[:-1] * scale
            if opened:
                final = final[[0, 1, 0, 2]]

            def evaluate(absolute_us):
                times = np.atleast_1d(absolute_us)
                states = dense(times)
                states[times >= stop] = final
                return states

            return stop, evaluate, root, final

        values, vectors, inverse = model.eigenbasis
        coefficients = inverse @ initial
        modal_states = vectors[:-1, :] * coefficients * scale[:, None]
        modal_guards = (model.guards @ vectors) * coefficients
        def evaluate_relative(elapsed):
            states = (np.exp(elapsed[:, None] * values) @ modal_states.T).real
            return states[:, [0, 1, 0, 2]] if opened else states

        def guard_with_bounds(index, limit):
            guard_row = modal_guards[index]
            terms = np.vstack((guard_row, guard_row * values, guard_row * values**2))

            def guard(relative_us):
                return tuple((terms @ np.exp(values * relative_us)).real)

            growth = np.exp(np.maximum(values.real, 0.0) * limit)
            second = float(np.abs(terms[2]) @ growth) * (1.0 + 1e-12)
            third = float(np.abs(terms[2] * values) @ growth) * (1.0 + 1e-12)
            return guard, second, third

        stop, root = self._affine_stop(deadline_us, len(model.guards), guard_with_bounds)
        # Keep the located root in local time. Rounding an absolute timestamp and
        # subtracting the start can move the state across the successor's guard.
        elapsed = stop - start_us if root is None else root.relative_us
        final = evaluate_relative(np.asarray([elapsed]))[0]

        def evaluate(absolute_us):
            times = np.atleast_1d(absolute_us)
            return evaluate_relative(np.where(times >= stop, elapsed, times - start_us))

        return stop, evaluate, root, final

    def advance_to(self, time_s: float) -> None:
        if not math.isfinite(time_s) or time_s < self.time_s - 1e-15:
            raise ValueError("time_s must be finite and nondecreasing")
        deadline = time_s / _US
        if deadline <= self._time_us + _ROOT_TOL_US:
            self._time_us = max(self._time_us, deadline)
            return
        self._observe_auxiliary(self._state)
        for _ in range(256):
            stop, evaluate, root, final_state = self._advance_pwl(deadline)
            elapsed = stop - self._time_us if root is None else root.relative_us
            if stop > self._time_us:
                self._segments.append(_Segment(
                    self._time_us, stop, self._mode, self._bridge_v, self._load_ohm, evaluate,
                ))
            if elapsed > 0.0:
                self._accumulate_charge(final_state, elapsed * _US)
                self._state = final_state
                self._observe_auxiliary(final_state)
            self._time_us = stop
            if root is None:
                return
            branch = self._branch_at_guard(root.index)
            target = _sign(branch) * (abs(self._mode) ^ abs(branch))
            if target:
                self._change_mode(WindingMode(target), "MAIN_RECTIFIER" if abs(branch) == _MAIN else "AUX_RECTIFIER")
            else:
                self._rejudge("SECONDARY_CURRENT_ZERO")
        raise RuntimeError("Too many rectifier events before the requested deadline")

    def _observe_auxiliary(self, state):
        potential = abs(self._primary_voltage(state)) / self.aux_ratio - self.aux_diode_drop_v
        self.aux_available_peak_v = max(self.aux_available_peak_v, potential)

    def _accumulate_charge(self, final_state, elapsed_s):
        if not self.aux_mode:
            return
        # The magnetizing branch gives the winding volt-seconds directly.
        winding_vs = self.aux_mode * self.parameters.lm_h * (
            final_state[2] - self._state[2]
        ) / self.aux_ratio
        drop_vs = (self._aux_vcc_v + self.aux_diode_drop_v) * elapsed_s
        charge = (winding_vs - drop_vs) / self.aux_series_ohm
        if charge < -1e-12:
            raise RuntimeError("Auxiliary rectifier carried net reverse charge on a segment")
        self.aux_charge_c += max(0.0, charge)
