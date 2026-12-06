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

### Staged CI/CD Pipeline (`Stage 1` – `Stage 4`)

| Stage | Trigger | Typical Duration | Layer-1 Tools (Xilinx) | Pass / Fail Gate Criteria |
| :--- | :--- | :--- | :--- | :--- |
| **Stage 1:** `stage1_lint_sim` | Every `push` / `PR` | `10 s – 60 s` | `xilinx_inspect_project`<br>`xilinx_report_ip_status`<br>`xilinx_xsim` *(optional)* | • Valid project source layout<br>• `0` locked or outdated IPs (`fail_on_locked_ip=true`)<br>• All RTL testbenches pass (`run_sim=True`) |
| **Stage 2:** `stage2_synth_structural` | `PR` to `main` / `develop` | `1 min – 4 min` | `xilinx_generate_bd_wrapper`<br>`xilinx_synth_design`<br>`xilinx_report_drc` (`post_synth`)<br>`xilinx_report_methodology` | • Clean synthesis with `0` errors<br>• `UNCONSTRAINED_PORTS_COUNT <= max_unconstrained_ios` (`0`)<br>• `CDC_VIOLATION_GROUPS <= max_cdc_violation_groups` (`0`) |
| **Stage 3:** `stage3_pnr_signoff` | Merge to `main` / `Nightly` | `3 min – 15 min` | `xilinx_implement_design`<br>`xilinx_report_timing_summary`<br>`xilinx_report_drc` (`post_route`)<br>`xilinx_report_power` | • Post-route timing met: `WNS >= min_wns_ns` & `WHS >= min_whs_ns`<br>• `DRC_VIOLATION_GROUPS <= max_drc_violation_groups`<br>• `Total Power <= max_total_power_w` & `Junction Temp <= max_junction_temp_c` |
| **Stage 4:** `stage4_release_artifacts` | Release tag (`v*.*.*`) | `30 s – 2 min` | `xilinx_write_bitstream`<br>`xilinx_write_project_tcl` | • Generates `.bit`, `.bin`, `.ltx` (and optional `.xsa`)<br>• Exports portable `build/recreate_project.tcl` for Git/CI |

---
### Toolchain Versioning, Smart Cache & QoR History

Before executing Stage 1, `manifest.py` computes a live composite SHA-256 fingerprint (`input_fingerprint_sha256`) across all project sources, IP repositories, EDA tool build strings, MCP automation scripts, and active gate thresholds, writing the result to `build/cicd_manifest.json`:

* **Run Identification (`run_id`, `timestamp_utc`, `input_fingerprint_sha256`, `host`):** Unique run identifier paired with the composite SHA-256 hash of all inputs.
* **EDA Toolchain Versions (`toolchain`):**
  * Exact binary path and build string of the primary EDA suite (e.g., `Vivado v2025.1 (64-bit) SW Build 6140274`, `Quartus Prime`, `Yosys`),
  * Auxiliary tool versions (`verilator --version`, `python3`),
  * **`mcp_pipeline_scripts_sha256`:** Combined SHA-256 digest of all Python modules inside `modules/cicd/` and `modules/<vendor>/`—invalidates cached stages automatically whenever pipeline automation scripts change.
* **Source & IP Library Fingerprint (`project_sources`):**
  * SHA-256 hashes for `rtl_sha256`, `xdc_sha256`, `bd_sha256`, and `user_tcl_sha256`,
  * List of configured IP repositories (`ip_repositories`) with IP core counts (`component.xml`) and `catalog_sha256` digests.
* **Content-Addressable Smart Cache (3-Condition Validation):**
  A stage is skipped with `[CACHED PASS]` (`0.0s`) only when all three conditions hold (and `force_rerun=False`):
  1. Live `input_fingerprint_sha256` matches `build/cicd_manifest.json`,
  2. The stage previously exited with `"passed": true` (failed gates are never cached),
  3. Expected physical build artifacts on disk (`build/post_synth.dcp`, `build/post_route.dcp`, `build/<top>.bit`) still exist.
* **QoR Regression History (`build/cicd_history.jsonl`):** Appends a single-line JSON summary after every run (`WNS`, `WHS`, `DRC`, `Power`, `Junction Temperature`, stage durations, and `cached` flags) to track Quality-of-Results trends across commits and EDA tool upgrades.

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

### MCP Tool Reference: `cicd_run_pipeline`

Executes the staged CI/CD queue from `Stage 1` up to `max_stage` using **Fail-Fast** execution (`stop_on_fail=True`) and **Content-Addressable Smart Caching**.

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `work_dir` | `string` | No | `"."` | Relative path to the project directory (always pass `"."`). |
| `vendor` | `string` | No | `"xilinx"` | EDA toolchain adapter (`"xilinx"`, extensible to `"altera"`, `"yosys"`). |
| `top_module` | `string` | Cond. | `""` | Exact top-level RTL/wrapper module name (required when `max_stage >= 2`). |
| `part` | `string` | Cond. | `""` | Exact target FPGA/SoC part identifier (required when `max_stage >= 2`). |
| `xdc_filename` | `string` | No | `""` | Relative path to the `.xdc` constraints file. |
| `max_stage` | `integer` | No | `3` | Highest CI/CD stage to execute (`1`..`4`). |
| `run_sim` | `boolean` | No | `false` | Run RTL testbench simulation during `Stage 1`. |
| `export_xsa` | `boolean` | No | `false` | Export fixed hardware `.xsa` platform during `Stage 4`. |
| `ip_repo_paths` | `string` | No | `""` | Comma-separated IP repository paths to fingerprint in `build/cicd_manifest.json`. |
| `stop_on_fail` | `boolean` | No | `true` | Abort remaining stages immediately on the first gate failure. |
| `force_rerun` | `boolean` | No | `false` | Bypass the content-addressable Smart Cache and re-execute all requested stages from scratch. |

* **Returns (`STATUS: PASS` or `STATUS: FAIL`):** Run ID, composite `input_fingerprint_sha256` prefix, relative paths to `build/cicd_manifest.json` and `build/cicd_history.jsonl`, detected EDA toolchain build version, and per-stage pass/cached/fail verdicts with durations.


### MCP Tool Reference: `cicd_get_status`

Returns a compact summary of `build/cicd_manifest.json` and a paginated slice of the append-only `build/cicd_history.jsonl` audit log without flooding the LLM context window.

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `work_dir` | `string` | No | `"."` | Relative path to the project directory (always pass `"."`). |
| `limit` | `integer` | No | `10` | Maximum number of history entries to display (`1`..`50`). |
| `offset` | `integer` | No | `null` | Optional 0-based starting index in `build/cicd_history.jsonl`. Omit to show the latest `limit` runs. |

* **Returns (`STATUS: PASS`):** Latest run ID, toolchain version, SHA-256 source fingerprints, stage verdicts, and paginated QoR history rows (`WNS`, `WHS`, `Power`, `Temp`).

### MCP Tool Reference: `cicd_get_status`

Inspects `build/cicd_manifest.json` and paginates the append-only `build/cicd_history.jsonl` audit log in bounded slices (default: `5` records) so an agent can bisect regressions across historical runs without overflowing the context window.

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `work_dir` | `string` | No | `"."` | Relative path to the project directory (always pass `"."`). |
| `start_index` | `integer` | No | `null` | Optional 0-based starting record index (e.g., `0` -> `0..4`, `10` -> `10..14`). Omit to view the latest `page_size` records. |
| `page_size` | `integer` | No | `5` | Number of history records to return per page (`1`..`25`). |
| `include_raw_records` | `boolean` | No | `true` | Include full JSONL audit records alongside summary rows for exact fingerprint and metric diffing. |

* **Returns (`STATUS: PASS`):** Latest run ID, toolchain version, SHA-256 source fingerprints, stage verdicts, and paginated QoR history slice (`WNS`, `WHS`, `Power`, `Temp`).
