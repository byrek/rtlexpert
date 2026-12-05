## MCP Tool Reference (`RTL Expert`)

The **RTL Expert** MCP server exposes a single unified verification tool to the Goose agent (`rtl-expert__run_vivado_simulation`), combining fast static synthesis linting (**Verilator**) with full HDL compilation, elaboration, and behavioral simulation (**Vivado XSIM** / **Cocotb**).

---

### `run_vivado_simulation`

Verifies Verilog (`.v`) and SystemVerilog (`.sv`) RTL modules in an isolated working directory with automatic process-group (PGID) timeout protection and VCD waveform diagnostics.

#### Parameters

| Parameter | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `rtl_filename` | `string` | **Yes** | — | Path or filename of the target RTL source file (`.v` or `.sv`) to verify. |
| `tb_filename` | `string` | No | `""` | Path or filename of the testbench (`.v`, `.sv`, or Cocotb `.py`). If omitted or empty, the tool runs static lint plus RTL compilation & elaboration only. |
| `module_mask` | `string` | No | `""` | Optional top-level module identifier used for snapshot naming. Defaults to the stem of `rtl_filename`. |
| `toolkit` | `string` | No | `"both"` | Verification backend selector (`"both"`, `"verilator"`, or `"vivado"`). |

#### Toolkit Modes (`toolkit`)

* **`"both"` (Default / Recommended):** Two-stage verification gate. Runs fast static synthesis lint first; if lint passes, proceeds to full compilation, elaboration, and testbench simulation.
* **`"verilator"`:** Fast (~50 ms) static syntax and synthesis lint check only. Enforces strict FPGA synthesis rules (`LATCH`, `WIDTHTRUNC`, `BLKSEQ`, `MULTIDRIVEN`, `COMBDLY`). Automatically bypassed if vendor-specific hardware primitives (e.g., `BUFG`, `MMCME2`, `DSP48E2`, `RAMB36E1`) are detected.
* **`"vivado"`:** Runs vendor HDL compilation (`xvlog`), elaboration (`xelab`), and simulation (`xsim`) directly without the static lint gate.

#### Execution Modes

1. **Full Testbench Simulation (`tb_filename` provided):**
   * **Verilog / SystemVerilog Testbench (`.v` / `.sv`):** Compiles all `.v`/`.sv` sources in the working directory, elaborates the testbench top module, and executes a bounded simulation (up to `MAX_SIM_RUN_TIME = 5ms` and `MCP_SIM_TIMEOUT = 120s`).
   * **Cocotb / Pytest Suite (`.py`):** Parses local `.env` mappings if present and runs `pytest` inside an isolated `cocotb_rundir`.
   * **Failure Diagnostics:** On assertion failure or timeout (`FAIL` / `ERROR` or missing `PASS` marker), parses the latest `.vcd` dump and appends a cycle-by-cycle ASCII waveform table (first 35 rising clock edges) to help the agent debug handshake or state-machine stalls.
2. **Compile & Lint Check Only (`tb_filename` omitted):**
   * Runs static synthesis lint followed by `xvlog` compilation and `xelab` elaboration against the RTL top module without running a simulation.

#### Return Status Format

The tool returns a structured diagnostic string starting with one of the following status prefixes:

* **`TESTBENCH_STATUS: PASS`** — All testbench assertions passed (signals the agent to stop iterating and output the final RTL code).
* **`TESTBENCH_STATUS: FAIL`** — Simulation failed, timed out, or stalled without printing `PASS`; includes compiler traces or a sampled VCD waveform table.
* **`STATUS: PASS`** — Static lint and/or RTL compilation & elaboration succeeded with 0 errors (when no testbench is provided or `toolkit="verilator"`).
* **`STATUS: FAIL`** — Static synthesis lint errors or HDL compilation/elaboration failures occurred.
* **`STATUS: ERROR`** — Invalid file path or unexpected wrapper exception.
