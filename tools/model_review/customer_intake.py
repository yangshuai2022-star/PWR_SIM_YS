"""Capture exactly what a customer agent presented for review."""

import hashlib
import json
import os
import re
import shutil
import tempfile
from pathlib import Path

from .workbench_io import write_json

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = "customer-intake.json"
CONFIG = "01_sim_config.json"
SCHEMA = "sim_ys.customer-intake.v1"
STATUSES = {"observed", "derived", "default", "unknown"}


def blank(name):
    return dict(
        schema=SCHEMA,
        name=name,
        scenario="",
        model_source="03_user_plant.c",
        controller_source="02_user_controller.h",
        model_function="plant_rhs_jac",
        controller_function="USER_CTRL_Run",
        output_signal="vout_v",
        schematic_png="",
        extra_sources=[],
        headers=[],
        include_dirs=[],
        materials=[],
        topology={"id": "", "label": "", "source": "", "nets": []},
        parameter_evidence={},
        initial_conditions=[],
        code_bindings=[],
        control_connections=[],
        open_questions=[],
    )


def _local_path(project, relative, directory=False):
    if (
        not isinstance(relative, str)
        or not relative
        or Path(relative).is_absolute()
        or ".." in Path(relative).parts
    ):
        raise ValueError(f"需要工程内的相对路径：{relative!r}")
    path = (project / relative).resolve()
    if not path.is_relative_to(project) or not (
        path.is_dir() if directory else path.is_file()
    ):
        raise ValueError(f"工程中找不到此{'目录' if directory else '文件'}：{relative}")
    return path


def _string(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"缺少{label}")
    return value


def _records(items, required, label):
    if not isinstance(items, list):
        raise ValueError(label + "应为列表")
    for item in items:
        if not isinstance(item, dict) or not required <= item.keys():
            raise ValueError(label + "字段不完整")
        for key in required - {"value", "ports", "unit"}:
            _string(item[key], label + " " + key)
        if "status" in required and item["status"] not in STATUSES:
            raise ValueError(label + "的依据类别无效")


def manifest(project, config):
    data = blank(config.get("project_name") or project.name)
    file = project / MANIFEST
    if file.exists():
        raw = json.loads(file.read_text(encoding="utf-8"))
        if (
            not isinstance(raw, dict)
            or raw.get("schema") != SCHEMA
            or raw.keys() - data.keys()
        ):
            raise ValueError("接入清单格式或字段无效，请从 init 模板开始")
        data.update(raw)
    _string(data["name"], "模型名称")
    if not isinstance(data["scenario"], str):
        raise ValueError("工况说明应为文本")
    _string(data["output_signal"], "WFS 观察通道")
    for k in ("model_function", "controller_function"):
        if not re.fullmatch(r"[A-Za-z_]\w*", data[k], re.ASCII):
            raise ValueError(f"{k} 需要 C 函数名")
    for k in ("headers", "extra_sources", "include_dirs", "open_questions"):
        if not isinstance(data[k], list) or not all(
            isinstance(v, str) and v.strip() for v in data[k]
        ):
            raise ValueError(k + " 需要非空字符串组成的列表")
    for directory in data["include_dirs"]:
        _local_path(project, directory, directory=True)
    _records(
        data["code_bindings"],
        {"role", "function", "inputs", "outputs", "source"},
        "源码绑定说明",
    )
    _records(data["materials"], {"id", "label", "location"}, "资料索引")
    _records(data["control_connections"], {"from", "to", "signal"}, "控制信号连线")
    functions = {item["function"] for item in data["code_bindings"]}
    for edge in data["control_connections"]:
        if edge["from"] not in functions or edge["to"] not in functions:
            raise ValueError("控制信号连线两端都需要在 code_bindings 中登记对应函数")
    _records(
        data["initial_conditions"],
        {"name", "value", "unit", "source", "status"},
        "初始状态",
    )
    topology = data["topology"]
    if (
        not isinstance(topology, dict)
        or not {"id", "label", "nets", "source"} <= topology.keys()
    ):
        raise ValueError("拓扑声明需要 id、label、source 和 nets")
    _records(topology["nets"], {"net", "ports"}, "电气连接")
    used_ports = set()
    used_nets = set()
    for net in topology["nets"]:
        if (
            not isinstance(net["ports"], list)
            or not net["ports"]
            or not all(isinstance(p, str) and p.strip() for p in net["ports"])
        ):
            raise ValueError("每条网络需要明确的器件端口")
        if net["net"] in used_nets or used_ports.intersection(net["ports"]):
            raise ValueError("网络或引脚重复归属，请合并同一网络并核对端口接线")
        used_ports.update(net["ports"])
        used_nets.add(net["net"])
    if topology["nets"] and not (topology["label"] and topology["source"]):
        raise ValueError("请给申报的接线填写拓扑名称和依据")
    evidence = data["parameter_evidence"]
    if not isinstance(evidence, dict):
        raise ValueError("参数依据需要按配置字段路径填写")
    for field, entry in evidence.items():
        value = config
        for key in field.split("."):
            if not isinstance(value, dict) or key not in value:
                raise ValueError("参数依据指向不存在的配置字段：" + field)
            value = value[key]
        _records([entry], {"status", "source"}, "参数依据")
    return data


def engine_digest():
    h = hashlib.sha256()
    for directory in (
        "core",
        "devices",
        "control",
        "peripherals",
        "include",
        "sil_abi",
    ):
        for file in sorted((ROOT / directory).rglob("*")):
            if file.suffix in (".c", ".h"):
                h.update(
                    str(file.relative_to(ROOT)).encode() + b"\0" + file.read_bytes()
                )
    for file in [
        ROOT / "tools/analyze_wfs.py",
        ROOT / "tools/validate_user_config.py",
        Path(__file__).with_name("project_drawing.py"),
        *sorted(Path(__file__).parent.glob("customer_*.py")),
    ]:
        h.update(file.name.encode() + b"\0" + file.read_bytes())
    return h.hexdigest()


def draft(project, output):
    from .customer_review import write_review
    from .customer_page import write_page

    project = project.resolve()
    config_bytes = _local_path(project, CONFIG).read_bytes()
    config = json.loads(config_bytes)
    if not isinstance(config, dict):
        raise ValueError("模型配置需要 JSON 对象")
    binding = manifest(project, config)
    names = [
        CONFIG,
        binding["model_source"],
        binding["controller_source"],
        *binding["extra_sources"],
        *binding["headers"],
    ]
    for k, allowed in (("model_source", {".c"}), ("controller_source", {".c", ".h"})):
        if Path(binding[k]).suffix not in allowed:
            raise ValueError(k + " 文件类型错误")
    if any(Path(n).suffix != ".c" for n in binding["extra_sources"]):
        raise ValueError("extra_sources 只能列出 C 源文件")
    if any(Path(n).suffix != ".h" for n in binding["headers"]):
        raise ValueError("headers 只能列出 C 头文件")
    drawing = binding["schematic_png"]
    if drawing:
        if not isinstance(drawing, str) or Path(drawing).suffix.lower() != ".png":
            raise ValueError("请将客户原理图页导出为 PNG，填入工程内相对路径")
        names.append(drawing)
    if any(Path(n).as_posix() != n for n in names):
        raise ValueError("文件名须使用规范的工程相对路径")
    files = {
        n: (config_bytes if n == CONFIG else _local_path(project, n).read_bytes())
        for n in sorted(set(names))
    }
    if drawing and not files[drawing].startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("原理图文件缺少 PNG 标识")
    hashes = {n: hashlib.sha256(v).hexdigest() for n, v in files.items()}
    digest = engine_digest()
    rev = hashlib.sha256(
        json.dumps(
            [binding, hashes, digest],
            sort_keys=True,
            ensure_ascii=False,
            allow_nan=False,
        ).encode()
    ).hexdigest()
    revisions = output / "reviews"
    revisions.mkdir(parents=True, exist_ok=True)
    folder = revisions / rev
    with tempfile.TemporaryDirectory(dir=revisions) as temp:
        stage = Path(temp) / "draft"
        snapshot = stage / "snapshot"
        snapshot.mkdir(parents=True)
        for name, content in files.items():
            path = snapshot / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        for name in binding["include_dirs"]:
            (snapshot / name).mkdir(parents=True, exist_ok=True)
        write_json(snapshot / MANIFEST, binding)
        review = write_review(snapshot, stage, binding, rev)
        write_page(stage, review, binding)
        if not folder.exists():
            try:
                stage.rename(folder)
            except OSError:
                if not folder.is_dir():
                    raise
        # Compilation uses the reviewed bytes, including on repeated runs.
        for name, sha in hashes.items():
            if (
                hashlib.sha256((folder / "snapshot" / name).read_bytes()).hexdigest()
                != sha
            ):
                raise ValueError("已保存的模型快照发生变化，请选择新的输出目录重新送审")
        if json.loads((folder / "snapshot" / MANIFEST).read_text()) != binding:
            raise ValueError("快照的接入清单与送审版本不一致")
        if (
            stage.exists()
            and (stage / "review.html").read_bytes()
            != (folder / "review.html").read_bytes()
        ):
            raise ValueError(
                "已保存的审阅页与模型快照不一致，请重新生成送审页到新的输出目录"
            )
    return rev, folder, binding, review


def blocking_items(review, binding):
    items = list(binding["open_questions"])
    if review["topology"]["status"] == "unknown":
        items.append("请 Agent 根据原理图或模型源码补齐拓扑和端口接线")
    if (
        review["effective"]["status"] == "unverified"
        and not binding["initial_conditions"]
    ):
        items.append("请 Agent 从自定义模型的启动代码摘录初始状态及其依据")
    items.extend(
        k for k, v in binding["parameter_evidence"].items() if v["status"] == "unknown"
    )
    items.extend(
        v["name"] for v in binding["initial_conditions"] if v["status"] == "unknown"
    )
    items.extend(review.get("blocking_issues", []))
    return list(dict.fromkeys(items))


def publish(folder, revision, library):
    from .workbench_io import existing_url

    parent = library.resolve() / ".workbench" / "customer-reviews"
    parent.mkdir(parents=True, exist_ok=True)
    page = parent / (revision + ".html")
    with tempfile.NamedTemporaryFile(dir=parent, delete=False) as temp:
        stage = Path(temp.name)
        with (folder / "review.html").open("rb") as source:
            shutil.copyfileobj(source, temp)
    try:
        os.replace(stage, page)
    finally:
        stage.unlink(missing_ok=True)
    meta = json.loads((folder / "review.json").read_text())
    write_json(
        parent / (revision + ".json"),
        dict(name=meta["identity"]["name"], revision=revision),
    )
    url = existing_url(parent.parent)
    return url + "customer-reviews/" + revision if url else str(page)
