"""Build the next MCP request from a trusted sil.v1 response without executing it."""

from jsonschema import Draft202012Validator

from .contract import INTAKE, VALIDATORS


def next_call(response, **answers):
    """Return tools/call params. Caller owns user choices, permissions and retries."""
    if response.get("schema") != "sil.v1" or response.get("outcome") != "OK":
        raise ValueError("Resolve the current System SIL response before continuing.")
    data = response["data"]
    hint = data.get("intake", {})
    if not Draft202012Validator(INTAKE).is_valid(hint) or "tool" not in hint:
        raise ValueError("No guided call available.")
    name = hint["tool"]
    if response["next_actions"] != [name]:
        raise ValueError("Inconsistent next action.")
    if name == "sim_system_run" and data.get("status") != "READY":
        raise ValueError("Run requires an audited plan.")
    if set(answers) != set(hint["needs"]) or answers.keys() & hint["arguments"].keys():
        raise ValueError("Supply only the missing fields: " + ", ".join(hint["needs"]))
    arguments = {**hint["arguments"], **answers}
    VALIDATORS[name][0].validate(arguments)
    return {"name": name, "arguments": arguments}
