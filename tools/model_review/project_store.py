"""Isolated customer projects and revision-bound simulation artifacts."""

import hashlib
import json
import os
import re
import threading
import uuid
from functools import lru_cache
from pathlib import Path

from .projects import PRESETS, ROOT, SCHEMA, fields, preset, validate, validate_name
from .workbench_io import Conflict, write_json

PROJECT_FILE = "project.json"
TARGET = ROOT / "user_config/projects/workbench_reference"


def model_sources():
    paths = [
        Path(__file__).with_name(f)
        for f in (
            "projects.py",
            "switching.py",
            "frequency.py",
            "project_drawing.py",
            "workbench_io.py",
        )
    ]
    paths.extend(TARGET.glob("0[23]*"))
    paths.append(ROOT / "tools/analyze_wfs.py")
    paths.append(ROOT / "power_control_tools/fra/analysis.py")
    for folder in ("core", "peripherals", "devices", "control", "include"):
        paths.extend(p for p in (ROOT / folder).rglob("*") if p.suffix in (".c", ".h"))
    return sorted(p for p in paths if p.is_file())


@lru_cache(maxsize=4)
def _implementation(stamps):
    h = hashlib.sha256()
    for path, _, _ in stamps:
        h.update(str(path.relative_to(ROOT)).encode() + b"\0" + path.read_bytes())
    return h.hexdigest()


def revision(project):
    stamps = []
    for path in model_sources():
        st = path.stat()
        stamps.append((path, st.st_mtime_ns, st.st_size))
    raw = json.dumps(
        project,
        ensure_ascii=False,
        sort_keys=True,
        allow_nan=False,
        separators=(",", ":"),
    )
    return hashlib.sha256((_implementation(tuple(stamps)) + raw).encode()).hexdigest()


@lru_cache(maxsize=32)
def source_entries(functions, implementation):
    locations = {}
    paths = sorted(TARGET.glob("*.c")) + sorted(TARGET.glob("*.h"))
    paths.extend(sorted((ROOT / "peripherals").glob("*.c")))
    paths += [
        ROOT / "control/compensators/pi_pif_pid.c",
        ROOT / "core/mna/mna_circuit.c",
    ]
    for path in paths:
        data = path.read_text(encoding="utf-8")
        for fn in functions:
            if fn in locations:
                continue
            match = re.search(
                r"^(?:static\s+)?(?:inline\s+)?\w+[ \t*]+(?:SIM_YS_CALL[ \t]+)?"
                + re.escape(fn)
                + r"\([^;{}]*\)\s*\{.*?^\}",
                data,
                re.M | re.S,
            )
            if match:
                locations[fn] = dict(
                    path=str(path.relative_to(ROOT)),
                    line=data.count("\n", 0, match.start()) + 1,
                    excerpt=match.group(),
                )
    return locations


class ProjectLibrary:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.metadata = self.root / ".workbench"
        self.metadata.mkdir(exist_ok=True)
        self.writer = (self.metadata / "writer.lock").open("a+b")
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
            raise Conflict("此工程库已在另一个工作台打开") from exc
        self.lock = threading.RLock()
        self.jobs = {}
        for key in PRESETS:
            if not (self.root / key).exists():
                self._create(key, preset(key))

    def _folder(self, key):
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", key):
            raise ValueError("工程标识无效")
        path = self.root / key
        if path.is_symlink() or not (path / PROJECT_FILE).is_file():
            raise ValueError("找不到工程")
        return path

    def _create(self, key, project):
        folder = self.root / key
        folder.mkdir()
        write_json(folder / PROJECT_FILE, validate(project))

    def create(self, preset_id, name, project=None):
        with self.lock:
            p = validate(project) if project is not None else preset(preset_id)
            p["name"] = validate_name(name if name is not None else p["name"])
            key = "project-" + uuid.uuid4().hex[:12]
            self._create(key, p)
            return self.state(key)

    def catalog(self):
        with self.lock:
            projects = []
            for path in sorted(self.root.glob("*/" + PROJECT_FILE)):
                if path.parent.is_symlink():
                    continue
                try:
                    p = json.loads(path.read_text(encoding="utf-8"))
                    if not isinstance(p, dict) or p.get("schema") != SCHEMA:
                        continue
                    p = validate(p)
                except (ValueError, TypeError, OSError):
                    projects.append(
                        dict(
                            id=path.parent.name,
                            name=path.parent.name + "（配置需修正）",
                            topology="",
                            control="",
                        )
                    )
                    continue
                projects.append(
                    dict(
                        id=path.parent.name,
                        **{k: p[k] for k in ("name", "topology", "control")},
                    )
                )
            return dict(
                projects=projects,
                presets=[dict(id=k, name=v[0]) for k, v in PRESETS.items()],
                default_id="buck_voltage",
            )

    def _load(self, key):
        folder = self._folder(key)
        project = validate(json.loads((folder / PROJECT_FILE).read_text(encoding="utf-8")))
        rev = revision(project)
        out = folder / "out"
        out.mkdir(exist_ok=True)
        record = out / "review.json"
        meta = json.loads(record.read_text(encoding="utf-8")) if record.exists() else {}
        if meta.get("revision") != rev:
            meta = dict(revision=rev, confirmed=False)
        if meta.get("pending_run") and key not in self.jobs:
            meta.pop("pending_run")
            meta["error"] = "上一次仿真被中断，可以按原确认配置重新运行"
            write_json(record, meta)
        return project, rev, out, meta

    def state(self, key):
        with self.lock:
            p, rev, out, meta = self._load(key)
            status = (
                "running"
                if key in self.jobs
                else "error"
                if meta.get("error")
                else "idle"
            )
            result = None
            if meta.get("run_id"):
                result = json.loads(
                    (out / "runs" / meta["run_id"] / "result.json").read_text(encoding="utf-8")
                )
            component_sources = {
                e["id"]: "sim_ys_ckt_add_" + e["type"] for e in p["elements"]
            }
            fns = tuple(
                dict.fromkeys(
                    [
                        "main",
                        "configure_dsp",
                        "dsp_ckt_load_netlist_json",
                        *component_sources.values(),
                        *(n["fn"] for n in p["control_graph"]["nodes"]),
                    ]
                )
            )
            return dict(
                id=key,
                project=p,
                revision=rev,
                confirmed=meta["confirmed"],
                status=status,
                error=meta.get("error", ""),
                result=result,
                fields=fields(p),
                sources=source_entries(fns, rev),
                component_sources=component_sources,
            )

    def action(self, key, action, rev, project=None, background=True):
        with self.lock:
            p, current, out, meta = self._load(key)
            if current != rev:
                raise Conflict("模型或分析设置已更新，请重新载入并确认")
            if key in self.jobs:
                raise Conflict("本工程正在仿真")
            if action == "save":
                updated = validate(project)
                if updated != p:
                    write_json(self._folder(key) / PROJECT_FILE, updated)
                    write_json(
                        out / "review.json",
                        dict(revision=revision(updated), confirmed=False),
                    )
            elif action == "confirm":
                meta["confirmed"] = True
                write_json(out / "review.json", meta)
            elif action == "run":
                if not meta["confirmed"]:
                    raise Conflict("请先确认模型和本次分析的注入点、测量点")
                run_id = uuid.uuid4().hex
                self.jobs[key] = run_id
                meta["pending_run"] = run_id
                meta.pop("run_id", None)
                meta.pop("error", None)
                write_json(out / "review.json", meta)
                if background:
                    threading.Thread(
                        target=self._run, args=(key, p, rev, out, run_id), daemon=True
                    ).start()
                else:
                    self._run(key, p, rev, out, run_id)
            else:
                raise ValueError("未知操作")
            return self.state(key)

    def _run(self, key, project, rev, out, run_id):
        folder = out / "runs" / run_id
        try:
            folder.mkdir(parents=True)
            write_json(folder / PROJECT_FILE, project)
            if project["analysis"]["domain"] == "frequency":
                from .frequency import run_frequency

                result = run_frequency(project, folder)
            else:
                from .switching import run_time

                result = run_time(project, folder)
            if not isinstance(result.get("passed"), bool) or not result.get(
                "artifacts"
            ):
                raise ValueError("仿真适配器缺少验收结果或输出文件")
            for name in result["artifacts"].values():
                artifact = (folder / name).resolve()
                if not artifact.is_relative_to(folder) or not artifact.is_file():
                    raise ValueError("仿真返回的文件无效")
            result.update(domain=project["analysis"]["domain"], revision=rev)
            write_json(folder / "result.json", result)
            record = dict(revision=rev, confirmed=True, run_id=run_id)
        except Exception as error:
            record = dict(revision=rev, confirmed=True, error=str(error))
        with self.lock:
            try:
                if self._load(key)[1] == rev:
                    write_json(out / "review.json", record)
            finally:
                self.jobs.pop(key, None)

    def artifact(self, key, name, rev=None):
        with self.lock:
            _, current, out, meta = self._load(key)
            if rev is not None and rev != current:
                raise Conflict("该结果的模型版本已更新")
            if key in self.jobs or not meta.get("run_id"):
                raise Conflict("该版本还没有完成仿真")
            folder = out / "runs" / meta["run_id"]
            result = json.loads((folder / "result.json").read_text(encoding="utf-8"))
            if name not in result["artifacts"]:
                raise ValueError("此工况没有该文件")
            path = (folder / result["artifacts"][name]).resolve()
            if not path.is_relative_to(folder) or not path.is_file():
                raise ValueError("结果文件无效")
            return path
