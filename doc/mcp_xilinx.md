## Xilinx Vivado Hardware & Implementation Tools (`modules/xilinx.py`)

The `xilinx` module provides atomic, checkpoint-driven MCP tools aligned 1:1 with native **AMD/Xilinx Vivado TCL** commands. All intermediate Design Checkpoints (`.dcp`), reports (`.rpt`), logs (`.log`), and output artifacts (`.bit`, `.bin`, `.ltx`, `.xsa`) are isolated inside `<work_dir>/build/`.

### Pipeline Architecture

```text
[Step 0] xilinx_inspect_project     ──► Discovers RTL/TB/XDC files & build state (DONE / STALE / PENDING)
         xilinx_reset_run           ──► Cleans `<work_dir>/build/` while preserving RTL & XDC sources
   │
[Step 1] xilinx_synth_design        ──► Non-project `synth_design` -> build/post_synth.dcp
   │
[Step 2] xilinx_setup_debug         ──► Inserts ILA (`u_ila_0`) + connects `dbg_hub/clk` -> build/post_ila.dcp
   │
[Step 3] xilinx_implement_design    ──► `opt_design` -> `place_design` -> `route_design` -> build/post_route.dcp
   │
[Step 4] xilinx_write_bitstream     ──► Exports `.bit`, `.bin`, `.ltx`, and `.xsa` (PetaLinux/Vitis)
   │
[Step 5] xilinx_program_hw_devices  ──► JTAG programming (`program_hw_devices`) + attaches `.ltx` probes
   │
[Step 6] xilinx_run_hw_ila          ──► Arms ILA trigger (`run_hw_ila`), uploads buffer & returns waveform table
```

---

### 1. `xilinx_inspect_project` *(Step 0 — Discovery & Pipeline State Check)*

Fast pure-Python inspection of `work_dir`. Parses RTL module headers and port lists, detects testbenches and `.xdc` constraint files, and evaluates source timestamps against `build/` artifacts (`DONE`, `STALE`, or `PENDING`).

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `work_dir` | `string` | No | `"."` | Path to the RTL project directory. |

* **Returns (`STATUS: PASS`):** Recommended next action, per-stage status (`Step 1`–`Step 4`), parsed RTL modules/ports, testbench list, XDC status, and existing artifacts in `build/`.

---

### 2. `xilinx_reset_run` *(Vivado `reset_run` Equivalent)*

Safely deletes all generated build checkpoints, reports, logs, and bitstream/XSA artifacts inside `<work_dir>/build/` while preserving all RTL (`.v`/`.sv`) and constraint (`.xdc`) source files.

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `work_dir` | `string` | No | `"."` | Path to the RTL project directory. |

* **Returns (`STATUS: PASS`):** Count of removed items from `build/` and confirmation that source files were preserved.

---

### 3. `xilinx_synth_design` *(Step 1 — Vivado `synth_design`)*

Synthesizes all non-testbench `.v` and `.sv` files in `work_dir` in non-project mode and saves `build/post_synth.dcp` (automatically clearing stale `post_ila.dcp` / `post_route.dcp`). If `clock_port` is provided without an explicit `.xdc`, persists a virtual clock in `build/virtual_clock.xdc` so downstream routing evaluates timing closure.

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `work_dir` | `string` | **Yes** | — | Directory containing synthesizable `.v`/`.sv` files (`tb_*` files are excluded). |
| `top_module` | `string` | **Yes** | — | Top-level RTL module name. |
| `part` | `string` | No | `"xc7z020clg400-1"` | Target AMD/Xilinx FPGA/SoC part identifier. |
| `clock_port` | `string` | No | `""` | Optional top-level clock port name (e.g., `"clk"`) for virtual `create_clock`. |
| `clock_period_ns` | `float` | No | `10.0` | Virtual clock period in nanoseconds. |
| `xdc_filename` | `string` | No | `""` | Optional `.xdc` constraints file path. |
| `timeout_seconds` | `integer` | No | `300` | Maximum execution time in seconds. |

* **Returns (`STATUS: PASS`):** Paths to `build/post_synth.dcp` and `build/synth.log`, timing estimate (`WNS`/`TNS`), resource utilization (`LUT`, `FF`, `BRAM`, `DSP`), critical warnings, and exact fabric net names (`SYNTH_CLOCK_NETS`, `SYNTH_PROBEABLE_NETS`) for `xilinx_setup_debug`.

---

### 4. `xilinx_setup_debug` *(Step 2 — Vivado `create_debug_core` / `implement_debug_core`)*

Opens `build/post_synth.dcp`, instantiates an ILA debug core (`u_ila_0`), connects both `u_ila_0/clk` and `dbg_hub/clk`, groups bus bits into vector probes, and saves `build/post_ila.dcp`. Automatically resolves top-level port names (e.g., `count`, `enable`) to internal fabric nets (`count_OBUF[*]`, `enable_IBUF`).

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `work_dir` | `string` | **Yes** | — | Project working directory containing `build/post_synth.dcp`. |
| `clk_net` | `string` | **Yes** | — | Sampling clock net name (e.g., `"clk_IBUF_BUFG"` or `"clk"`). |
| `debug_nets` | `string` | No | `""` | Comma-separated net names to probe (e.g., `"count, enable, rst_n"`). Uses existing `MARK_DEBUG` nets if omitted. |
| `sample_depth` | `integer` | No | `1024` | ILA capture buffer depth (power of 2: `1024` to `131072`). |
| `input_pipe_stages` | `integer` | No | `1` | Pipeline register stages on ILA probes for timing closure. |
| `dcp_filename` | `string` | No | `"build/post_synth.dcp"` | Input checkpoint path relative to `work_dir`. |
| `timeout_seconds` | `integer` | No | `300` | Maximum execution time in seconds. |

* **Returns (`STATUS: PASS`):** Path to `build/post_ila.dcp` and `build/setup_debug.log`, resolved sampling clock (`ILA_RESOLVED_CLK`), and per-probe mapping table (`u_ila_0/probeN <- <net> (width=<bits>)`).
