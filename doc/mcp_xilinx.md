## Xilinx Hardware & Implementation MCP Tools (`modules/xilinx.py`)

The `xilinx` module provides atomic, checkpoint-driven MCP tools for JTAG hardware discovery, non-project RTL synthesis, post-synthesis ILA insertion, and physical implementation (Place & Route). All build stages exchange Vivado Design Checkpoints (`.dcp`) inside `<work_dir>/build/`.

---

### 1. `xilinx_scan_hardware`

Scans connected JTAG programmers and detects FPGA/SoC devices on the JTAG chain via Vivado Hardware Manager.

#### Parameters

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `hw_server_url` | `string` | No | `"localhost:3121"` | Host and port of the running `hw_server` instance. |

#### Return Value
Returns a structured status block listing detected targets and devices:
* **`STATUS: PASS`** — Lists each JTAG target (`HW_TARGET: <url>`) and every chain device (`HW_DEVICE: <name> (PART=<part>)`, e.g., `arm_dap_0`, `xc7z020_1`), or `HW_SCAN_EMPTY` if no cable is connected.
* **`STATUS: FAIL` / `ERROR`** — Missing `vivado`/`vivado_lab` binary, connection error, or scan timeout.

---

### 2. `xilinx_scan_ilas`

Connects to a selected JTAG target/device and queries active Integrated Logic Analyzer (ILA) debug cores and their probes.

#### Parameters

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `target_mask` | `string` | No | `""` | Substring/serial filter for the JTAG target (e.g., `"210357A7D00EA"`). Defaults to the first available target. |
| `device_mask` | `string` | No | `""` | Substring filter for the FPGA device (e.g., `"xc7z020"`). Automatically skips `arm_dap` nodes. |
| `ltx_path` | `string` | No | `""` | Optional path to a Vivado `.ltx` probes file to resolve hierarchical signal names. |
| `hw_server_url` | `string` | No | `"localhost:3121"` | Host and port of `hw_server`. |

#### Return Value
* **`STATUS: PASS`** — Lists detected ILA cores (`HW_ILA: <name> (STATUS=<capture_status>, DEPTH=<samples>, PROBES=<count>)`) along with each probe (`ILA_PROBE: <name> (WIDTH=<bits>)`), or `ILA_NONE` if no cores are present.
* **`STATUS: FAIL` / `ERROR`** — Invalid `.ltx` path, target open failure, or timeout.

---

### 3. `xilinx_synth` *(Pipeline Step 1)*

Synthesizes all non-testbench `.v` and `.sv` RTL files in `work_dir` in non-project mode (`synth_design`) without requiring an XDC constraints file.

#### Parameters

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `work_dir` | `string` | **Yes** | — | Directory containing the `.v`/`.sv` source files (automatically excludes `tb_*` files). |
| `top_module` | `string` | **Yes** | — | Name of the top-level RTL module to synthesize. |
| `part` | `string` | No | `"xc7z020clg400-1"` | Target AMD/Xilinx FPGA part identifier. |
| `clock_port` | `string` | No | `""` | Optional top-level clock port name (e.g., `"clk"`) to inject a virtual `create_clock` constraint. |
| `clock_period_ns` | `float` | No | `10.0` | Virtual clock period in nanoseconds (used when `clock_port` is specified). |
| `xdc_filename` | `string` | No | `""` | Optional path to an `.xdc` constraints file. |

#### Return Value
* **`STATUS: PASS`** — Generates `<work_dir>/build/post_synth.dcp` and returns:
  * **Checkpoint path** (`post_synth.dcp`)
  * **Timing Estimate** (`WNS` and `TNS` in ns)
  * **Resource Utilization** (`Slice LUTs`, `Slice Registers`, `Block RAM Tile`, `DSPs` with counts and percentages)
  * **Synthesized Nets** (`SYNTH_CLOCK_NETS` and `SYNTH_PROBEABLE_NETS` ready to pass directly into `xilinx_insert_ila`)
* **`STATUS: FAIL` / `ERROR`** — Filtered `ERROR:` and `CRITICAL WARNING:` lines from `synth_design`.

---

### 4. `xilinx_insert_ila` *(Pipeline Step 2)*

Opens `build/post_synth.dcp`, instantiates and connects an ILA debug core (`u_ila_0`) directly in the post-synthesis netlist, and saves `build/post_ila.dcp`. Automatically resolves top-level port names (e.g., `clk`, `count`, `enable`) to internal fabric buffer nets (`clk_IBUF_BUFG`, `count_OBUF[*]`, `enable_IBUF`) and groups bit vectors into multi-bit probes.

#### Parameters

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `work_dir` | `string` | **Yes** | — | Project working directory containing `build/post_synth.dcp`. |
| `clk_net` | `string` | **Yes** | — | Sampling clock net name (e.g., `"clk_IBUF_BUFG"` or `"clk"`). |
| `debug_nets` | `string` | No | `""` | Comma-separated net/signal names to probe (e.g., `"count, enable, rst_n"`). If omitted, uses existing `MARK_DEBUG` nets. |
| `sample_depth` | `integer` | No | `1024` | Capture buffer depth (must be a power of 2: `1024` to `131072`). |
| `input_pipe_stages` | `integer` | No | `1` | Number of pipeline register stages inserted on ILA inputs for timing closure. |
| `dcp_filename` | `string` | No | `"build/post_synth.dcp"` | Input checkpoint path relative to `work_dir`. |

#### Return Value
* **`STATUS: PASS`** — Generates `<work_dir>/build/post_ila.dcp` and returns:
  * **Checkpoint path** (`post_ila.dcp`)
  * **Resolved Sampling Clock** (`ILA_RESOLVED_CLK`)
  * **Probes Summary** (`ILA_TOTAL_PROBES` and per-port mappings `ILA_CONNECTED: u_ila_0/probeN <- <net> (width=<bits>)`)
* **`STATUS: FAIL` / `ERROR`** — Unmatched clock/debug nets or `implement_debug_core` errors.

---

### 5. `xilinx_implement` *(Pipeline Step 3)*

Executes physical implementation (`opt_design` → `place_design` → `route_design`) starting from `build/post_ila.dcp` (if present) or `build/post_synth.dcp`.

#### Parameters

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `work_dir` | `string` | **Yes** | — | Project working directory containing the post-synth or post-ILA checkpoint. |
| `dcp_filename` | `string` | No | `""` | Explicit input checkpoint path. Auto-selects `build/post_ila.dcp` if present, otherwise `build/post_synth.dcp`. |
| `xdc_filename` | `string` | No | `""` | Optional `.xdc` constraints file applied prior to `opt_design`. |
| `allow_unconstrained_pins` | `boolean` | No | `true` | Downgrades `NSTD-1` and `UCIO-1` DRC checks from errors to warnings so unconstrained designs can complete routing. |

#### Return Value
* **`STATUS: PASS`** — Generates `<work_dir>/build/post_route.dcp` and returns:
  * **Checkpoint path** (`post_route.dcp`)
  * **Timing Closure** (`MET` or `VIOLATED` with post-route `WNS` and `TNS` in ns)
  * **Post-Route Resource Utilization** (`Slice LUTs`, `Slice Registers`, `Block RAM Tile`, `DSPs`)
* **`STATUS: FAIL` / `ERROR`** — Placement/routing errors or timeout.
