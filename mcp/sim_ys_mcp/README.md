# SIM_YS MCP

Run the local stdio server from the SIM_YS checkout with Python 3.10 or later
and NumPy. Use a Python environment without a separate package named `mcp`
so it can resolve this checkout's `mcp` namespace. The simulation tools use
the existing C runner build workflow.
Virtual FRA uses the repository's `power_control_tools` stack, which requires
SciPy. The server accepts newline-delimited JSON-RPC and Content-Length frames.
[MCP stdio specification](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports)

```sh
cd /absolute/path/to/SIM_YS
python3 -m mcp.sim_ys_mcp.server
```

## Client registration

Replace the two absolute paths below with your checkout and Python interpreter.
Use an interpreter from the same environment you use for the SIM_YS CLI tools.

**Claude Code**. Run the registration command from your project.
[Claude Code MCP setup](https://code.claude.com/docs/en/mcp)

```sh
claude mcp add --env PYTHONPATH=/absolute/path/to/SIM_YS --transport stdio sim-ys \
  -- /absolute/path/to/python3 -m mcp.sim_ys_mcp.server
```

**Codex**. Add the entry to `~/.codex/config.toml`.

```toml
[mcp_servers.sim-ys]
command = "/absolute/path/to/python3"
args = ["-m", "mcp.sim_ys_mcp.server"]
cwd = "/absolute/path/to/SIM_YS"
tool_timeout_sec = 900
```

**Cursor and Antigravity**. Merge the following entry into Cursor's
`.cursor/mcp.json` or the raw `mcp_config.json` from Antigravity's
**MCP Servers → Manage MCP Servers → View raw config**.
[Cursor MCP configuration](https://cursor.com/docs/context/mcp)
[Antigravity MCP configuration](https://antigravity.google/docs/mcp/)

```json
{
  "mcpServers": {
    "sim-ys": {
      "command": "/absolute/path/to/python3",
      "args": ["-m", "mcp.sim_ys_mcp.server"],
      "env": {"PYTHONPATH": "/absolute/path/to/SIM_YS"}
    }
  }
}
```

## Tools

| Tool | Result |
| --- | --- |
| `sim_validate` | Spec validation and, for a user-config project, config and controller-header checks. |
| `sim_run` | One scenario and its compact `diagnosis.v1` result. |
| `sim_run_matrix` | Parallel scenario results, a ledger record, and session budget status. |
| `sim_fra` | Complete-loop margins or plant response, the Bode CSV, and optional controller JSON and C header. The default sweep has 60 points. For complete-loop auto-design, pass the controller JSON used for de-embedding. |
| `sim_inspect_window` | Window statistics, finite sample-to-sample slew per second, gate edges, deadband, and DSP events. |
| `sim_compare` | Verdict and margin changes from A to B. Accepts matrix summaries, diagnoses, or IDs in an explicit ledger. |
| `sim_pack_review` | Standalone HTML with scenario verdicts, assertion margins, solver trust, failure events, and artifact links. |
| `sim_compare_bench` | Time-domain (`kind: "time"`) or Bode (`kind: "bode"`) errors against a bench CSV. |

Start with `sim_validate` and pass the absolute path to
`user_config/projects/demo_buck_48v12v` as `project_dir`. Then call
`sim_run` with the same directory and `scenario_id: "nominal_load_step"`.
Use the diagnosis's `artifacts.wfs_path` with `sim_inspect_window`, for example
with `t_start_s: 0.007`, `t_stop_s: 0.00705`, and `signals: ["vout_v"]`.
Times are in seconds. Explicit relative `spec_path` and `ctrl_json` paths
are relative to the project directory.

## Guardrails and rollback

- `sim_run` accepts dotted or nested config overrides. Each assignment must
  match a `config_param` in `tunable_surface` and satisfy its declared bounds.
  Assignments touching `locked_hardware` are rejected before any build or
  simulation. Accepted overrides apply to the selected run only.
- `sim_run_matrix` uses `<project_dir>/runs/ledger.jsonl` by default. Keep the
  same ledger and `session_id` across attempts to track a tuning session.
  The default session ID is `default`. The budget uses
  `sim_spec.json`'s `budget.max_iterations` or eight completed matrix attempts.
  Pass a new session ID for a separate tuning effort or scenario selection.
- The session keeps a snapshot of the best run's config, controller header and
  `ctrl_*.json` files. It ranks attempts by verdict, passed scenario count, then
  worst hard margin. If the final attempt fails, it restores those files and
  reports the remaining failures. Set `budget.rollback_on_fail` to `false`
  to disable file restoration. Further calls in an exhausted session return
  `BUDGET_EXHAUSTED`.
- **Software/Model PASS != Hardware/Bench Sign-Off.**
