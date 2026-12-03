"""Map PFC simulation archives to the standalone viewer's public data types."""

from collections import OrderedDict
import csv
import json
from pathlib import Path

from waveform_scope.scope_data import Case, PagePreset, Source, csv_stream

ROOT = Path(__file__).resolve().parents[2]

NATIVE_GROUPS = {
    "wave": "原生波形",
    "waveforms": "原生波形",
    "frames": "控制帧",
    "supply": "SUPIC 供电",
    "llc": "LLC PWL 功率级",
    "llc_control": "LLC 调频控制事件",
    "switching": "开关细节",
    "gate_edges": "门极事件",
}
REFERENCE_GROUPS = {
    "actuation": "外设动作",
    "adc_flags_1us": "ADC 标志",
    "adc_raw": "ADC 原始码",
    "adc_raw_1us": "ADC 原始码",
    "capture_applied": "周期捕获",
    "command_context": "命令上下文",
    "control": "控制帧",
    "feedback_applied": "反馈帧",
    "m04_state": "保护状态",
    "otp_raw_1us": "OTP 原始码",
    "peripheral_event": "外设事件",
    "pwm_diag": "PWM 诊断",
}
LABELS = {
    "vac_v": "VAC · 交流输入电压",
    "vcc_v": "SUPIC · VCC",
    "supply_stage": "SUPIC · 供电状态",
    "digital_por": "SUPIC · 数字复位",
    "hv_request": "SUPIC · 高压源请求",
    "hv_actual_ua": "SUPIC · 高压启动电流",
    "hv_off": "SUPIC · 撤源确认",
    "pfc_permit": "SUPIC · PFC 许可",
    "suphs_request": "SUPIC · SUPHS 预充",
    "suphs_ready": "SUPIC · SUPHS 就绪",
    "llc_permit": "SUPIC · LLC 许可",
    "llc_packet": "LLC · 行为发包",
    "aux_ready": "SUPIC · 辅助绕组就绪",
    "aux_ua": "SUPIC · 辅源实际电流",
    "vcc_load_ua": "SUPIC · 芯片耗流",
    "llc_bus_w": "LLC · 母线总耗功",
    "llc_input_a": "LLC · 母线均值电流",
    "llc_pwl_w": "LLC · 谐振级输入功率",
    "llc_output_w": "LLC · 负载功率",
    "llc_vout_v": "LLC · 输出电压",
    "llc_ir_a": "LLC · 谐振电流",
    "llc_vcr_v": "LLC · 谐振电容电压",
    "llc_im_a": "LLC · 励磁电流",
    "llc_vco_v": "LLC · 输出电容电压",
    "llc_primary_v": "LLC · 变压器原边电压",
    "llc_aux_open_v": "LLC · 辅绕组开路电压",
    "llc_bridge_v": "LLC · 半桥激励",
    "llc_rectifier_mode": "LLC · 整流状态",
    "llc_tbprd": "LLC · TBPRD 实际装载",
    "llc_tbprd_shadow": "LLC · TBPRD 影子值",
    "llc_pwm_hz": "LLC · 开关频率",
    "vcc_held_v": "SUPIC · 交换窗起始 VCC",
    "aux_charge_pc": "SUPIC · 窗内辅助充电量",
    "aux_current_ua": "SUPIC · 绕组整流平均电流",
    "soft_start_done": "LLC · 软启动完成",
    "llc_adc_code": "LLC · 输出电压 ADC 码",
    "aux_rectifier_mode": "LLC · 辅助整流状态",
    "adc_code": "LLC · 输出电压 ADC 码",
    "adc_input_v": "LLC · ADC 采样电压",
    "voltage_u": "LLC · 电压 PI",
    "soft_start_u": "LLC · 软启动上限",
    "selected_u": "LLC · 实际选用控制量",
    "shadow_tbprd": "LLC · TBPRD 影子值",
    "active_tbprd": "LLC · TBPRD 实际装载",
    "ac_divider_v": "AC 分压 · 运放输入",
    "ntc_node_v": "OTP · D9 阴极电压",
    "vac_adc_hold": "VAC ADC · 保持",
    "vac_amp_v": "AC 采样 · 运放输出",
    "snsmains_v": "SNSMAINS · 共享引脚电压",
    "ac_peak_complete": "AC 峰值确认",
    "i_ntc_enable": "I_NTC_ENABLE · 注流",
    "otp_observe": "OTP · 比较器观察",
    "otp_comparator_high": "OTP · 比较器原始输出",
    "otp_valid": "OTP · 结果有效",
    "otp_high": "OTP · 过温结果",
    "otp_sequence": "OTP · 结果序号",
    "rect_v": "VRECT · 整流电压",
    "vrect_v": "VRECT · 整流电压",
    "bus_v": "VBUS · 母线电压",
    "voltage_ref_v": "VBUS REF · 母线给定",
    "il_a": "IL SENSE · 电流传感器",
    "il_sense_a": "IL SENSE · 电流传感器",
    "inductor_state_a": "IL · 电感电流",
    "il_filtered_a": "IL FILTERED · 滤波电感电流",
    "iin_a": "IAC · 交流输入电流",
    "average_ref_a": "IREF · 平均电流给定",
    "icoss_a": "ICOSS · 器件电容电流",
    "precharge_a": "预充支路电流",
    "rect_cap_state_v": "整流侧电容状态",
    "coss_cap_state_v": "Coss 电容状态",
    "vds_v": "VDS · 开关漏源电压",
    "vds_slope_v_s": "dVDS/dt · 漏源电压变化率",
    "gate": "PWM · 逻辑门极",
    "logic_gate": "PWM · 逻辑门极",
    "gate_filtered": "PWM · 滤波门极",
    "channel": "MOSFET · 沟道状态",
    "period_counts": "PWM · 周期计数",
    "dach_shadow": "DACH · 影子寄存器",
    "dacl_shadow": "DACL · 影子寄存器",
    "dach_active": "DACH · 生效值",
    "dacl_active": "DACL · 生效值",
    "cmd_dach": "DACH · 命令值",
    "cmd_dacl": "DACL · 命令值",
    "pi_pu": "PI · 标幺输出",
    "pi_integral_v": "PI · 积分项",
    "fault": "故障码",
    "load_w": "PLOAD · 负载功率",
    "load_cmd_w": "PLOAD REF · 负载给定",
}
ANALOG_COLUMNS = {
    "vac_v", "rect_v", "vrect_v", "bus_v", "il_a", "il_sense_a",
    "inductor_state_a", "iin_a", "vds_v", "vds_slope_v_s", "icoss_a",
    "precharge_a", "load_w", "load_cmd_w", "rect_cap_state_v", "coss_cap_state_v",
    "gate_filtered", "il_filtered_a", "snsmains_v", "ac_divider_v", "vac_amp_v", "ntc_node_v",
}
CASE_LABELS = {
    "bridge-halfsecond/simscape": "500 ms · Simscape",
    "bridge-halfsecond/native": "500 ms · 原生闭环",
    "bridge-closed-native/common": "125 ms · 原生闭环",
    "bridge-closed-native/tight": "125 ms · 原生闭环（密步长）",
    "bridge-closed-simscape": "125 ms · Simscape",
    "bridge-closed-simscape/tight-full": "125 ms · Simscape（密步长）",
    "startup-125ms": "125 ms · 原生启动",
}


EIGHT_PANES = (
    ("wave.bus_v", "wave.voltage_ref_v"), ("wave.inductor_state_a",),
    ("wave.vac_v",), ("wave.iin_a",),
    ("wave.vds_v",), ("gate_edges.logic_gate",),
    ("frames.pi_pu",), ("frames.fault",),
)
FULL_NATIVE = ("wave.bus_v", "wave.inductor_state_a", "wave.iin_a", "gate_edges.logic_gate")
FULL_REF = ("bus_v.bus_v", "il_a.il_a", "iin_a.iin_a", "gate_edges.logic_gate")
DETAIL = ("switching.vds_v", "switching.inductor_state_a", "switching.iin_a", "gate_edges.logic_gate")
BINARY_COLUMNS = frozenset((
    "logic_gate", "gate", "channel", "ac_peak_complete", "i_ntc_enable",
    "otp_observe", "otp_comparator_high", "otp_valid", "otp_high", "vac_adc_hold",
    "digital_por", "hv_request", "hv_off", "pfc_permit", "suphs_request",
    "suphs_ready", "llc_permit", "llc_packet", "aux_ready", "above_rating", "llc_enable", "soft_start_done",
))
DAC_UNITS = {
    f"{prefix}{dac}{suffix}": "count"
    for prefix in ("", "cmd_", "fb_")
    for dac in ("dach", "dacl")
    for suffix in ("", "_shadow", "_active")
}


SUPPLY_UNITS = {"hv_actual_ua": "µA", "aux_ua": "µA", "vcc_load_ua": "µA",
                "llc_input_j": "J", "llc_tbprd": "count", "aux_current_ua": "µA",
                "aux_charge_pc": "pC", "llc_adc_code": "count", "adc_code": "count",
                "llc_tbprd_shadow": "count", "active_tbprd": "count", "shadow_tbprd": "count"}


def pfc_source(path, key, group, step=False):
    analog = frozenset(ANALOG_COLUMNS) if key in ("wave", "switching") else None
    return Source(path, key, group, step=step, labels=LABELS, units={**DAC_UNITS, **SUPPLY_UNITS},
                  analog_columns=analog, binary_columns=BINARY_COLUMNS)


def csv_files(folder):
    files = {}
    if folder.is_dir():
        for path in sorted(folder.iterdir()):
            name = path.name.lower()
            if path.is_file() and name.endswith((".csv", ".csv.gz")):
                stem = name.split(".csv", 1)[0]
                if stem not in files or name.endswith(".csv"):
                    files[stem] = path
    return files


def sources_for(directory, explicit=False):
    files = csv_files(directory)
    zoom = csv_files(directory / "switching")
    sources = []
    wave = files.get("wave") or files.get("waveforms")
    if wave:
        sources.append(pfc_source(wave, "wave", NATIVE_GROUPS["wave"]))
    for key in ("frames", "supply", "llc", "llc_control", "switching", "gate_edges"):
        path = files.get(key)
        if key == "switching":
            path = zoom.get("wave") or path
        if key == "gate_edges":
            path = path or zoom.get(key)
        if path:
            sources.append(pfc_source(path, key, NATIVE_GROUPS[key], key != "switching"))
    npz = directory / "analog.npz"
    if npz.is_file():
        sources.append(pfc_source(npz, "analog", "参考波形"))
    for key, group in REFERENCE_GROUPS.items():
        if key in files:
            sources.append(pfc_source(files[key], key, group, True))
    for key, path in files.items():
        if key in ANALOG_COLUMNS:
            sources.append(pfc_source(path, key, "参考波形"))
        elif explicit and key not in NATIVE_GROUPS and key not in REFERENCE_GROUPS:
            if key in {"events", "diodes", "gate_driver"}:
                continue
            try:
                with csv_stream(path) as stream:
                    header = [field.strip() for field in next(csv.reader(stream), [])]
            except (OSError, EOFError, ValueError, csv.Error):
                continue
            if len(header) == 2 and "time_s" in header:
                sources.append(pfc_source(path, key, "参考波形"))
    return sources


def presets_for(sources, case_key):
    by_key = {source.key: source for source in sources}
    keys = FULL_NATIVE if "wave" in by_key else FULL_REF
    presets = [PagePreset("全程波形", tuple((key,) for key in keys))]
    if "supply" in by_key:
        presets.insert(0, PagePreset("SUPIC 起机与接管", (
            ("supply.vcc_v",), ("supply.bus_v",),
            ("supply.hv_actual_ua", "supply.aux_ua"), ("supply.hv_request", "supply.hv_off"),
            ("supply.suphs_request", "supply.suphs_ready"), ("supply.llc_permit", "supply.llc_packet"),
            ("supply.llc_bus_w",), ("supply.supply_stage", "supply.fault"),
        ), columns=2))
    if "llc" in by_key:
        presets.insert(0, PagePreset("PFC 与 LLC 联算", (
            ("supply.bus_v",), ("llc.llc_vout_v",),
            ("llc.llc_pwl_w", "llc.llc_output_w"), ("llc.llc_input_a",),
            ("llc.llc_ir_a",), ("llc.llc_bridge_v",),
            ("supply.vcc_v",), ("supply.aux_ua",),
        ), columns=2))
    if "llc_control" in by_key:
        presets.insert(1, PagePreset("LLC 闭环与实际 PWM 装载", (
            ("llc.llc_vout_v",), ("llc_control.adc_input_v", "llc_control.adc_code"),
            ("llc_control.voltage_u", "llc_control.soft_start_u", "llc_control.selected_u"),
            ("llc_control.shadow_tbprd", "llc_control.active_tbprd"),
            ("llc.llc_pwm_hz",), ("llc.soft_start_done",),
        ), columns=2))
        presets.insert(2, PagePreset("辅助绕组实际接管", (
            ("supply.vcc_v",), ("supply.hv_actual_ua", "llc.aux_current_ua", "supply.vcc_load_ua"),
            ("llc.aux_ready", "supply.hv_off"), ("supply.supply_stage", "supply.fault"),
        ), columns=2))
    if "switching" in by_key:
        path = by_key["switching"].path.with_name("zoom_plan.json")
        try:
            plan = json.loads(path.read_text())
            bounds = float(plan["start_s"]), float(plan["stop_s"])
        except (OSError, ValueError, KeyError, TypeError):
            pass
        else:
            presets.append(PagePreset("开关细节", tuple((key,) for key in DETAIL), bounds))
    if case_key == "bridge-halfsecond/native":
        presets.append(PagePreset("八窗总览", EIGHT_PANES, columns=2))
    return tuple(presets)


def discover(root, extra=()):
    archived = root / "build" / "cases"
    folders = []
    if archived.is_dir():
        for child in sorted(archived.iterdir()):
            if child.is_dir():
                folders.append(child)
                folders.extend(p for p in sorted(child.iterdir()) if p.is_dir() and p.name != "switching")
    build = root / "build"
    if build.is_dir():
        folders.extend(p for p in sorted(build.iterdir()) if p.is_dir() and p != archived)
    preferred = archived / "bridge-halfsecond" / "native"
    if preferred in folders:
        folders.remove(preferred)
        folders.insert(0, preferred)
    explicit = [path.expanduser().resolve() for path in extra]
    cases = OrderedDict()
    visited = set()
    for folder in [*folders, *explicit]:
        folder = folder.resolve()
        if folder in visited:
            continue
        visited.add(folder)
        sources = sources_for(folder, explicit=folder in explicit)
        if not sources and folder in explicit:
            raise ValueError(f"no waveform records found in {folder}")
        if not sources:
            continue
        if folder.is_relative_to(archived):
            key = folder.relative_to(archived).as_posix()
        elif folder.is_relative_to(build):
            key = folder.relative_to(build).as_posix()
        else:
            key = folder.name
        label = CASE_LABELS.get(key, key)
        case_id = key
        occurrence = 2
        while case_id in cases:
            case_id = f"{key}-{occurrence}"
            occurrence += 1
        cases[case_id] = Case(case_id, label, sources, presets_for(sources, key))
    return cases
