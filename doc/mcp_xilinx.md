## Xilinx Vivado Hardware & Implementation Tools (`modules/xilinx/`)

The `xilinx` package provides atomic, checkpoint-driven MCP tools aligned **1:1 with native AMD/Xilinx Vivado TCL** commands. Each tool lives in its own dedicated module (`1 file = 1 method` named after the corresponding Vivado TCL command), while shared path sanitization resides in `modules/path_utils.py`.

All intermediate Design Checkpoints (`.dcp`), Block Design GUI projects (`build/bd_proj/*.xpr`), reports (`.rpt`), logs (`.log`), and output artifacts (`.bit`, `.bin`, `.ltx`, `.xsa`) are isolated inside `<work_dir>/build/`.

> **Canonical Design Rule — 1:1 Xilinx Vivado TCL Fidelity (Zero Silent Fallbacks):**
> - Every MCP tool mirrors official Vivado / Labtools TCL semantics without unofficial workarounds, hidden parameter guesses, or silent defaults.
> - Critical design parameters (`part`, `clk_net`, `bit_name`, `bit_path`, `ila_name`, `cell_name`) are strictly required and validated upfront; if ambiguous or missing (e.g., multiple `.xdc` files, multiple JTAG targets, unmatched clock/probe nets, or unspecified ILA trigger mode), tools fail immediately with `STATUS: ERROR` so the agent must either query hardware/project state or ask the user.
> - **CI/CD IP Protection:** Locked or repository-modified IP cores reported by `xilinx_report_ip_status` are **never** silently upgraded—the agent must ask the user before calling `xilinx_upgrade_ip`.
> - **Path & DPO Trajectory Hygiene:** All MCP tools enforce relative paths (e.g., `work_dir="."`, `bit_path="build/design_top.bit"`) and automatically sanitize tool outputs and Vivado diagnostics to strip machine-specific absolute home prefixes. Built-in path resolution (`modules/path_utils.py`) also repairs common local-LLM BPE tokenizer space artifacts.

### Package Layout (`modules/xilinx/`)

```text
modules/
├── path_utils.py                 # Shared relative-path sanitizer & BPE path repair for DPO trajectories
├── process_utils.py              # Process-group runner & `kill_hung_hw_daemons()` (cs_server/xsdb cleanup)
├── rtl_tools.py                  # Vivado environment discovery & XSIM/Verilator/Cocotb verification backend
└── xilinx/
    ├── __init__.py               # Re-exports all 19 Vivado TCL-aligned MCP tools
    ├── common.py                 # Vivado diagnostic parser, strict XDC resolver & `Labtools 27-3361` detector
    ├── inspect_project.py        # Step 0: `xilinx_inspect_project`
    ├── reset_run.py              # Cleanup: `xilinx_reset_run`
    ├── find_libraries.py         # Discovery: `xilinx_find_libraries` (`.bd` deps + IP/Board repo scanner)
    ├── create_bd.py              # BD Step 1: `xilinx_create_bd`
    ├── report_ip_status.py       # BD CI/CD: `xilinx_report_ip_status`
    ├── upgrade_ip.py             # BD CI/CD: `xilinx_upgrade_ip`
    ├── inspect_bd.py             # BD Inspection: `xilinx_inspect_bd`
    ├── bd_add_ip.py              # BD Step 2: `xilinx_bd_add_ip`
    ├── bd_connect.py             # BD Step 3: `xilinx_bd_connect`
    ├── generate_bd_wrapper.py    # BD Step 4: `xilinx_generate_bd_wrapper`
    ├── synth_design.py           # Step 1: `xilinx_synth_design`
    ├── setup_debug.py            # Step 2: `xilinx_setup_debug`
    ├── get_debug_cores.py        # Checkpoint debug inspection: `xilinx_get_debug_cores`
    ├── implement_design.py       # Step 3: `xilinx_implement_design`
    ├── write_bitstream.py        # Step 4: `xilinx_write_bitstream`
    ├── get_hw_targets.py         # JTAG scan: `xilinx_get_hw_targets`
    ├── get_hw_ilas.py            # Hardware ILA scan: `xilinx_get_hw_ilas`
    ├── program_hw_devices.py     # Step 5: `xilinx_program_hw_devices`
    └── run_hw_ila.py             # Step 6: `xilinx_run_hw_ila` + trigger-centered ASCII waveform renderer
```

### Pipeline Architecture

```text
[Step 0] xilinx_inspect_project     ──► Discovers RTL/TB/XDC/`.bd` files & build state (DONE / STALE / PENDING)
         xilinx_reset_run           ──► Cleans `build/` while preserving RTL, XDC & `.bd` sources
         xilinx_find_libraries      ──► Parses `.bd` JSON deps & scans IP-XACT `component.xml` / `board.xml` repos
   │
[BD Flow] (Optional — when design uses Vivado Block Design / IP Integrator)
         xilinx_create_bd           ──► Creates `build/bd_proj/<bd>.xpr` (GUI-openable) or imports `.bd`/`.tcl`
         xilinx_report_ip_status    ──► Checks IP revisions & repo timestamps (CI/CD guard; asks user before upgrade)
         xilinx_upgrade_ip          ──► Upgrades locked/out-of-date IPs after explicit user approval
         xilinx_inspect_bd          ──► Lists IP cells, pins (`CONNECTED_VIA_INTF`), ports & AXI address map
         xilinx_bd_add_ip           ──► Adds Xilinx IP (`ip_vlnv`) or RTL module (`-type module`) + `apply_bd_automation`
         xilinx_bd_connect          ──► Connects BD pins/interfaces or promotes ports (`make_bd_pins_external`)
         xilinx_generate_bd_wrapper ──► Runs `validate_bd_design`, `generate_target all` & `make_wrapper -top`
   │
[Step 1] xilinx_synth_design        ──► Non-project `synth_design` (auto-loads `build/bd_proj/*.bd`) -> build/post_synth.dcp
   │
[Step 2] xilinx_setup_debug         ──► Inserts ILA (`u_ila_0`) + configures `dbg_hub` -> build/post_ila.dcp
         xilinx_get_debug_cores     ──► Inspects `dbg_hub` / `u_ila_*` clock nets & `C_USER_SCAN_CHAIN` in `.dcp`
   │
[Step 3] xilinx_implement_design    ──► `opt_design` -> `place_design` -> `route_design` -> build/post_route.dcp
   │
[Step 4] xilinx_write_bitstream     ──► Exports `.bit`, `.bin`, `.ltx`, and optional `.xsa` (PetaLinux/Vitis)
   │
[Step 5] xilinx_program_hw_devices  ──► JTAG programming (`program_hw_devices`) + attaches `.ltx` probes
   │
[Step 6] xilinx_run_hw_ila          ──► Arms ILA trigger (`run_hw_ila`), uploads buffer & renders ASCII waveform + table
```

---

### 1. `xilinx_inspect_project` *(Step 0 — Discovery & Pipeline State Check)*

Fast pure-Python inspection of `work_dir`. Parses RTL module headers and port lists, detects testbenches, `.xdc` constraint files, `.xpr` projects, and `.bd` Block Designs, and evaluates source timestamps against `build/` artifacts (`DONE`, `STALE`, or `PENDING`).

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `work_dir` | `string` | No | `"."` | Relative path to the RTL project directory (always pass `"."` for current directory). |

* **Returns (`STATUS: PASS`):** Recommended next action, per-stage status (`Step 1`–`Step 4`), parsed RTL modules/ports, testbench list, XDC status, `.bd` paths, and existing relative artifact paths in `build/`.

---

### 2. `xilinx_reset_run` *(Vivado `reset_run` Equivalent)*

Safely deletes all generated build checkpoints, Block Design build artifacts, reports, logs, and bitstream/XSA files inside `<work_dir>/build/` while preserving all RTL (`.v`/`.sv`), constraint (`.xdc`), and source `.bd` files.

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `work_dir` | `string` | No | `"."` | Relative path to the RTL project directory (always pass `"."` for current directory). |

* **Returns (`STATUS: PASS`):** Count of removed items from `build/` and confirmation that source files were preserved.

---

### 3. `xilinx_find_libraries` *(Discovery — `.bd` Dependency Parser & IP/Board Repo Scanner)*

Pure-Python scanner that parses a `.bd` JSON file (if provided) to extract required third-party IP VLNVs (e.g., `digilentinc.com:ip:rgb2dvi:1.4`), custom HDL module references, and target `part`/`board_part`, and scans `search_dir` for IP-XACT `component.xml` (automatically resolving `<lib_root>` when both `ip/` and `if/` bus definitions exist) and `board.xml` definitions. Returns clean relative paths.

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `search_dir` | `string` | No | `"."` | Relative directory path to scan for `component.xml` and `board.xml`. |
| `bd_file` | `string` | No | `""` | Optional `.bd` filename or relative path (e.g., `"gpu.bd"`) to extract its external IP and HDL module dependencies. |
| `max_depth` | `integer` | No | `5` | Maximum directory recursion depth during scan. |

* **Returns (`STATUS: PASS`):** Parsed `.bd` requirements (`[MATCHES BD]`) and relative paths for `ip_repo_paths` and `board_repo_path`.
---

### 4. `xilinx_create_bd` *(BD Step 1 — Vivado `create_project` + `create_bd_design` / `import_files`)*

Creates a persistent Vivado project in `build/bd_proj/<bd_name>.xpr` (which the user can open anytime in Vivado GUI to view the schematic), configures `board.repoPaths` / `board_part` and `ip_repo_paths`, registers local `.v`/`.sv` RTL files, and either creates an empty Block Design or imports an existing `.bd` / `.tcl` design. Also exports `build/bd_proj/<bd_name>.tcl` via `write_bd_tcl`.

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `part` | `string` | **Yes** | — | Exact AMD/Xilinx FPGA/SoC part number (e.g., `"xc7z020clg484-1"`; never guessed). |
| `work_dir` | `string` | No | `"."` | Relative project directory (always pass `"."`). |
| `bd_name` | `string` | No | `"gpu"` | Block Design name. |
| `source_bd_file` | `string` | No | `""` | Optional relative path or filename of an existing `.bd` or `.tcl` design to import (e.g., `"gpu.bd"`). |
| `ip_repo_paths` | `string` | No | `""` | Optional comma-separated relative paths to third-party IP repositories (discovered via `xilinx_find_libraries`). |
| `board_part` | `string` | No | `""` | Optional exact board part VLNV from board files (e.g., `"hellofpga.com:smart_zynq_sp:part0:1.0"`). |
| `board_repo_path` | `string` | No | `""` | Optional relative directory containing custom board definition folders (`board.xml`). |
| `force` | `boolean` | No | `true` | Overwrite existing `build/bd_proj` directory if present. |

* **Returns (`STATUS: PASS`):** Relative paths to `build/bd_proj/<bd_name>.xpr` (Vivado GUI project) and `build/bd_proj/<bd_name>.tcl`.

---

### 5. `xilinx_report_ip_status` *(BD CI/CD — Vivado `update_ip_catalog` + `report_ip_status`)*

Refreshes the IP catalog, runs `report_ip_status`, and checks every IP instance in `build/bd_proj/` against Vivado catalog revisions and repository file timestamps (`component.xml` / HDL sources vs `.xci`). Never upgrades IPs silently—emits `ACTION REQUIRED (ASK USER BEFORE UPGRADING)` if any IP is locked, out-of-date, or modified on disk.

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `work_dir` | `string` | No | `"."` | Relative project directory (always pass `"."`). |
| `bd_name` | `string` | No | `""` | Optional Block Design name if multiple `.bd` projects exist in `build/bd_proj/`. |

* **Returns (`STATUS: PASS`):** Per-IP version/revision status (`UP_TO_DATE`, `LOCKED`, `UPGRADE_AVAILABLE`), repository timestamp check, and user prompt guard when updates are needed.

---

### 6. `xilinx_upgrade_ip` *(BD CI/CD — Vivado `upgrade_ip`)*

Upgrades locked or out-of-date IP cores in `build/bd_proj/` to match the active Vivado version and `ip_repo_paths`, updates schematic layout (`regenerate_bd_layout`), and saves `.bd`/`.xpr` + `.tcl`. Strict CI/CD rule: call **only** after `xilinx_report_ip_status` and explicit user approval.

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `work_dir` | `string` | No | `"."` | Relative project directory (always pass `"."`). |
| `ip_names` | `string` | No | `""` | Optional comma-separated IP instance names to upgrade (e.g., `"gpu_rgb2dvi_0_0, gpu_clk_wiz_0_0"`). Upgrades all locked/out-of-date IPs if empty. |
| `bd_name` | `string` | No | `""` | Optional Block Design name if multiple `.bd` projects exist in `build/bd_proj/`. |

* **Returns (`STATUS: PASS`):** List of upgraded IP instances (`IP_UPGRADED`) and updated GUI project / TCL export paths.

---

### 7. `xilinx_inspect_bd` *(BD Inspection — Vivado `get_bd_cells` / `get_bd_pins` / `get_bd_intf_pins`)*

Inspects the Block Design in `build/bd_proj/` and lists all IP cells (with VLNV), external ports/interfaces, exact pin and interface names (distinguishing `CONNECTED`, `CONNECTED_VIA_INTF`, and `UNCONNECTED`), and AXI address segments.

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `work_dir` | `string` | No | `"."` | Relative project directory (always pass `"."`). |
| `bd_name` | `string` | No | `""` | Optional Block Design name if multiple `.bd` projects exist in `build/bd_proj/`. |

* **Returns (`STATUS: PASS`):** Full inventory of BD cells, external ports/interfaces, pin connectivity, and `BD_ADDR_SEGS`.
---

### 8. `xilinx_bd_add_ip` *(BD Step 2 — Vivado `create_bd_cell` + `apply_bd_automation`)*

Adds a Xilinx IP core (via `ip_vlnv`) OR a custom RTL module (via `module_name` + `rtl_files`) into the Block Design, applies optional `CONFIG.*` properties and official `apply_bd_automation` rules (pulling board presets from `preset.xml`), updates GUI layout (`regenerate_bd_layout`), saves `.bd`/`.xpr` + `.tcl`, and lists all pins of the new cell.

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `cell_name` | `string` | **Yes** | — | Instance name in Block Design (e.g., `"processing_system7_0"` or `"axi_gpio_0"`). |
| `work_dir` | `string` | No | `"."` | Relative project directory (always pass `"."`). |
| `ip_vlnv` | `string` | No | `""` | Exact Xilinx/third-party IP VLNV (e.g., `"xilinx.com:ip:axi_gpio:2.0"`). Specify either `ip_vlnv` or `module_name`. |
| `module_name` | `string` | No | `""` | Custom RTL module name to instantiate via `-type module` (use instead of `ip_vlnv`). |
| `rtl_files` | `string` | No | `""` | Comma-separated relative `.v`/`.sv` files needed when `module_name` is used. |
| `config_dict` | `string` | No | `""` | Comma-separated IP configuration pairs (e.g., `"CONFIG.C_GPIO_WIDTH=2, CONFIG.C_ALL_OUTPUTS=1"`). |
| `run_automation` | `boolean` | No | `false` | Run Vivado `apply_bd_automation` after adding the cell. |
| `automation_rule` | `string` | No | `""` | Automation rule VLNV when `run_automation=True` (e.g., `"xilinx.com:bd_rule:axi4"`). |
| `automation_options` | `string` | No | `""` | Tcl dictionary options for `apply_bd_automation` (e.g., `"Master {/processing_system7_0/M_AXI_GP0} Clk {Auto}"`). |
| `bd_name` | `string` | No | `""` | Optional Block Design name if multiple exist. |

* **Returns (`STATUS: PASS`):** Exact pin and interface list (`INTF_PIN`, `PIN`) of the newly added cell.

---

### 9. `xilinx_bd_connect` *(BD Step 3 — Vivado `connect_bd_net` / `connect_bd_intf_net` / `make_bd_pins_external`)*

Connects two exact Block Design pins or interface pins (`source` <-> `target`) OR promotes `source` to an external top-level port/interface (`make_external=True`). Updates GUI layout (`regenerate_bd_layout`) and saves `.bd`/`.xpr` + `.tcl`.

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `source` | `string` | **Yes** | — | Exact source BD pin or interface pin from `xilinx_inspect_bd` (e.g., `"processing_system7_0/FCLK_CLK0"`). |
| `work_dir` | `string` | No | `"."` | Relative project directory (always pass `"."`). |
| `target` | `string` | No | `""` | Exact destination BD pin or interface pin (required unless `make_external=True`). |
| `make_external` | `boolean` | No | `false` | Promote `source` pin/interface to a top-level external port/interface. |
| `external_name` | `string` | No | `""` | Optional external port name when `make_external=True`. |
| `bd_name` | `string` | No | `""` | Optional Block Design name if multiple exist. |

* **Returns (`STATUS: PASS`):** Confirmation of created net/interface connection and updated GUI project path.

---

### 10. `xilinx_generate_bd_wrapper` *(BD Step 4 — Vivado `validate_bd_design` + `generate_target all` + `make_wrapper`)*

Assigns AXI address segments (`assign_bd_address`), validates the Block Design (`validate_bd_design`), generates all IP synthesis targets (`generate_target all`), creates `<bd_name>_wrapper.v` in `work_dir`, and reports the AXI address map.

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `work_dir` | `string` | No | `"."` | Relative project directory (always pass `"."`). |
| `bd_name` | `string` | No | `""` | Optional Block Design name if multiple exist. |
| `assign_addresses` | `boolean` | No | `true` | Automatically assign unmapped AXI address segments via `assign_bd_address`. |

* **Returns (`STATUS: PASS`):** Path to generated `<bd_name>_wrapper.v` (`top_module`), AXI address map (`BD_ADDR_MAP`), and GUI `.xpr` project path.
---

### 11. `xilinx_synth_design` *(Step 1 — Vivado `synth_design`)*

Synthesizes all non-testbench `.v` and `.sv` files in `work_dir` (and automatically loads `build/bd_proj/*.bd` with its `ip_repo_paths` if present) in non-project mode, saving `build/post_synth.dcp`. Requires explicit `top_module` and `part` identifiers (never guessed). Fails if multiple `.xdc` files exist in `work_dir` without `xdc_filename`.

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `top_module` | `string` | **Yes** | — | Exact top-level RTL/wrapper module name (e.g., `"led_blinker_top"` or `"gpu_wrapper"`). |
| `part` | `string` | **Yes** | — | Exact target AMD/Xilinx FPGA/SoC part number (e.g., `"xc7z020clg484-1"`; never guessed). |
| `work_dir` | `string` | No | `"."` | Relative directory path containing synthesizable `.v`/`.sv` files (`tb_*` files are excluded). |
| `clock_port` | `string` | No | `""` | Optional top-level clock port name (e.g., `"clk_50"`) for virtual `create_clock`. |
| `clock_period_ns` | `float` | No | `10.0` | Virtual clock period in nanoseconds. |
| `xdc_filename` | `string` | No | `""` | Relative `.xdc` constraints file path (required if > 1 `.xdc` file exists in `work_dir`). |

* **Returns (`STATUS: PASS`):** Relative paths to `build/post_synth.dcp` and `build/synth.log`, timing estimate (`WNS`/`TNS`), resource utilization (`LUT`, `FF`, `BRAM`, `DSP`), and exact fabric net names (`SYNTH_CLOCK_NETS`, `SYNTH_PROBEABLE_NETS`).

---

### 12. `xilinx_setup_debug` *(Step 2 — Vivado `create_debug_core` / `implement_debug_core`)*

Opens `build/post_synth.dcp`, instantiates an ILA debug core (`u_ila_0`), groups bus bits into vector probes, configures `dbg_hub` (`C_USER_SCAN_CHAIN`, `dbg_hub/clk`, and optional `C_CLK_INPUT_FREQ_HZ`), runs `implement_debug_core`, and saves `build/post_ila.dcp`. Strict mode: fails immediately if `clk_net` or any requested net in `debug_nets` is not found in the synthesized netlist.

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `clk_net` | `string` | **Yes** | — | Exact sampling clock net name from `SYNTH_CLOCK_NETS` (e.g., `"clk_50_IBUF_BUFG"`). |
| `work_dir` | `string` | No | `"."` | Relative project working directory containing `build/post_synth.dcp`. |
| `debug_nets` | `string` | No | `""` | Comma-separated exact net names to probe from `SYNTH_PROBEABLE_NETS`. Uses existing `MARK_DEBUG` nets if omitted. |
| `sample_depth` | `integer` | No | `1024` | ILA capture buffer depth (power of 2: `1024` to `131072`). |
| `input_pipe_stages` | `integer` | No | `1` | Pipeline register stages on ILA probes for timing closure. |
| `clk_freq_hz` | `integer` | No | `0` | Optional explicit `dbg_hub` input clock frequency in Hz. Leave `0` to derive from XDC `create_clock`. |
| `user_scan_chain` | `integer` | No | `1` | BSCAN user scan chain index (`1`..`4`) for `dbg_hub`. |
| `dcp_filename` | `string` | No | `"build/post_synth.dcp"` | Relative input checkpoint path. |

* **Returns (`STATUS: PASS`):** Relative paths to `build/post_ila.dcp` and `build/setup_debug.log`, resolved sampling clock (`ILA_RESOLVED_CLK`), and per-probe mapping table.

---

### 13. `xilinx_get_debug_cores` *(Vivado `get_debug_cores` / `get_debug_ports`)*

Opens a synthesized or routed `.dcp` checkpoint (`build/post_ila.dcp` or `build/post_route.dcp`) in non-project mode and inspects all instantiated debug cores (`dbg_hub`, `u_ila_*`), their connected clock nets, and `C_USER_SCAN_CHAIN` settings.

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `work_dir` | `string` | No | `"."` | Relative path to the project directory (always pass `"."`). |
| `dcp_filename` | `string` | No | `"build/post_route.dcp"` | Relative path to the `.dcp` checkpoint file to inspect. |

* **Returns (`STATUS: PASS`):** List of `DEBUG_CORES` and per-core `CORE_INFO` (`CLK_NETS`, `C_USER_SCAN_CHAIN`).

---

### 14. `xilinx_implement_design` *(Step 3 — Vivado `opt_design` → `place_design` → `route_design`)*

Opens `build/post_ila.dcp` (if present) or `build/post_synth.dcp`, runs physical optimization, placement, and routing (`opt_design`, `place_design`, `route_design`), and saves `build/post_route.dcp`. Fails immediately if neither checkpoint exists or if multiple `.xdc` files exist in `work_dir` without an explicit `xdc_filename`.

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `work_dir` | `string` | No | `"."` | Relative project working directory containing `build/post_synth.dcp` or `build/post_ila.dcp`. |
| `dcp_filename` | `string` | No | `""` | Optional relative input checkpoint path (defaults to `build/post_ila.dcp` if present, else `build/post_synth.dcp`). |
| `xdc_filename` | `string` | No | `""` | Relative `.xdc` constraints filename (required if > 1 `.xdc` file exists in `work_dir`). |
| `allow_unconstrained_pins` | `boolean` | No | `false` | User-only override to downgrade `NSTD-1` / `UCIO-1` DRC checks to warnings (never enabled automatically). |

* **Returns (`STATUS: PASS`):** Relative paths to `build/post_route.dcp` and `build/implement.log`, post-route timing closure (`MET` / `VIOLATED` with `WNS`/`TNS`), and resource utilization.

---

### 15. `xilinx_write_bitstream` *(Step 4 — Vivado `write_bitstream` / `write_debug_probes` / `write_hw_platform`)*

Opens `build/post_route.dcp` and exports hardware configuration and debug artifacts into `build/`: standard JTAG bitstream (`.bit`), raw binary bitstream via `-bin_file` (`.bin`), ILA/VIO debug probes (`.ltx`), and optional fixed hardware platform archive (`.xsa`). Aligned 1:1 with Vivado `write_bitstream <file>`: `bit_name` is strictly required and never guessed.

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `bit_name` | `string` | **Yes** | — | Base filename without extension for generated artifacts, matching `top_module` (e.g., `"led_blinker_top"`). |
| `work_dir` | `string` | No | `"."` | Relative project working directory containing `build/post_route.dcp`. |
| `dcp_filename` | `string` | No | `"build/post_route.dcp"` | Relative input routed checkpoint path. |
| `generate_bit` | `boolean` | No | `true` | Write standard JTAG `.bit` bitstream. |
| `generate_bin` | `boolean` | No | `true` | Write raw `.bin` bitstream for Linux FPGA Manager. |
| `generate_ltx` | `boolean` | No | `true` | Write `.ltx` debug probes file when debug cores exist in the design. |
| `export_xsa` | `boolean` | No | `false` | Export fixed `.xsa` hardware platform archive (set `true` only for Zynq PS7 / MicroBlaze designs). |
| `allow_unconstrained_pins` | `boolean` | No | `false` | User-only override to downgrade `NSTD-1` / `UCIO-1` DRC checks to warnings. |

* **Returns (`STATUS: PASS`):** Relative path to `build/bitstream.log` and a list of generated artifacts with file sizes in KB.
---

### 16. `xilinx_get_hw_targets` *(Vivado `get_hw_targets` / `get_hw_devices`)*

Sweeps stale `cs_server`/`xsdb` locks, connects to the running Xilinx `hw_server` instance, and enumerates all connected JTAG programmers (`HW_TARGET`) along with the physical FPGA and SoC TAP devices (`HW_DEVICE`) visible on each scan chain.

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `hw_server_url` | `string` | No | `"127.0.0.1:3121"` | Host and port of the Xilinx Hardware Server (`hw_server`). |

* **Returns (`STATUS: PASS`):** Detected JTAG target URIs and device part identifiers (e.g., `xc7z020`, `arm_dap`).

---

### 17. `xilinx_get_hw_ilas` *(Vivado `get_hw_ilas`)*

Opens a selected JTAG target, attaches `.ltx` probe definitions (`PROBES.FILE` and `FULL_PROBES.FILE`), refreshes the programmable FPGA device (automatically skipping `arm_dap`), and lists all active ILA cores, their buffer depth (`DATA_DEPTH`/`MAX_DATA_DEPTH`), trigger capabilities (`TRIGGER_MODE`, `TRIGGER_CONDITION`, `CAPTURE_MODE`), and exact probe names/widths (`ILA_PROBE`). Fails immediately if multiple JTAG targets or FPGA devices exist without explicit masks, or if `[Labtools 27-3361]` occurs (`HARDWARE DIAGNOSTIC (STOP)`).

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `target_mask` | `string` | No | `""` | Substring or serial ID of the JTAG target (required if > 1 JTAG target is connected). |
| `device_mask` | `string` | No | `""` | Substring or part name of the FPGA device (e.g., `"xc7z020"`; required if > 1 FPGA is on the chain). |
| `ltx_path` | `string` | No | `""` | Optional relative path to the `.ltx` debug probes file (e.g., `"build/led_blinker_top.ltx"`). |
| `hw_server_url` | `string` | No | `"127.0.0.1:3121"` | Host and port of the Xilinx Hardware Server. |

* **Returns (`STATUS: PASS`):** Active `HW_ILA` instances, trigger configuration properties, and `ILA_PROBE` names/widths (`CAN_TRIGGER`).

---

### 18. `xilinx_program_hw_devices` *(Step 5 — Vivado `program_hw_devices`)*

Programs the target AMD/Xilinx FPGA over JTAG with a `.bit` bitstream (automatically skipping `arm_dap` on Zynq SoCs), attaches `.ltx` debug probes if `ltx_path` is provided, verifies `BIT14_DONE_PIN`, and reports detected ILA cores. Strict mode: fails if `ltx_path` is missing on disk, if multiple JTAG targets/devices are present without explicit masks, or if `[Labtools 27-3361]` occurs (`HARDWARE DIAGNOSTIC (STOP)`).

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `bit_path` | `string` | **Yes** | — | Relative path to the `.bit` bitstream file (e.g., `"build/led_blinker_top.bit"`). |
| `ltx_path` | `string` | No | `""` | Relative path to the `.ltx` debug probes file (e.g., `"build/led_blinker_top.ltx"`). |
| `target_mask` | `string` | No | `""` | Optional JTAG target substring/serial filter (required if > 1 JTAG target exists). |
| `device_mask` | `string` | No | `""` | Optional FPGA device substring filter (e.g., `"xc7z020"`; required if > 1 FPGA exists). |
| `hw_server_url` | `string` | No | `"127.0.0.1:3121"` | Host and port of the Xilinx Hardware Server. |

* **Returns (`STATUS: PASS`):** Confirmation of device programming (`DONE_PIN=1`), attached probes filename, and count/depth of active `HW_ILA` cores.

---

### 19. `xilinx_run_hw_ila` *(Step 6 — Vivado `run_hw_ila` / `wait_on_hw_ila` / `upload_hw_ila_data`)*

Sweeps stale `cs_server`/`xsdb` locks, arms the exact ILA core (`ila_name`) on physical hardware, optionally configures capture depth (`CONTROL.DATA_DEPTH`), waits for explicit trigger conditions (levels or rising/falling edges `1'bR`/`1'bF`/`1'bB`) or `-trigger_now`, uploads the sample buffer, and formats a **terminal-fitted ASCII digital timing diagram centered around the `TRIGGER` sample** alongside a **Markdown sample table**.

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `ila_name` | `string` | **Yes** | — | Exact ILA core name from `xilinx_get_hw_ilas` (e.g., `"hw_ila_1"`). |
| `ltx_path` | `string` | No | `""` | Relative path to the `.ltx` probes file (e.g., `"build/led_blinker_top.ltx"`) to resolve signal names. |
| `trigger_conditions` | `string` | No | `""` | Comma-separated AND-combined trigger expressions using exact probe names from `xilinx_get_hw_ilas`: supports levels (`tick_1hz == 1'b1`, `count_reg[3:0] == 4'h5`), edges (`1'bR` rising, `1'bF` falling, `1'bB` both), and don't-cares (`4'b1XX0`). Operators: `==`, `!=`, `<`, `>`, `<=`, `>=`. Leave empty when `trigger_immediate=True`. |
| `trigger_immediate` | `boolean` | No | `false` | Trigger immediately (`run_hw_ila -trigger_now`) without waiting for trigger conditions. |
| `trigger_position` | `integer` | No | `16` | Sample index of the trigger event inside the capture window (`0` to `data_depth - 1`). |
| `data_depth` | `integer` | No | `0` | Runtime capture window sample count (`CONTROL.DATA_DEPTH`, power of 2 `<= MAX_DATA_DEPTH`, e.g. `64`, `128`, `256`, `1024`). `0` uses full synthesized depth. |
| `target_mask` | `string` | No | `""` | Optional JTAG target substring filter (required if > 1 JTAG target exists). |
| `device_mask` | `string` | No | `""` | Optional FPGA device substring filter (e.g., `"xc7z020"`; required if > 1 FPGA exists). |
| `hw_server_url` | `string` | No | `"127.0.0.1:3121"` | Host and port of the Xilinx Hardware Server. |
| `wait_timeout_sec` | `integer` | No | `10` | Maximum seconds to wait for the hardware trigger event. |

* **Returns (`STATUS: PASS`):** Total captured sample count, a terminal-width-fitted ASCII digital waveform diagram centered on the trigger (` ```text ... ``` `), and a Markdown table of sampled signal values (up to 40 rows around trigger).
---

### 20. `xilinx_report_timing_summary` *(Vivado `report_timing_summary` + `report_clock_interaction`)*

Opens a `.dcp` checkpoint (`build/post_route.dcp` or `build/post_synth.dcp`), generates detailed setup/hold timing reports and clock-domain crossing (CDC) interaction tables in `build/timing_summary.rpt` and `build/clock_interaction.rpt`, and returns a concise summary of `WNS`/`TNS`/`WHS`/`THS`, worst critical paths (`Source`, `Destination`, `Slack`, `Data Path Delay`), and unsafe clock crossings.

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `work_dir` | `string` | No | `"."` | Relative project directory (always pass `"."`). |
| `dcp_filename` | `string` | No | `"build/post_route.dcp"` | Relative `.dcp` checkpoint path (can also inspect `"build/post_synth.dcp"`). |
| `max_paths` | `integer` | No | `5` | Number of worst timing paths to extract (`1`..`50`). |
| `check_cdc` | `boolean` | No | `true` | Also run `report_clock_interaction` to inspect clock-domain crossings. |

* **Returns (`STATUS: PASS`):** Relative paths to generated `.rpt` files, Design Timing Summary table, worst timing path breakdowns, and Clock Domain Interaction (`CDC`) classification.

---

### 21. `xilinx_bd_set_property` *(BD Edit — Vivado `set_property -dict [list CONFIG.PARAM VALUE] [get_bd_cells ...]`)*

Modifies configuration parameters (`CONFIG.*`) of an existing IP cell in the Block Design (`build/bd_proj/`) without deleting or recreating it, updates GUI layout (`regenerate_bd_layout`), saves `.bd`/`.xpr`, and exports `.tcl`.

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `cell_name` | `string` | **Yes** | — | Exact IP instance name from `xilinx_inspect_bd` (e.g., `"clk_wiz_0"` or `"axi_gpio_0"`). |
| `config_dict` | `string` | **Yes** | — | Comma-separated configuration pairs (e.g., `"CONFIG.CLKOUT1_REQUESTED_OUT_FREQ=148.5, CONFIG.USE_RESET=false"`). |
| `work_dir` | `string` | No | `"."` | Relative project directory (always pass `"."`). |
| `bd_name` | `string` | No | `""` | Optional Block Design name if multiple `.bd` projects exist in `build/bd_proj/`. |

* **Returns (`STATUS: PASS`):** Confirmation of updated IP properties and paths to updated GUI `.xpr` and exported `.tcl`.

---

### 22. `xilinx_bd_delete` *(BD Edit — Vivado `delete_bd_objs`)*

Deletes specified IP cells, nets, interface nets, or external ports/interfaces from the Block Design (`build/bd_proj/`), updates GUI layout (`regenerate_bd_layout`), saves `.bd`/`.xpr`, and exports `.tcl`.

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `objects` | `string` | **Yes** | — | Comma-separated exact BD object names from `xilinx_inspect_bd` (e.g., `"axi_gpio_0, user_leds"`). |
| `work_dir` | `string` | No | `"."` | Relative project directory (always pass `"."`). |
| `bd_name` | `string` | No | `""` | Optional Block Design name if multiple `.bd` projects exist in `build/bd_proj/`. |

* **Returns (`STATUS: PASS`):** List of deleted BD objects (`BD_DELETED`) and paths to updated GUI `.xpr` and exported `.tcl`.

---

### 23. `xilinx_get_hw_vios` *(Vivado `get_hw_vios` / `refresh_hw_vio`)*

Sweeps stale `cs_server`/`xsdb` locks, connects to `hw_server`, attaches `.ltx` probe definitions, refreshes the programmable FPGA device (automatically skipping `arm_dap`), and lists all active Virtual Input/Output (VIO) cores along with their input (`probe_in`) and output (`probe_out`) probes, bit widths, and current live values (`INPUT_VALUE`, `OUTPUT_VALUE`).

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `target_mask` | `string` | No | `""` | Substring or serial ID of the JTAG target (required if > 1 JTAG target is connected). |
| `device_mask` | `string` | No | `""` | Substring or part name of the FPGA device (e.g., `"xc7z020"`; required if > 1 FPGA is on the chain). |
| `ltx_path` | `string` | No | `""` | Optional relative path to the `.ltx` debug probes file (e.g., `"build/design_top.ltx"`). |
| `hw_server_url` | `string` | No | `"127.0.0.1:3121"` | Host and port of the Xilinx Hardware Server. |

* **Returns (`STATUS: PASS`):** Active `HW_VIO` instances and `VIO_PROBE` names, directions, widths, and live values.

---

### 24. `xilinx_set_hw_vio` *(Vivado `set_property OUTPUT_VALUE` + `commit_hw_vio` + `refresh_hw_vio`)*

Sweeps stale `cs_server`/`xsdb` locks, drives virtual output probes (`probe_out`) on a hardware VIO core over JTAG without touching physical board buttons/switches, commits the new values to the FPGA fabric (`commit_hw_vio`), and reads back updated live VIO probe states.

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `vio_name` | `string` | **Yes** | — | Exact VIO core name from `xilinx_get_hw_vios` (e.g., `"hw_vio_1"`). |
| `probe_values` | `string` | **Yes** | — | Comma-separated `probe_name=value` assignments for output probes (e.g., `"rst_n=1, mode_sel=3"` or `"data_in=FF"`). |
| `ltx_path` | `string` | No | `""` | Relative path to the `.ltx` debug probes file (e.g., `"build/design_top.ltx"`) to resolve probe names. |
| `radix` | `string` | No | `"HEX"` | Value radix for `OUTPUT_VALUE` (`"HEX"`, `"BINARY"`, or `"UNSIGNED"`). |
| `target_mask` | `string` | No | `""` | Optional JTAG target substring filter (required if > 1 JTAG target exists). |
| `device_mask` | `string` | No | `""` | Optional FPGA device substring filter (e.g., `"xc7z020"`; required if > 1 FPGA exists). |
| `hw_server_url` | `string` | No | `"127.0.0.1:3121"` | Host and port of the Xilinx Hardware Server. |

* **Returns (`STATUS: PASS`):** Confirmation of committed VIO values (`VIO_COMMITTED`) and refreshed live values of all probes in the VIO core.
---

### 25. `xilinx_apply_bd_automation` *(BD Automation — 1:1 Vivado `apply_bd_automation`)*

Runs official Vivado Block Design connection automation (`xilinx.com:bd_rule:axi4`, `xilinx.com:bd_rule:processing_system7`, `xilinx.com:bd_rule:clkrst`, `xilinx.com:bd_rule:board`) on existing BD interface pins, pins, or cells (`target_objects`). Automatically inserts AXI Interconnect / SmartConnect protocol converters (e.g. `AXI3 <-> AXI4-Lite`), clock nets, and resets, updates schematic layout (`regenerate_bd_layout`), and saves `.bd`/`.xpr` + `.tcl`.

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `rule` | `string` | **Yes** | — | Official Vivado BD rule VLNV (e.g., `"xilinx.com:bd_rule:axi4"`, `"xilinx.com:bd_rule:processing_system7"`, `"xilinx.com:bd_rule:clkrst"`). |
| `target_objects` | `string` | **Yes** | — | Comma-separated exact BD interface pins, pins, or cells from `xilinx_inspect_bd` (e.g., `"VDMA/S_AXI_LITE, VTC/ctrl, clk_wiz_0/s_axi_lite"` or `"processing_system7_0/S_AXI_HP0"`). |
| `config` | `string` | No | `""` | Optional Vivado `-config` dictionary string (e.g., `"Master {/processing_system7_0/M_AXI_GP0} Clk {Auto}"` or `"Master {/VDMA/M_AXI_MM2S} Clk {Auto}"`). |
| `work_dir` | `string` | No | `"."` | Relative project directory (always pass `"."`). |
| `bd_name` | `string` | No | `""` | Optional Block Design name if multiple `.bd` projects exist in `build/bd_proj/`. |

* **Returns (`STATUS: PASS`):** Confirmation of applied automation rules (`AUTOMATION_APPLIED`) and paths to updated GUI `.xpr` and exported `.tcl`.

---

### 26. `xilinx_read_log` *(Vivado Messages-style Log & Report Reader)*

Safely inspects Vivado `.log` or `.rpt` files inside `<work_dir>/build/`. Mirrors the **Vivado GUI Messages** window by folding repeated Vivado Message IDs (e.g. `[Board 49-26]`, `[Place 30-68]`, `[Common 17-55]`)—displaying the first occurrence sorted by severity (`ERROR` -> `CRITICAL WARNING` -> `WARNING` -> `INFO`) alongside `(+N more [ID])`—and allows expanding any specific message group via `expand_id`.

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `work_dir` | `string` | No | `"."` | Relative project directory (always pass `"."`). |
| `log_file` | `string` | No | `"build/synth.log"` | Relative path to a `.log` or `.rpt` file inside `build/` (e.g., `"build/synth.log"`, `"build/implement.log"`, `"build/timing_summary.rpt"`). |
| `filter_pattern` | `string` | No | `"ERROR\|CRITICAL WARNING\|WARNING"` | Case-insensitive regex to filter lines. Leave empty for raw tail. |
| `expand_id` | `string` | No | `""` | Optional Vivado Message ID to expand all occurrences (e.g., `"Place 30-68"` or `"Common 17-55"`). |
| `tail_lines` | `integer` | No | `40` | Maximum number of lines/groups to return (`1`..`150`). |

* **Returns (`STATUS: PASS`):** Folded Vivado Messages summary (or expanded occurrences for `expand_id`), capped to prevent context overflow.
---

### 27. `xilinx_report_drc` *(CI/CD Gate — 1:1 Vivado `report_drc` + `report_io`)*

Opens a `.dcp` checkpoint (`build/post_route.dcp` or `build/post_synth.dcp`), runs full Design Rule Checks (`report_drc`) and top-level I/O pinout checks (`report_io`), writes `build/drc.rpt` and `build/io.rpt`, and returns structured DRC rule violation counts and unconstrained I/O ports (`UNCONSTRAINED_PORTS_COUNT`) for CI/CD gate evaluation.

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `work_dir` | `string` | No | `"."` | Relative project directory (always pass `"."`). |
| `dcp_filename` | `string` | No | `"build/post_route.dcp"` | Relative `.dcp` checkpoint path (can also inspect `"build/post_synth.dcp"`). |
| `check_io` | `boolean` | No | `true` | Also run `report_io` to detect ports missing `PACKAGE_PIN` or `IOSTANDARD`. |

* **Returns (`STATUS: PASS`):** Relative paths to `build/drc.rpt` and `build/io.rpt`, grouped DRC rule violation counts, and unconstrained port list.

---

### 28. `xilinx_report_methodology` *(CI/CD Gate — 1:1 Vivado `report_methodology` + `report_cdc`)*

Opens a `.dcp` checkpoint, runs UltraFast Design Methodology checks (`report_methodology`, detecting `TIMING-*`, `LATCH-*`, `SYNTH-*`) and structural Clock-Domain Crossing checks (`report_cdc`, detecting `CDC-1`..`CDC-15`), writes `build/methodology.rpt` and `build/cdc.rpt`, and returns structured rule violation summaries for CI/CD sign-off gates.

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `work_dir` | `string` | No | `"."` | Relative project directory (always pass `"."`). |
| `dcp_filename` | `string` | No | `"build/post_route.dcp"` | Relative `.dcp` checkpoint path. |
| `check_cdc` | `boolean` | No | `true` | Also run `report_cdc -details` to inspect structural CDC synchronizers. |

* **Returns (`STATUS: PASS`):** Relative paths to `build/methodology.rpt` and `build/cdc.rpt`, Methodology violation groups, and structural CDC violation groups.

---

### 29. `xilinx_report_power` *(CI/CD Gate — 1:1 Vivado `report_power`)*

Opens a `.dcp` checkpoint (`build/post_route.dcp` or `build/post_synth.dcp`), runs vectorless power and thermal estimation (`report_power`), writes `build/power.rpt`, and extracts `Total On-Chip Power (W)`, `Dynamic (W)`, `Device Static (W)`, `Junction Temp (C)`, `Thermal Margin`, `Effective TJA (C/W)`, and `Confidence Level` for CI/CD thermal budget verification.

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `work_dir` | `string` | No | `"."` | Relative project directory (always pass `"."`). |
| `dcp_filename` | `string` | No | `"build/post_route.dcp"` | Relative `.dcp` checkpoint path. |

* **Returns (`STATUS: PASS`):** Relative path to `build/power.rpt` and parsed on-chip power and thermal metrics.

---

### 30. `xilinx_write_project_tcl` *(CI/CD Export — 1:1 Vivado `write_project_tcl`)*

Exports an existing Vivado `.xpr` project (auto-detecting `build/bd_proj/*.xpr` when `xpr_filename` is omitted) into a clean, portable, version-control-friendly Tcl script (`output_tcl`) with relative paths (`-paths_relative_to`) so a headless CI/CD runner can reconstruct the entire project from clean RTL/XDC/BD sources without committing binary `.xpr`/`.cache`/`.runs` directories.

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `work_dir` | `string` | No | `"."` | Relative project directory (always pass `"."`). |
| `output_tcl` | `string` | No | `"recreate_project.tcl"` | Relative path for the exported project Tcl script (e.g., `"build/recreate_gpu.tcl"`). |
| `xpr_filename` | `string` | No | `""` | Optional relative path to a specific `.xpr` project. Auto-detects `build/bd_proj/*.xpr` if omitted. |
| `use_bd_tcl` | `boolean` | No | `true` | Reference `.bd` files cleanly (`-use_bd_files`) without copying generated IP outputs. |
| `force` | `boolean` | No | `true` | Overwrite `output_tcl` if it already exists. |

* **Returns (`STATUS: PASS`):** Relative path and file size (KB) of the exported portable Tcl reconstruction script.

---

### 31. `xilinx_bd_disconnect` *(BD Edit — 1:1 Vivado `disconnect_bd_net` / `disconnect_bd_intf_net`)*

Disconnects one or more Block Design pins or interface pins (`pins`) from their currently attached nets without deleting the nets themselves or other connected branches, updates GUI schematic layout (`regenerate_bd_layout`), and saves `.bd`/`.xpr` + `.tcl`.

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `pins` | `string` | **Yes** | — | Comma-separated exact BD pin or interface pin names from `xilinx_inspect_bd` (e.g., `"VIDEO2RGB/aresetn"`). |
| `work_dir` | `string` | No | `"."` | Relative project directory (always pass `"."`). |
| `bd_name` | `string` | No | `""` | Optional Block Design name if multiple `.bd` projects exist in `build/bd_proj/`. |

* **Returns (`STATUS: PASS`):** Confirmation of disconnected pins/interfaces (`BD_DISCONNECTED_PIN` / `BD_DISCONNECTED_INTF`) and updated GUI project / TCL export paths.
