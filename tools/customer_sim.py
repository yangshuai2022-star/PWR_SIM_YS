#!/usr/bin/env python3
"""Review a customer's source integration once, then run that exact configuration."""

import argparse
import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from model_review.customer_intake import MANIFEST, blank, blocking_items, draft, publish
from model_review.workbench_io import write_json


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("init", "review", "run"))
    parser.add_argument("project", type=Path, help="客户工程目录")
    parser.add_argument(
        "--output",
        type=Path,
        help="审阅快照与运行记录目录，默认为工程内 out/customer-sim",
    )
    parser.add_argument(
        "--workbench", type=Path, help="发布只读审阅页到此本地工作台工程库"
    )
    parser.add_argument(
        "--accept-revision", help="Agent 在用户确认后传入已展示的完整版本号"
    )
    args = parser.parse_args()
    project = args.project.resolve()
    if not project.is_dir():
        parser.error("找不到工程目录")
    if args.action == "init":
        config = json.loads((project / "01_sim_config.json").read_text())
        path = project / MANIFEST
        with path.open("x", encoding="utf-8") as f:
            json.dump(
                blank(config.get("project_name") or project.name),
                f,
                ensure_ascii=False,
                indent=2,
            )
            f.write("\n")
        print(path)
        return 0
    output = (args.output or project / "out/customer-sim").resolve()
    rev, folder, binding, review = draft(project, output)
    summary = dict(
        revision=rev,
        review_html=str(folder / "review.html"),
        review_json=str(folder / "review.json"),
        questions=blocking_items(review, binding),
    )
    if args.workbench:
        summary["workbench"] = publish(folder, rev, args.workbench)
    if args.action == "review":
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0
    if args.accept_revision is not None and args.accept_revision != rev:
        raise ValueError(
            "模型、配置、源码或接入说明已变化；请向用户展示最新审阅页。当前版本 " + rev
        )
    if summary["questions"]:
        raise ValueError(
            "送审清单尚有待补信息："
            + "；".join(summary["questions"])
            + "。见 "
            + summary["review_html"]
        )
    approval = folder / "confirmation.json"
    accepted = (
        approval.is_file() and json.loads(approval.read_text()).get("revision") == rev
    )
    if not accepted:
        if args.accept_revision != rev:
            if not sys.stdin.isatty():
                print(
                    json.dumps(
                        {**summary, "status": "awaiting_confirmation"},
                        ensure_ascii=False,
                        indent=2,
                    )
                )
                return 2
            print(
                "请核对工作台送审页：", summary.get("workbench", summary["review_html"])
            )
            if input("确认此版本并开始仿真？ [y/N] ").strip().lower() not in (
                "y",
                "yes",
                "是",
                "确认",
            ):
                return 2
        write_json(
            approval,
            dict(
                revision=rev,
                via="agent_revision" if args.accept_revision else "terminal",
            ),
        )
    from model_review.customer_build import build_and_run

    run_dir = output / "runs" / uuid.uuid4().hex
    run_dir.mkdir(parents=True)
    try:
        result = build_and_run(folder / "snapshot", run_dir, binding)
        result.update(revision=rev, run_directory=str(run_dir))
    except Exception as exc:
        write_json(
            run_dir / "result.json", dict(revision=rev, status="error", error=str(exc))
        )
        raise ValueError(f"仿真未通过：{exc}。运行记录 {run_dir}") from exc
    write_json(run_dir / "result.json", result)
    print(
        json.dumps(
            {
                **summary,
                "status": "completed",
                "result_json": str(run_dir / "result.json"),
                "wfs": result["wfs_path"],
                "output_signal": binding["output_signal"],
                "runtime_functions": result["evidence"]["runtime_functions"],
                "runtime_calls": result["evidence"]["runtime_calls"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, RuntimeError) as error:
        sys.exit(str(error))
