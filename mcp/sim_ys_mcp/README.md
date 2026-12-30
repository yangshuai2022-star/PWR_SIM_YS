# SIM_YS MCP

> **Zero API Key · 100% Local · Model-Agnostic**
>
> `SIM_YS` never asks for an LLM API key and never uploads your schematics, netlists, or firmware source code. Your chosen AI client (Claude Code, Cursor, Codex, Antigravity, or any local/enterprise MCP host) connects locally over stdio (`sim-ys mcp`), and all simulations run directly on your own machine.

Run the local stdio server from a trusted SIM_YS / PWR_SIM_YS checkout with Python
3.10 or later. Running `./setup_env.sh` (or `.\setup_env.ps1`) installs the MCP
dependencies (`jsonschema`, `pycparser`) automatically; no separate MCP SDK is
required. The simulation tools use the existing C runner / precompiled Open-Core
workflow, and Virtual FRA uses `power_control_tools` (SciPy). The server accepts
newline-delimited JSON-RPC and Content-Length frames.
[MCP stdio specification](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports)

## 1-Minute Setup & Verification

```sh
# 1. Verify Python, dependencies, core ABI, and local stdio handshake (offline)
.venv/bin/sim-ys mcp doctor

# 2. Print exact ready-to-paste configs for Claude / Cursor / Codex / Antigravity
#    Add --profile core to emit the lean 11-tool AI-native MCP profile (SIM_YS_MCP_PROFILE=core)
.venv/bin/sim-ys mcp config --client all --profile core

# 3. Preview (default dry-run) or safely merge into a client config
.venv/bin/sim-ys mcp install --client cursor --profile core
.venv/bin/sim-ys mcp install --client cursor --profile core --apply
```

Bare `sim-ys mcp` with no arguments starts the local stdio server directly.

## Client registration (manual)

If you prefer editing configs manually, replace the paths below with the exact
paths printed by `sim-ys mcp config --client all`.

**Claude Code**. Run the registration command from your project.
[Claude Code MCP setup](https://code.claude.com/docs/en/mcp)

```sh
claude mcp add --transport stdio sim-ys \
  -- /absolute/path/to/sim-ys mcp
```

**Codex**. Add the entry to `~/.codex/config.toml`.

```toml
[mcp_servers.sim-ys]
command = "/absolute/path/to/sim-ys"
args = ["mcp"]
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
      "command": "/absolute/path/to/sim-ys",
      "args": ["mcp"],
      "cwd": "/absolute/path/to/SIM_YS",
      "env": {
        "SIM_YS_MCP_PROFILE": "core"
      }
    }
  }
}
```

Set `"SIM_YS_MCP_PROFILE": "core"` to expose only the 11 core AI-native tools
(`sim_validate`, `sim_run`, `sim_run_matrix`, `sim_fra`, `sim_brief`,
`sim_inspect_roi`, `sim_slice`, `sim_diff`, `sim_render_card`, `sim_runs`,
`sim_init_topology`). Omit `env` to expose the full tool catalog.

For System SIL, start with `sim_capabilities({})`, match the user-specified
firmware alias, and on `outcome=OK`, copy `data.intake.arguments`, fill the
listed `needs` and call `data.intake.tool` (or use
`tools.sil_service.client.next_call(response, **answers)` in Python). See
[System SIL R19](../../DC/SYSTEM_SIL_R19.md) for workspace setup, evidence
limits, and fallback (`SIM_YS_DISABLE_SIL=1` is only for testing the non-SIL
tool route).

## Tools

| Tool | Result |
| --- | --- |
| `sim_validate` | Spec validation and, for a user-config project, config and controller-header checks. |
| `sim_run` | One scenario and its compact `diagnosis.v1` result (also registers `run:latest`). |
| `sim_run_matrix` | Parallel scenario results, a ledger record, and session budget status (also registers `run:latest`). |
| `sim_fra` | Complete-loop margins or plant response, the Bode CSV, and optional controller JSON and C header. The default sweep has 60 points. For complete-loop auto-design, pass the controller JSON used for de-embedding. |
| `sim_brief` | L0 progressive context (`<= 3.5 KB`): verdict, solver trust, `crime_scene`, ranked ROIs, and next queries. Accepts `run:<id>`, `run:latest`, `run:prev`, `.wfs`, or run dir. |
| `sim_inspect_roi` | L1 progressive context (`<= 4 KB`): ROI stats, deadband/shoot-through summary, cycle trends, sparkline sketches, and `<= 16` events. Optional PNG card via `render_card_path`. |
| `sim_slice` | L2 progressive context (`<= 6 KB`): peak-preserving downsampled columnar samples (`8..256` points) via pyramid/extrema indexing. |
| `sim_diff` | Delta-only comparison (`<= 3 KB`) between two runs, handles (`run:prev`, `run:latest`), or `.wfs` archives. |
| `sim_render_card` | Headlessly render a 4-panel dark PNG diagnostic card in a dedicated Qt subprocess (safe inside stdio MCP). |
| `sim_runs` | List registered `run:<id>` handles (newest first; aliases: `run:latest`, `run:prev`). |
| `sim_inspect_window` | Window statistics, finite sample-to-sample slew per second, gate edges, deadband, and DSP events (accepts `run:<id>` or file path). |
| `sim_compare` | Verdict and margin changes from A to B. Accepts matrix summaries, diagnoses, or IDs in an explicit ledger. |
| `sim_pack_review` | Standalone HTML with scenario verdicts, assertion margins, solver trust, failure events, and artifact links. |
| `sim_compare_bench` | Time-domain (`kind: "time"`) or Bode (`kind: "bode"`) errors against a bench CSV. |
| `sim_describe_topology` | Return per-topology parameter schema (`core` / `topology` / `optional`) and engineer prompt questions. |
| `sim_init_topology` | Instantiate a parameterized MNA topology with `topology.svg` and `param_confirmation.md` / `.json`. |
| `sim_import_header` | Read-only extract C firmware `.h` constants with `file:line` provenance, optional scaffold, and drift audit. |
| `sim_wrap_controller` | Wrap unmodified user C controller `.h`/`.c` into a `sil_abi` plugin with `file:line` + SHA-256 provenance and optional netlist attach. |

Start with `sim_validate` and pass the absolute path to
`user_config/projects/demo_buck_48v12v` as `project_dir`. Then call
`sim_run` with the same directory and `scenario_id: "nominal_load_step"`. It
registers the result as `run:latest`, so continue with
`sim_brief(target="run:latest")` and
`sim_inspect_roi(target="run:latest", roi="steady_state")` (or
`sim_diff(baseline="run:prev", candidate="run:latest")` after a parameter
change). You can still call `sim_inspect_window` with `run:latest` or
`artifacts.wfs_path`, e.g. `t_start_s: 0.007`, `t_stop_s: 0.00705`, and
`signals: ["vout_v"]`. Times are in seconds. Explicit relative `spec_path`
and `ctrl_json` paths are relative to the project directory.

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
