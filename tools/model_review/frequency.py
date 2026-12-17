"""Measure Buck and Boost small-signal responses with the switching runner."""

from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
from html import escape
import json
import math
from pathlib import Path

import numpy as np

from power_control_tools.fra import analyze_loop_response, magnitude_phase

from .projects import validate


TRANSFERS = {
    "duty_to_vout": ("占空比 → 输出电压", "Duty to output voltage", "V/pu", "plant"),
    "duty_to_il": ("占空比 → 电感电流", "Duty to inductor current", "A/pu", "plant"),
    "loop_gain": ("电压环开环增益", "Voltage-loop return ratio", "1", "complete_loop"),
}


def _measure(prepared, sweep, frequency_hz):
    from .switching import run_tone

    try:
        point = run_tone(
            prepared, frequency_hz=float(frequency_hz), transfer=sweep["transfer"],
            amplitude=sweep["amplitude"], settle_cycles=sweep["settle_cycles"],
            measure_cycles=sweep["measure_cycles"],
        )
        if point["ost_latched"]:
            raise ValueError("触发锁存过流")
        if point["adc_overruns"]:
            raise ValueError(f"出现 {point['adc_overruns']} 次 ADC 中断超时")
        if point["saturated_samples"]:
            raise ValueError(f"记录窗内有 {point['saturated_samples']} 个限幅样本，请减小注入幅值")
        if not point["valid"] or point["measured_samples"] < 48:
            raise ValueError("测量记录无效或采样不足")
        if not math.isclose(point["freq_hz"], frequency_hz, rel_tol=1e-9):
            raise ValueError("仿真测量频率与请求频率不一致")
        required = ("gain_db", "phase_deg", "resp_re", "resp_im", "exc_mag", "resp_mag")
        if (any(not math.isfinite(point[k]) for k in required)
                or point["exc_mag"] <= 1e-9 or point["resp_mag"] <= 1e-9):
            raise ValueError("基波激励或响应不足以计算频响")
        return point
    except (KeyError, TypeError, ValueError, RuntimeError) as exc:
        raise RuntimeError(f"{frequency_hz:.6g} Hz 测量失败，{exc}") from exc


def _stability(frequencies, response, count):
    if count < 2:
        return {"status": "INSUFFICIENT_RESOLVED_POINTS", "band_hz": None,
                "crossover_hz": None, "phase_margin_deg": None, "gain_margin_db": None,
                "gain_crossovers_hz": [], "phase_crossovers_hz": []}
    result = analyze_loop_response(frequencies[:count], response[:count])
    return {
        "status": result.status,
        "band_hz": [float(frequencies[0]), float(frequencies[count - 1])],
        "crossover_hz": result.main_crossover_hz,
        "phase_margin_deg": result.phase_margin_deg,
        "gain_margin_db": result.gain_margin_db,
        "gain_crossovers_hz": [item.frequency_hz for item in result.gain_crossovers],
        "phase_crossovers_hz": [item.frequency_hz for item in result.phase_crossovers],
    }


def _format_frequency(hz):
    return f"{hz / 1000:g}k" if hz >= 1000 else f"{hz:g}"


def _plot_panel(frequencies, values, low_signal, *, top, label, color, minimum_span, reference=None):
    left, right, height = 102, 830, 160
    log_start, log_stop = math.log10(frequencies[0]), math.log10(frequencies[-1])

    def x_for(hz):
        return left + (right - left) * (math.log10(hz) - log_start) / (log_stop - log_start)

    middle = (min(values) + max(values)) / 2
    half_span = max((max(values) - min(values)) * .55, minimum_span / 2)
    scale = 10 ** math.floor(math.log10(half_span / 2))
    tick = next(unit * scale for unit in (1, 2, 2.5, 5, 10) if unit * scale >= half_span / 2)
    low_index = math.floor((middle - half_span) / tick)
    high_index = math.ceil((middle + half_span) / tick)

    def y_for(value):
        return top + height * (high_index - value / tick) / (high_index - low_index)

    frequency_ticks = [step * 10 ** decade
                       for decade in range(math.floor(log_start), math.ceil(log_stop) + 1)
                       for step in (1, 2, 5)
                       if frequencies[0] <= step * 10 ** decade <= frequencies[-1]]
    if len(frequency_ticks) < 2:
        frequency_ticks = [frequencies[0], frequencies[-1]]

    out = []
    out.append(f'<text x="{left}" y="{top - 13}" class="axis">{escape(label)}</text>')
    for hz in frequency_ticks:
        x = x_for(hz)
        out.append(f'<path d="M{x:.2f},{top}v{height}" class="grid"/>')
        out.append(f'<text x="{x:.2f}" y="{top + height + 18}" text-anchor="middle">'
                   f'{_format_frequency(hz)}</text>')
    for i in range(low_index, high_index + 1):
        value = i * tick
        y = y_for(value)
        out.append(f'<path d="M{left},{y:.2f}H{right}" class="grid"/>')
        out.append(f'<text x="{left - 12}" y="{y + 4:.2f}" text-anchor="end">{value:g}</text>')
    if reference is not None and low_index * tick <= reference <= high_index * tick:
        y = y_for(reference)
        out.append(f'<path d="M{left},{y:.2f}H{right}" class="reference"/>')
    nodes = [(x_for(hz), y_for(value)) for hz, value in zip(frequencies, values)]
    resolved, weak = [], []
    for i, ((x0, y0), (x1, y1)) in enumerate(zip(nodes, nodes[1:])):
        segments = weak if low_signal[i] or low_signal[i + 1] else resolved
        segments.append(f'M{x0:.2f},{y0:.2f}L{x1:.2f},{y1:.2f}')
    out.append(f'<path d="{" ".join(resolved)}" stroke="{color}" class="response"/>')
    if weak:
        out.append(f'<path d="{" ".join(weak)}" class="weak"/>')
    for (x, y), limited in zip(nodes, low_signal):
        paint = 'fill="#fff" stroke="#9c6018"' if limited else f'fill="{color}"'
        out.append(f'<circle cx="{x:.2f}" cy="{y:.2f}" r="2.6" {paint}/>')
    return '\n'.join(out)


def _write_bode(path, frequencies, magnitude, phase, low_signal, *, title, gain_unit, summary, loop):
    magnitude_label = "Magnitude [dB]" if loop else f"Magnitude [dB re 1 {gain_unit}]"
    magnitude_svg = _plot_panel(
        frequencies, magnitude, low_signal, top=122, label=magnitude_label,
        color="#146c94", minimum_span=4, reference=0 if loop else None,
    )
    phase_svg = _plot_panel(
        frequencies, phase, low_signal, top=333, label="Phase [deg]", color="#a63e28",
        minimum_span=20, reference=-180 if loop else None,
    )
    legend = ('<text x="54" y="86" class="weak-label">Hollow points: below one ADC LSB or unresolved</text>'
              if any(low_signal) else "")
    path.write_text(f'''<svg xmlns="http://www.w3.org/2000/svg" width="880" height="550" viewBox="0 0 880 550" role="img">
<title>{escape(title)}</title>
<desc>Measured switching response. Frequency in Hz on a logarithmic scale.</desc>
<style>
text {{font-family:system-ui,sans-serif;font-size:12px;fill:#354459}}
.title {{font-size:24px;font-weight:650;fill:#172536}}
.axis {{font-size:14px;font-weight:600;fill:#172536}}
.grid {{stroke:#dce5eb;stroke-width:1}}
.reference {{stroke:#687888;stroke-width:1;stroke-dasharray:5 4}}
.response {{fill:none;stroke-width:2;stroke-linejoin:round}}
.weak {{fill:none;stroke:#9c6018;stroke-width:1.5;stroke-dasharray:3 3}}
.weak-label {{fill:#9c6018}}
</style>
<rect width="880" height="550" fill="#fff"/>
<text x="54" y="42" class="title">{escape(title)}</text>
<text x="54" y="67">{escape(summary)}</text>
{legend}
{magnitude_svg}
{phase_svg}
<text x="466" y="536" text-anchor="middle" class="axis">Frequency [Hz]</text>
</svg>
''', encoding="utf-8")


def run_frequency(project, output_dir):
    """Sweep a confirmed fixed-load project and archive the measured frequency response."""
    from .switching import prepare

    project = validate(project)
    sweep = project["analysis"]
    transfer = sweep["transfer"]
    if sweep["domain"] != "frequency":
        raise ValueError("请选择支持的频域传递函数")
    label, title, gain_unit, kind = TRANSFERS[transfer]
    loop = kind == "complete_loop"
    peak_current = project["control"] == "peak_current"
    amplitude_unit = "A" if loop and peak_current else "pu"
    start, stop = sweep["f_start_hz"], sweep["f_stop_hz"]
    frequencies = np.geomspace(start, stop, sweep["points"])
    if np.any(np.diff(np.log10(frequencies)) <= 0):
        raise ValueError("扫频点在对数频率轴上无法区分，请扩大扫频范围")

    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    prepared = prepare(project, output_dir)
    if stop >= prepared.fs_hz / 2:
        raise ValueError(f"扫频上限须低于实际采样频率的一半（{prepared.fs_hz / 2:g} Hz）")
    with ThreadPoolExecutor(max_workers=min(len(frequencies), 4)) as executor:
        jobs = [executor.submit(_measure, prepared, sweep, hz) for hz in frequencies]
        try:
            points = [job.result() for job in as_completed(jobs)]
        except Exception:
            for job in jobs:
                job.cancel()
            raise
    points.sort(key=lambda point: point["freq_hz"])

    response = np.array([complex(point["resp_re"], point["resp_im"]) for point in points])
    magnitude, phase = magnitude_phase(response)
    point_quality = []
    for point in points:
        level = point.get("feedback_raw_peak_lsb")
        if not loop:
            point_quality.append("OK")
        elif level is None or not math.isfinite(level):
            point_quality.append("UNRESOLVED")
        else:
            point_quality.append("ADC_RESOLUTION" if level < 1 else "OK")
    low_signal = [status != "OK" for status in point_quality]
    last_resolved = low_signal.index(True) if any(low_signal) else len(points)
    stability = _stability(frequencies, response, last_resolved) if loop else None
    limitations = sum(low_signal)
    quality = {"limited_points": limitations, "margin_prefix_points": last_resolved}
    if limitations:
        quality["summary"] = (f"{limitations} 个点的反馈基波峰值低于 1 个 ADC 码步或无法解析。"
                              "裕量使用从最低频率起连续可解析的数据。")
    initial = points[0]
    operating_point = initial["operating_point"]
    fs_hz, load_ohm = initial["fs_hz"], initial["load_ohm"]
    if any(point["operating_point"] != operating_point or point["load_ohm"] != load_ohm
           or point["fs_hz"] != fs_hz or point["injection_unit"] != amplitude_unit for point in points):
        raise RuntimeError("扫频点的初始工作点、采样条件或注入单位不一致")

    if loop:
        signal = "峰值电流指令" if peak_current else "PWM 占空比指令"
        ratio = f"−Δ{signal}（注入前）/ Δ{signal}（注入后）"
        method = "保持反馈闭合，在控制器输出注入并测返回比"
        if peak_current:
            method += "，包含工作的峰值电流内环"
    else:
        response_signal = "Vout" if transfer == "duty_to_vout" else "iL"
        ratio = f"Δ{response_signal} / ΔD"
        method = "闭环预热后在稳态占空比上叠加正弦。以实测 PWM 导通占空比为输入，采样功率级输出"
        if peak_current:
            method += "，周期逐峰关断在测量期间停用，保留锁存过流保护"
    ratio_reference = "20·log10(|H|)" if loop else f"20·log10(|H| / (1 {gain_unit}))"
    metrics = {
        "point_count": len(points), "f_start_hz": float(frequencies[0]),
        "f_stop_hz": float(frequencies[-1]), "fs_hz": fs_hz, "load_ohm": load_ohm,
    }
    if stability:
        for key in ("crossover_hz", "phase_margin_deg", "gain_margin_db"):
            metrics[key] = stability[key]

    artifacts = {"csv": f"{transfer}.csv", "bode": f"{transfer}.svg", "analysis": f"{transfer}.json"}
    with (output_dir / artifacts["csv"]).open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["Frequency_Hz", "Gain_dB", "Phase_deg", "Point_Quality", "Measurement_Kind"])
        for hz, gain, angle, status in zip(frequencies, magnitude, phase, point_quality):
            writer.writerow([f"{hz:.17g}", f"{gain:.12g}", f"{angle:.12g}", status, kind])

    subtitle = (f"Rload = {load_ohm:g} Ω    |    Fs = {fs_hz / 1000:g} kHz    |    "
                f"Injection = {sweep['amplitude']:g} {amplitude_unit}    |    {len(points)} measured points")
    _write_bode(output_dir / artifacts["bode"], frequencies, magnitude, phase, low_signal,
                title=title, gain_unit=gain_unit, summary=subtitle, loop=loop)

    result = {
        "passed": True, "domain": "frequency", "mode": transfer, "label": label,
        "measurement_kind": kind, "gain_unit": gain_unit, "gain_reference": ratio_reference,
        "ratio": ratio, "method": method, "amplitude_unit": amplitude_unit,
        "operating_point": operating_point, "metrics": metrics, "stability": stability, "quality": quality,
        "artifacts": artifacts, "point_count": len(points),
    }
    evidence = {**result, "sweep": sweep, "saturated_points": [],
                "points": [{**point, "quality": status} for point, status in zip(points, point_quality)]}
    (output_dir / artifacts["analysis"]).write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8",
    )
    return result
