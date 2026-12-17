"""Persist reviewed revisions and associate results with the confirmed model."""
import json
import math
import os
import re
import threading
import uuid
from pathlib import Path

from .workbench_io import Conflict, write_json
from .model import DEFAULTS, FIELDS, PROJECT, ROOT, SCHEMA, WIRING, fixed_settings, fingerprint, revision, validate


def source_index():
    plant = PROJECT / "03_user_plant.c"
    dsp = ROOT / "peripherals/dsp_subsystem.c"
    pi = ROOT / "control/compensators/pi_pif_pid.c"
    files = {
        plant: ["main", "plant_rhs_jac", "plant_signals", "mosfet_params", "eval_vout", "fast_adc_isr",
                "slow_timer_isr", "plant_guards", "plant_mode", "on_sample", "on_diag"],
        ROOT / "devices/power/mosfet_switch.c": [
            "sim_mosfet_channel_g", "sim_mosfet_body_current", "sim_mosfet_body_guard"],
        PROJECT / "02_user_controller.h": ["USER_CTRL_Run", "USER_CTRL_Reset"],
        dsp: ["dsp_adc_read_phys", "dsp_pwm_set_pcmd", "dsp_adc_bind_int", "dsp_sim_run",
              "dsp_pwm_config", "dsp_adc_config_soc"],
        pi: ["sim_pi_step", "sim_pi_init"],
    }
    sources = {}
    for f, names in files.items():
        rows = f.read_text(encoding="utf-8").splitlines()
        for n in names:
            pattern = re.compile(r"^(?:static\s+)?(?:inline\s+)?\w+\s+" + n + r"\(")
            start = next((i for i, row in enumerate(rows) if pattern.match(row)), None)
            if start is None:
                continue
            end = next((i for i in range(start+1, len(rows)) if rows[i].startswith("}")), len(rows)-1)
            sources[n] = dict(path=f.relative_to(ROOT).as_posix(), line=start+1,
                              excerpt="\n".join(rows[start:end+1]))
    return sources


def acceptance(config, result):
    m = result["metrics"]
    entry = "sim_pi_step" if config["controller"] == "pi" else "USER_CTRL_Run"
    calls = result["calls"]
    checks = []

    def add(label, ok, value, expected):
        checks.append(dict(label=label, passed=bool(ok), value=value, expected=expected))

    v = m["mean_v"]
    target = config["vref_v"]
    add("窗口均值稳压", abs(v-target) <= target*.01, f"{v:.6g} V", f"{target:g} V ±1%")
    add("ADC 中断超时", m["overruns"] == 0, str(m["overruns"]), "0 次")
    add("门极重叠样本", m["shoot_through_samples"] == 0, str(m["shoot_through_samples"]), "0 个")
    add("一次性过流锁存", m["ost"] == 0, str(int(m["ost"])), "0")
    observed = m.get("switching_freq_hz")
    expected = 1e6 / m["pwm_period_us"]
    add("窗口开关频率", observed is not None and math.isclose(observed, expected, rel_tol=.02),
        "可测边沿不足" if observed is None else f"{observed/1000:.4g} kHz",
        f"{expected/1000:.4g} kHz ±2%")
    n = calls.get(entry, 0)
    add("控制器与快 ISR 调用", n > 0 and n == calls.get("fast_adc_isr") == calls.get("dsp_pwm_set_pcmd"),
        f"{entry} × {n}", "每次快 ISR 调用一次控制器并提交一次 PWM 命令")
    return checks


class Workspace:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.writer = (self.root / ".writer").open("a+b")
        try:
            if os.name == "nt":
                import msvcrt
                self.writer.seek(0)
                msvcrt.locking(self.writer.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.writer, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.writer.close()
            raise Conflict("此工作区已由另一进程打开。请使用已有页面或另选 --workspace。") from exc
        self.db = self.root / "review.json"
        self.result = None
        self.run_dir = None
        self.status = "idle"
        self.error = ""
        saved = json.loads(self.db.read_text(encoding="utf-8")) if self.db.is_file() else {}
        if saved and saved.get("schema") != SCHEMA:
            raise ValueError("此工作区的存档版本无法识别")
        self.config = validate(saved.get("config", DEFAULTS))
        self.impl = fingerprint()
        self.rev = revision(self.config, self.impl)
        self.confirmation = saved.get("confirmation") if saved.get("revision") == self.rev else None
        if self.confirmation and saved.get("result_id"):
            d = self.root / "runs" / uuid.UUID(saved["result_id"]).hex
            res = json.loads((d / "result.json").read_text(encoding="utf-8"))
            if res["revision"] != self.rev:
                raise ValueError("运行记录与已确认的模型不一致")
            self.result, self.run_dir = res, d
        self.sources = source_index()
        self.persist()

    def persist(self):
        write_json(self.db, dict(schema=SCHEMA, config=self.config, revision=self.rev,
                                 confirmation=self.confirmation, result_id=self.run_dir.name if self.run_dir else None))

    def refresh(self):
        new = fingerprint()
        if new != self.impl:
            self.impl = new
            self.rev = revision(self.config, new)
            self.confirmation = self.result = self.run_dir = None
            self.sources = source_index()
            self.persist()

    def state(self):
        with self.lock:
            self.refresh()
            return dict(schema=SCHEMA, config=self.config, fields=FIELDS, wiring=WIRING, revision=self.rev,
                        confirmed=bool(self.confirmation), confirmation=self.confirmation, status=self.status,
                        error=self.error, result=self.result, sources=self.sources, fixed=fixed_settings())

    def check(self, rev):
        self.refresh()
        if self.status == "running":
            raise Conflict("仿真正在运行")
        if self.rev != rev:
            raise Conflict("页面版本已过期，重新载入后核对当前参数和接线")

    def save(self, config, rev):
        clean = validate(config)
        with self.lock:
            self.check(rev)
            if clean != self.config:
                self.config = clean
                self.rev = revision(clean, self.impl)
                self.result = self.run_dir = self.confirmation = None
                self.status, self.error = "idle", ""
                self.persist()

    def confirm(self, rev, actor):
        with self.lock:
            self.check(rev)
            self.confirmation = dict(revision=rev, via=actor)
            self.persist()

    def start(self, rev, background=True):
        with self.lock:
            self.check(rev)
            if not self.confirmation:
                raise Conflict("请先核对并确认本版接线与参数")
            self.status, self.error = "running", ""
            cfg = self.config.copy()
            proof = self.confirmation.copy()
        if background:
            threading.Thread(target=self.execute, args=(cfg, proof), daemon=True).start()
        else:
            self.execute(cfg, proof)

    def execute(self, cfg, proof):
        folder = self.root / "runs" / uuid.uuid4().hex
        try:
            from .run_buck import run
            folder.mkdir(parents=True)
            evidence = run(cfg, folder)
            for k in ("wfs_path", "analysis_path"):
                actual = Path(evidence[k])
                if not actual.is_absolute():
                    actual = folder / actual
                evidence[k] = actual.resolve().relative_to(folder).as_posix()
                if not (folder / evidence[k]).is_file():
                    raise ValueError("仿真输出文件缺失")
            checks = acceptance(cfg, evidence)
            evidence.update(revision=proof["revision"], checks=checks, passed=all(c["passed"] for c in checks),
                            confirmation=proof)
            with self.lock:
                self.refresh()
                if self.rev != proof["revision"]:
                    raise Conflict("运行期间模型源文件发生变化，此结果不再对应确认版本")
                write_json(folder / "result.json", evidence)
                self.result, self.run_dir = evidence, folder
                self.status = "idle"
                self.persist()
        except Exception as exc:
            with self.lock:
                self.result = self.run_dir = None
                self.status, self.error = "error", str(exc)
                self.persist()

    def artifact(self, key, *, revision=None):
        with self.lock:
            if revision is None:
                self.refresh()
            else:
                self.check(revision)
            if not self.result:
                raise ValueError("当前版本尚无结果")
            return self.run_dir / self.result[key]
