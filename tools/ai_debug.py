#!/usr/bin/env python3
"""Look up engineering knowledge and coordinate a local SIM_YS debug run."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))

from tools.ai_debug_dfmea import search_dfmea
from tools.ai_debug_experience import search_experience
from tools.power_reference import find_references, load_index

EXPERIENCE = ROOT / "DC/experience"
METHODS = {
    "power-engineering": "DC/skills/power-engineering/SKILL.md",
    "digital-power-requirement-splitter": "DC/skills/digital-power-requirement-splitter/SKILL.md",
    "reasoning-effort": "DC/skills/reasoning-effort/SKILL.md",
}


def assemble_knowledge(problem, *, topology=None, reference_topic="sil", experience_root=EXPERIENCE,
                       case_keywords=None):
    """Retrieve risk modes, reviewed cases, and reference sources independently."""
    if not isinstance(problem, str) or not problem.strip():
        raise ValueError("problem must be nonempty text")
    query = {"keywords": case_keywords if case_keywords is not None else problem}
    if topology:
        query["topology"] = topology
    return {
        "power_skills": METHODS.copy(),
        "dfmea_patterns": search_dfmea(problem, topology=topology),
        "power_experience": search_experience(experience_root, query),
        "power_reference": find_references(reference_topic),
    }


def prepare_debug(problem, *, topology=None, reference_topic="sil", experience_root=EXPERIENCE,
                  case_keywords=None, **observation_inputs):
    """Build a local diagnostic packet and a separately reviewable Theory request."""
    from tools.ai_debug_reasoning import collect_observations, theory_request

    observations = collect_observations(problem, **observation_inputs)
    knowledge = assemble_knowledge(problem, topology=topology, reference_topic=reference_topic,
                                   experience_root=experience_root, case_keywords=case_keywords)
    cases = knowledge["power_experience"]
    shareable_knowledge = {
        **knowledge,
        "power_experience": {"status": cases["status"], "local_match_count": len(cases["matches"])},
    }
    request = theory_request(observations, shareable_knowledge)
    request["instructions"].append(
        "Use DFMEA pattern IDs to prioritize checks and propose alternative hypotheses. "
        "Use current observation IDs to support causal links. Review the pattern's topology and configuration "
        "before applying its checks. Reviewed case content stays in the local packet."
    )
    return {"observations": observations, "knowledge": knowledge, "theory_request": request}


def _read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _diagnostic_response(packet_path, reply_path):
    from tools.ai_debug_reasoning import PROTOCOL, validate_hypotheses

    packet = _read_json(packet_path)
    observations = packet.get("observations") if isinstance(packet, dict) else None
    if (not isinstance(observations, dict) or observations.get("protocol") != PROTOCOL
            or not isinstance(observations.get("evidence"), list)):
        raise ValueError("packet must be the output of ai_debug prepare")
    return validate_hypotheses(_read_json(reply_path), observations), observations


def _run_candidates(args, validation, observations):
    from tools.ai_debug_loop import run_debug_loop

    hypotheses = {item["id"]: item for item in validation["hypotheses"]}
    candidates = _read_json(args.candidates)
    if not isinstance(candidates, list) or not candidates:
        raise ValueError("candidates must be a nonempty list")
    for candidate in candidates:
        hypothesis_id = candidate.get("hypothesis") if isinstance(candidate, dict) else None
        if not isinstance(hypothesis_id, str) or hypothesis_id not in hypotheses:
            raise ValueError("each candidate must reference a validated hypothesis ID")
        supports = set(hypotheses[hypothesis_id]["evidence_for"])
        evidence = candidate.get("evidence")
        if (not isinstance(evidence, list) or not evidence
                or any(not isinstance(item, str) or item not in supports for item in evidence)):
            raise ValueError("candidate evidence must cite supporting observations for its hypothesis")
    return run_debug_loop(ROOT, args.spec, args.scenario, candidates, args.output_dir,
                          max_iterations=args.max_iterations, budget_s=args.budget_s,
                          diagnostics={"observations": observations, "hypotheses": validation["hypotheses"]})


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    lookup = commands.add_parser("knowledge", help="Search local engineering knowledge")
    prepare = commands.add_parser("prepare", help="Prepare observations and the Theory request")
    for command in (lookup, prepare):
        command.add_argument("--problem", required=True)
        command.add_argument("--topology")
        command.add_argument("--reference-topic", default="sil", choices=sorted(load_index()["topics"]))
        command.add_argument("--experience-root", type=Path, default=EXPERIENCE)
        command.add_argument("--case-keywords", help="Specific keywords for reviewed cases")
    prepare.add_argument("--waveform", type=Path)
    prepare.add_argument("--image-observations", type=Path, help="JSON observations supplied by the caller")
    prepare.add_argument("--source", type=Path, action="append", default=[])
    prepare.add_argument("--log", type=Path, action="append", default=[])
    prepare.add_argument("--inspected-evidence", type=Path, help="JSON findings linked to local file IDs")
    validate = commands.add_parser("validate", help="Validate hypotheses against a prepared packet")
    simulate = commands.add_parser("simulate", help="Evaluate candidates using isolated software simulation")
    for command in (validate, simulate):
        command.add_argument("--packet", type=Path, required=True)
        command.add_argument("--hypotheses", type=Path, required=True)
    simulate.add_argument("--candidates", type=Path, required=True)
    simulate.add_argument("--spec", type=Path, required=True)
    simulate.add_argument("--scenario", required=True)
    simulate.add_argument("--output-dir", type=Path, required=True)
    simulate.add_argument("--max-iterations", type=int, default=3)
    simulate.add_argument("--budget-s", type=float, default=300.0)
    args = parser.parse_args(argv)
    exit_code = 0
    try:
        if args.command in ("knowledge", "prepare"):
            options = {"topology": args.topology, "reference_topic": args.reference_topic,
                       "experience_root": args.experience_root, "case_keywords": args.case_keywords}
            if args.command == "knowledge":
                result = assemble_knowledge(args.problem, **options)
            else:
                image = _read_json(args.image_observations) if args.image_observations else None
                findings = _read_json(args.inspected_evidence) if args.inspected_evidence else None
                result = prepare_debug(args.problem, waveform=args.waveform, image_observations=image,
                                       source_paths=tuple(args.source), log_paths=tuple(args.log),
                                       inspected_evidence=findings, **options)
        else:
            result, observations = _diagnostic_response(args.packet, args.hypotheses)
            exit_code = int(not result["valid"])
            if args.command == "simulate" and result["valid"]:
                result = _run_candidates(args, result, observations)
                exit_code = int(result["status"] != "PASS")
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(result, indent=2))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
