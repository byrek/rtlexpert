## Layer 2: Multi-Vendor CI/CD Pipeline with Toolchain Versioning (`modules/cicd/`)

The `modules/cicd/` package provides a vendor-agnostic FPGA/SoC CI/CD orchestration layer (**Xilinx Vivado**, extensible to **Altera/Intel Quartus** and **Yosys/Nextpnr**).

Rather than mixing quality-gate thresholds with low-level TCL calls, `modules/cicd/` orchestrates atomic **Layer-1** tools (`modules/xilinx/`), evaluates their outputs against a declarative policy (`ci_policy.json`), and writes an immutable environment fingerprint (`build/cicd_manifest.json`) for every run.

---

### Package Layout (`modules/cicd/`)

```text
modules/
├── xilinx/                       # Layer 1: Atomic 1:1 Vivado TCL tools (31 methods, SSoT)
│   └── xsim.py                   # SSoT for native Vivado XSIM simulation (`xvlog`/`xelab`/`xsim`)
├── rtl_tools.py                  # Multi-vendor simulation router (`xsim`, `verilator`, `cocotb`, `both`)
└── cicd/                         # Layer 2: Vendor-agnostic CI/CD queue engine
    ├── __init__.py               # Exports `cicd_run_pipeline`, `CIGatePolicy`, `build_cicd_manifest`
    ├── policy.py               # Declarative sign-off thresholds (`WNS`, `WHS`, `DRC`, `CDC`, power, I/O)
    ├── manifest.py             # EDA binary versioning + SHA-256 hashes of scripts, sources & IP repos
    ├── adapters/
    │   ├── __init__.py           # Adapter registry (`get_toolchain_adapter("xilinx")`)
    │   ├── base.py               # Abstract `EDAToolchainAdapter` contract
    │   └── xilinx_adapter.py     # Adapter binding `EDAToolchainAdapter` to `modules/xilinx/`
    └── runner.py                 # Staged CI/CD queue runner `cicd_run_pipeline` (Stage 1..4, Fail-Fast)
```

---

### Toolchain & Source Versioning (`build/cicd_manifest.json`)

Before executing Stage 1, `manifest.py` captures an immutable fingerprint of the execution environment and writes it to `build/cicd_manifest.json`:

* **Run Identification (`run_id`, `timestamp_utc`, `host`):** Unique run identifier linked to the source snapshot, operating system, and runner architecture.
* **EDA Toolchain Versions (`toolchain`):**
  * Exact binary path and build string of the primary EDA suite (e.g., `Vivado v2025.1 (64-bit) SW Build 6140274`, `Quartus Prime`, `Yosys`),
  * Auxiliary tool versions (`verilator --version`, `python3`),
  * **`mcp_pipeline_scripts_sha256`:** Combined SHA-256 digest of all Python modules inside `modules/cicd/` and `modules/<vendor>/`—detects any modification to the pipeline automation scripts themselves.
* **Source & IP Library Fingerprint (`project_sources`):**
  * SHA-256 hashes for `rtl_sha256`, `xdc_sha256`, `bd_sha256`, and `user_tcl_sha256`,
  * List of configured IP repositories (`ip_repositories`) with IP core counts (`component.xml`) and `catalog_sha256` digests.
* **Policy & Execution Trace (`gate_policy`, `stages`):** Snapshot of active thresholds alongside per-stage pass/fail verdicts, durations, and extracted metrics.

---

### Declarative Gate Policy (`ci_policy.json`)

Default sign-off thresholds defined in `CIGatePolicy` (`modules/cicd/policy.py`) can be overridden per project by placing a `ci_policy.json` file in `work_dir`:

```json
{
  "min_wns_ns": 0.0,
  "min_whs_ns": 0.0,
  "max_unconstrained_ios": 0,
  "max_drc_violation_groups": 0,
  "max_methodology_violation_groups": 0,
  "max_cdc_violation_groups": 0,
  "max_junction_temp_c": 85.0,
  "max_total_power_w": 10.0,
  "fail_on_locked_ip": true
}
```

---

### Staged CI/CD Pipeline (`Stage 1` – `Stage 4`)

#### Stage 1: `stage1_lint_sim` *(Fast Lint, IP Revision Lock & RTL Simulation)*
* **Typical Duration:** `10 s – 60 s`
* **Layer-1 Tools Invoked (Xilinx):** `xilinx_inspect_project`, `xilinx_report_ip_status`, optional `xilinx_xsim`
* **Pass / Fail Criteria:**
  * Valid project file structure,
  * Zero locked or out-of-date IP cores (`STATUS=LOCKED` / `UPGRADE_AVAILABLE` when `fail_on_locked_ip=true`),
  * All RTL testbenches pass (`run_sim=True`).

#### Stage 2: `stage2_synth_structural` *(Synthesis, I/O Pinout & Structural CDC)*
* **Typical Duration:** `1 min – 4 min`
* **Layer-1 Tools Invoked (Xilinx):** `xilinx_generate_bd_wrapper` (when `build/bd_proj` exists), `xilinx_synth_design`, `xilinx_report_drc` (`post_synth.dcp`), `xilinx_report_methodology` (`post_synth.dcp`)
* **Pass / Fail Criteria:**
  * Clean synthesis without errors,
  * `UNCONSTRAINED_PORTS_COUNT <= max_unconstrained_ios` (default: `0`),
  * `CDC_VIOLATION_GROUPS <= max_cdc_violation_groups` (default: `0`).

#### Stage 3: `stage3_pnr_signoff` *(Place & Route, Timing, DRC & Power Sign-Off)*
* **Typical Duration:** `3 min – 15 min`
* **Layer-1 Tools Invoked (Xilinx):** `xilinx_implement_design` (`allow_unconstrained_pins=False`), `xilinx_report_timing_summary`, `xilinx_report_drc` (`post_route.dcp`), `xilinx_report_power`
* **Pass / Fail Criteria:**
  * Post-route timing closure met: `WNS >= min_wns_ns` and `WHS >= min_whs_ns`,
  * `DRC_VIOLATION_GROUPS <= max_drc_violation_groups`,
  * `Total On-Chip Power <= max_total_power_w` and `Junction Temp <= max_junction_temp_c`.

#### Stage 4: `stage4_release_artifacts` *(Hardware Binaries & Portable TCL Export)*
* **Typical Duration:** `30 s – 2 min`
* **Layer-1 Tools Invoked (Xilinx):** `xilinx_write_bitstream`, `xilinx_write_project_tcl`
* **Pass / Fail Criteria:**
  * Successful generation of hardware binaries (`.bit`, `.bin`, `.ltx`, optional `.xsa`),
  * Clean export of portable `build/recreate_project.tcl` for Git version control and headless CI reconstruction.

---

### MCP Tool Reference: `cicd_run_pipeline`

Executes the staged CI/CD queue from `Stage 1` up to `max_stage` using **Fail-Fast** execution (`stop_on_fail=True`).

* **`work_dir`** (`string`, default: `"."`) — Relative path to the project directory.
* **`vendor`** (`string`, default: `"xilinx"`) — EDA toolchain adapter (`"xilinx"`, extensible to `"altera"`, `"yosys"`).
* **`top_module`** (`string`, required when `max_stage >= 2`) — Exact top-level RTL/wrapper module name (e.g., `"gpu_wrapper"`).
* **`part`** (`string`, required when `max_stage >= 2`) — Exact target FPGA/SoC part identifier (e.g., `"xc7z020clg484-1"`).
* **`xdc_filename`** (`string`, optional) — Relative path to the `.xdc` constraints file.
* **`max_stage`** (`integer`, `1..4`, default: `3`) — Highest CI/CD stage to execute.
* **`run_sim`** (`boolean`, default: `false`) — Run RTL testbench simulation during `Stage 1`.
* **`export_xsa`** (`boolean`, default: `false`) — Export fixed hardware `.xsa` platform during `Stage 4`.
* **`ip_repo_paths`** (`string`, optional) — Comma-separated IP repository paths to fingerprint in `build/cicd_manifest.json`.
* **`stop_on_fail`** (`boolean`, default: `true`) — Abort remaining stages immediately on the first gate failure.
