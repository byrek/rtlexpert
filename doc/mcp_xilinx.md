## Xilinx Vivado Hardware & Implementation Tools (`modules/xilinx/`)

The `xilinx` package provides atomic, checkpoint-driven MCP tools aligned 1:1 with native **AMD/Xilinx Vivado TCL** commands. Each tool lives in its own dedicated module (`1 file = 1 method` named after the corresponding Vivado TCL command), while shared path sanitization resides in `modules/path_utils.py`.

All intermediate Design Checkpoints (`.dcp`), reports (`.rpt`), logs (`.log`), and output artifacts (`.bit`, `.bin`, `.ltx`, `.xsa`) are isolated inside `<work_dir>/build/`.

> **Path & DPO Trajectory Hygiene:** All MCP tools enforce relative paths (e.g., `work_dir="."`, `bit_path="build/design_top.bit"`) and automatically sanitize tool outputs and Vivado diagnostics to strip machine-specific absolute home prefixes. Built-in path resolution (`modules/path_utils.py`) also repairs common local-LLM BPE tokenizer space artifacts.

### Package Layout (`modules/xilinx/`)

```text
modules/
├── path_utils.py                 # Shared relative-path sanitizer & BPE path repair for DPO trajectories
├── process_utils.py              # Process-group runner & `kill_hung_hw_daemons()` (cs_server/xsdb cleanup)
├── rtl_tools.py                  # Vivado environment discovery & simulation backend
└── xilinx/
    ├── __init__.py               # Re-exports all 11 Vivado TCL-aligned MCP tools
    ├── common.py                 # Vivado diagnostic parser, XDC resolver & `Labtools 27-3361` detector
    ├── inspect_project.py        # Step 0: `xilinx_inspect_project`
    ├── reset_run.py              # Cleanup: `xilinx_reset_run`
    ├── synth_design.py           # Step 1: `xilinx_synth_design`
    ├── setup_debug.py            # Step 2: `xilinx_setup_debug`
    ├── get_debug_cores.py        # Checkpoint debug inspection: `xilinx_get_debug_cores`
    ├── implement_design.py       # Step 3: `xilinx_implement_design`
    ├── write_bitstream.py        # Step 4: `xilinx_write_bitstream`
    ├── get_hw_targets.py         # JTAG scan: `xilinx_get_hw_targets`
    ├── get_hw_ilas.py            # Hardware ILA scan: `xilinx_get_hw_ilas`
    ├── program_hw_devices.py     # Step 5: `xilinx_program_hw_devices`
    └── run_hw_ila.py             # Step 6: `xilinx_run_hw_ila` + ASCII waveform renderer
```

### Pipeline Architecture

```text
[Step 0] xilinx_inspect_project     ──► Discovers RTL/TB/XDC files & build state (DONE / STALE / PENDING)
         xilinx_reset_run           ──► Cleans `build/` while preserving RTL & XDC sources
   │
[Step 1] xilinx_synth_design        ──► Non-project `synth_design` -> build/post_synth.dcp
   │
[Step 2] xilinx_setup_debug         ──► Inserts ILA (`u_ila_0`) + configures `dbg_hub` -> build/post_ila.dcp
         xilinx_get_debug_cores     ──► Inspects `dbg_hub` / `u_ila_*` clock nets & `C_USER_SCAN_CHAIN` in `.dcp`
   │
[Step 3] xilinx_implement_design    ──► `opt_design` -> `place_design` -> `route_design` -> build/post_route.dcp
   │
[Step 4] xilinx_write_bitstream     ──► Exports `.bit`, `.bin`, `.ltx`, and `.xsa` (PetaLinux/Vitis)
   │
[Step 5] xilinx_program_hw_devices  ──► JTAG programming (`program_hw_devices`) + attaches `.ltx` probes
   │
[Step 6] xilinx_run_hw_ila          ──► Arms ILA trigger (`run_hw_ila`), uploads buffer & renders ASCII waveform + table
```
---

### 1. `xilinx_inspect_project` *(Step 0 — Discovery & Pipeline State Check)*

Fast pure-Python inspection of `work_dir`. Parses RTL module headers and port lists, detects testbenches and `.xdc` constraint files, and evaluates source timestamps against `build/` artifacts (`DONE`, `STALE`, or `PENDING`).

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `work_dir` | `string` | No | `"."` | Relative path to the RTL project directory (always pass `"."` for current directory). |

* **Returns (`STATUS: PASS`):** Recommended next action, per-stage status (`Step 1`–`Step 4`), parsed RTL modules/ports, testbench list, XDC status, and existing relative artifact paths in `build/`.

---

### 2. `xilinx_reset_run` *(Vivado `reset_run` Equivalent)*

Safely deletes all generated build checkpoints, reports, logs, and bitstream/XSA artifacts inside `<work_dir>/build/` while preserving all RTL (`.v`/`.sv`) and constraint (`.xdc`) source files.

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `work_dir` | `string` | No | `"."` | Relative path to the RTL project directory (always pass `"."` for current directory). |

* **Returns (`STATUS: PASS`):** Count of removed items from `build/` and confirmation that source files were preserved.

---

### 3. `xilinx_synth_design` *(Step 1 — Vivado `synth_design`)*

Synthesizes all non-testbench `.v` and `.sv` files in `work_dir` in non-project mode and saves `build/post_synth.dcp` (automatically clearing stale `post_ila.dcp` / `post_route.dcp`). Requires an explicit `part` identifier (never guessed). If `clock_port` is provided without an explicit `.xdc`, persists a virtual clock in `build/virtual_clock.xdc` so downstream routing evaluates timing closure.

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `top_module` | `string` | **Yes** | — | Top-level RTL module name. |
| `part` | `string` | **Yes** | — | Exact target AMD/Xilinx FPGA/SoC part number including package and speed grade (e.g., `"xc7z020clg484-1"`). |
| `work_dir` | `string` | No | `"."` | Relative directory path containing synthesizable `.v`/`.sv` files (`tb_*` files are excluded). |
| `clock_port` | `string` | No | `""` | Optional top-level clock port name (e.g., `"clk"`) for virtual `create_clock`. |
| `clock_period_ns` | `float` | No | `10.0` | Virtual clock period in nanoseconds. |
| `xdc_filename` | `string` | No | `""` | Optional relative `.xdc` constraints file path (e.g., `"board.xdc"`). |

* **Returns (`STATUS: PASS`):** Relative paths to `build/post_synth.dcp` and `build/synth.log`, timing estimate (`WNS`/`TNS`), resource utilization (`LUT`, `FF`, `BRAM`, `DSP`), sanitized critical warnings, and exact fabric net names (`SYNTH_CLOCK_NETS`, `SYNTH_PROBEABLE_NETS`) for `xilinx_setup_debug`.
---

### 4. `xilinx_setup_debug` *(Step 2 — Vivado `create_debug_core` / `implement_debug_core`)*

Opens `build/post_synth.dcp`, instantiates an ILA debug core (`u_ila_0`), groups bus bits into vector probes, runs `implement_debug_core`, connects and configures `dbg_hub` (`C_CLK_INPUT_FREQ_HZ`, `C_USER_SCAN_CHAIN = 1`, `dbg_hub/clk`), and saves `build/post_ila.dcp`. Automatically resolves top-level port names (e.g., `count`, `enable`) to internal fabric nets (`count_reg[*]`, `enable_IBUF`).

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `clk_net` | `string` | **Yes** | — | Sampling clock net name (e.g., `"clk_IBUF_BUFG"` or `"clk"`). |
| `work_dir` | `string` | No | `"."` | Relative project working directory containing `build/post_synth.dcp`. |
| `debug_nets` | `string` | No | `""` | Comma-separated net names to probe (e.g., `"count, enable, rst_n"`). Uses existing `MARK_DEBUG` nets if omitted. |
| `sample_depth` | `integer` | No | `1024` | ILA capture buffer depth (power of 2: `1024` to `131072`). |
| `input_pipe_stages` | `integer` | No | `1` | Pipeline register stages on ILA probes for timing closure. |
| `dcp_filename` | `string` | No | `"build/post_synth.dcp"` | Relative input checkpoint path. |

* **Returns (`STATUS: PASS`):** Relative paths to `build/post_ila.dcp` and `build/setup_debug.log`, resolved sampling clock (`ILA_RESOLVED_CLK`), and per-probe mapping table (`u_ila_0/probeN <- <net> (width=<bits>)`).

---

### 5. `xilinx_get_debug_cores` *(Vivado `get_debug_cores` / `get_debug_ports`)*

Opens a synthesized or routed `.dcp` checkpoint (`build/post_ila.dcp` or `build/post_route.dcp`) in non-project mode and inspects all instantiated debug cores (`dbg_hub`, `u_ila_*`), their connected clock nets, and `C_USER_SCAN_CHAIN` settings without running `shell` or `cat`.

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `work_dir` | `string` | No | `"."` | Relative path to the project directory (always pass `"."` for current directory). |
| `dcp_filename` | `string` | No | `"build/post_route.dcp"` | Relative path to the `.dcp` checkpoint file to inspect. |

* **Returns (`STATUS: PASS`):** List of `DEBUG_CORES` and per-core `CORE_INFO` (`CLK_NETS`, `C_USER_SCAN_CHAIN`).
---

### 6. `xilinx_implement_design` *(Step 3 — Vivado `opt_design` → `place_design` → `route_design`)*

Opens `build/post_ila.dcp` (if present) or `build/post_synth.dcp`, runs physical optimization, placement, and routing (`opt_design`, `place_design`, `route_design`), and saves `build/post_route.dcp`. Automatically loads `*.xdc` from `work_dir` or falls back to `build/virtual_clock.xdc` so post-route timing closure is evaluated.

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `work_dir` | `string` | No | `"."` | Relative project working directory containing `build/post_synth.dcp` or `build/post_ila.dcp`. |
| `dcp_filename` | `string` | No | `""` | Optional relative input checkpoint path. Defaults to `build/post_ila.dcp` if present, else `build/post_synth.dcp`. |
| `xdc_filename` | `string` | No | `""` | Optional relative `.xdc` constraints filename (auto-loads `*.xdc` in `work_dir` if omitted). |
| `allow_unconstrained_pins` | `boolean` | No | `false` | User-only override to downgrade `NSTD-1` / `UCIO-1` DRC checks to warnings (never enabled automatically). |

* **Returns (`STATUS: PASS`):** Relative paths to `build/post_route.dcp` and `build/implement.log`, post-route timing closure (`MET` / `VIOLATED` with `WNS`/`TNS`), post-route resource utilization (`LUT`, `FF`, `BRAM`, `DSP`), and sanitized critical warnings.

---

### 7. `xilinx_write_bitstream` *(Step 4 — Vivado `write_bitstream` / `write_debug_probes` / `write_hw_platform`)*

Opens `build/post_route.dcp` and exports hardware configuration and debug artifacts into `build/`: standard JTAG bitstream (`.bit`), raw binary bitstream via `-bin_file` (`.bin`), ILA/VIO debug probes (`.ltx`), and optional fixed hardware platform archive (`.xsa`).

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `work_dir` | `string` | No | `"."` | Relative project working directory containing `build/post_route.dcp`. |
| `bit_name` | `string` | No | `""` | Base filename for generated artifacts (defaults to `"design_top"`). |
| `dcp_filename` | `string` | No | `"build/post_route.dcp"` | Relative input routed checkpoint path. |
| `generate_bit` | `boolean` | No | `true` | Write standard JTAG `.bit` bitstream. |
| `generate_bin` | `boolean` | No | `true` | Write raw `.bin` bitstream for Linux FPGA Manager. |
| `generate_ltx` | `boolean` | No | `true` | Write `.ltx` debug probes file when debug cores exist in the design. |
| `export_xsa` | `boolean` | No | `false` | Export fixed `.xsa` hardware platform archive (for PetaLinux / Vitis). |
| `allow_unconstrained_pins` | `boolean` | No | `false` | User-only override to downgrade `NSTD-1` / `UCIO-1` DRC checks to warnings. |

* **Returns (`STATUS: PASS`):** Relative path to `build/bitstream.log` and a list of generated artifacts with file sizes in KB.
---

### 8. `xilinx_get_hw_targets` *(Vivado `get_hw_targets` / `get_hw_devices`)*

Connects to the running Xilinx `hw_server` instance and enumerates all connected JTAG programmers (`HW_TARGET`) along with the physical FPGA and SoC TAP devices (`HW_DEVICE`) visible on each scan chain.

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `hw_server_url` | `string` | No | `"127.0.0.1:3121"` | Host and port of the Xilinx Hardware Server (`hw_server`). |

* **Returns (`STATUS: PASS`):** Detected JTAG target URIs and device part identifiers (e.g., `xc7z020`, `arm_dap`).

---

### 9. `xilinx_get_hw_ilas` *(Vivado `get_hw_ilas`)*

Opens a selected JTAG target, attaches optional `.ltx` probe definitions, refreshes the programmable FPGA device (automatically skipping `arm_dap`), and lists all active ILA cores, their buffer depth (`DATA_DEPTH`/`MAX_DATA_DEPTH`), trigger capabilities (`TRIGGER_MODE`, `TRIGGER_CONDITION`, `CAPTURE_MODE`), and probe names/widths (`ILA_PROBE`). Automatically detects `[Labtools 27-3361]` and emits `HARDWARE DIAGNOSTIC (STOP)` if the board clock is not toggling.

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `target_mask` | `string` | No | `""` | Substring or serial ID of the JTAG target (e.g., `"210357A7D00EA"`). Uses the first target if empty. |
| `device_mask` | `string` | No | `""` | Substring or part name of the FPGA device (e.g., `"xc7z020"`). Scans all programmable devices if empty. |
| `ltx_path` | `string` | No | `""` | Optional relative path to the `.ltx` debug probes file (e.g., `"build/design_top.ltx"`). |
| `hw_server_url` | `string` | No | `"127.0.0.1:3121"` | Host and port of the Xilinx Hardware Server. |

* **Returns (`STATUS: PASS`):** Active `HW_ILA` instances, trigger configuration properties, and `ILA_PROBE` names/widths (`CAN_TRIGGER`).

---

### 10. `xilinx_program_hw_devices` *(Step 5 — Vivado `program_hw_devices`)*

Programs the target AMD/Xilinx FPGA over JTAG with a `.bit` bitstream (automatically skipping `arm_dap` on Zynq SoCs), attaches `.ltx` debug probes (auto-detected alongside `.bit` if `ltx_path` is omitted), verifies `BIT14_DONE_PIN`, and reports detected ILA cores. Emits `HARDWARE DIAGNOSTIC (STOP)` if `[Labtools 27-3361]` occurs (clock pin not toggling on hardware).

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `bit_path` | `string` | **Yes** | — | Relative path to the `.bit` bitstream file (e.g., `"build/design_top.bit"`). |
| `ltx_path` | `string` | No | `""` | Optional relative path to the `.ltx` debug probes file (e.g., `"build/design_top.ltx"`). |
| `target_mask` | `string` | No | `""` | Optional JTAG target substring/serial filter. |
| `device_mask` | `string` | No | `""` | Optional FPGA device substring filter (e.g., `"xc7z020"`). |
| `hw_server_url` | `string` | No | `"127.0.0.1:3121"` | Host and port of the Xilinx Hardware Server. |

* **Returns (`STATUS: PASS`):** Confirmation of device programming (`DONE_PIN=1`), attached probes filename, and count/depth of active `HW_ILA` cores.

---

### 11. `xilinx_run_hw_ila` *(Step 6 — Vivado `run_hw_ila` / `wait_on_hw_ila` / `upload_hw_ila_data`)*

Sweeps stale `cs_server`/`xsdb` locks, arms the exact ILA core (`ila_name`) on physical hardware, waits for the configured trigger condition (or captures immediately with `trigger_immediate=True`), uploads the sample buffer, and formats the captured transitions as both a **clean ASCII digital timing diagram** and a **Markdown sample table**.

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `ltx_path` | `string` | No | `""` | Relative path to the `.ltx` probes file (e.g., `"build/design_top.ltx"`) to resolve signal names. |
| `trigger_conditions` | `string` | No | `""` | Comma-separated AND-combined trigger expressions using exact probe names from `xilinx_get_hw_ilas` (e.g., `"enable_IBUF == 1'b1, count_reg == 4'h5"`). Leave empty when `trigger_immediate=True`. |
| `trigger_immediate` | `boolean` | No | `false` | Trigger immediately (`run_hw_ila -trigger_now`) without waiting for trigger conditions. |
| `trigger_position` | `integer` | No | `16` | Sample index of the trigger event inside the capture window (`0` to `DATA_DEPTH - 1`). |
| `ila_name` | `string` | No | `"hw_ila_1"` | Exact ILA core name (strict match; fails if not found). |
| `target_mask` | `string` | No | `""` | Optional JTAG target substring filter. |
| `device_mask` | `string` | No | `""` | Optional FPGA device substring filter (e.g., `"xc7z020"`). |
| `hw_server_url` | `string` | No | `"127.0.0.1:3121"` | Host and port of the Xilinx Hardware Server. |
| `wait_timeout_sec` | `integer` | No | `10` | Maximum seconds to wait for the hardware trigger event. |

* **Returns (`STATUS: PASS`):** Total captured sample count, a 24-cycle ASCII digital waveform diagram (` ```text ... ``` `), and a Markdown table of sampled signal values (up to 40 rows).
