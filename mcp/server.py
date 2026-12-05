import logging
import sys
from pathlib import Path

from mcp.server.mcpserver import MCPServer

# =====================================================================
# SYSTEMATIZATION & ROBUST PATH DISCOVERY (SINGLE SOURCE OF TRUTH)
# =====================================================================
CURRENT_DIR = Path(__file__).resolve().parent
if "config" in sys.modules:
    del sys.modules["config"]

sys.path.insert(0, str(CURRENT_DIR))
import config

sys.path.insert(0, str(CURRENT_DIR / "modules"))
from rtl_tools import run_vivado_simulation
from xilinx import (
    xilinx_get_hw_ilas,
    xilinx_get_hw_targets,
    xilinx_implement_design,
    xilinx_inspect_project,
    xilinx_program_hw_devices,
    xilinx_reset_run,
    xilinx_run_hw_ila,
    xilinx_setup_debug,
    xilinx_synth_design,
    xilinx_write_bitstream,
    xilinx_get_debug_cores,

)

mcp_app = MCPServer(
    "rtl-expert-verification-server",
    title="RTL Expert Verification Server",
    description="Hardware verification and FPGA implementation engine aligned with Vivado TCL commands.",
)


@mcp_app.tool(name="xilinx_synth_design")
def xilinx_synth_design_tool(
    top_module: str,
    part: str,
    work_dir: str = ".",
    clock_port: str = "",
    clock_period_ns: float = 10.0,
    xdc_filename: str = "",
) -> str:
    """
    Step 1 (Vivado `synth_design`): Synthesizes all non-testbench .v/.sv RTL files in `work_dir` into `build/post_synth.dcp`.
    Never guess `top_module` or `part`—inspect the RTL/XDC files first (`xilinx_inspect_project`) or ask the user.

    Args:
        top_module: Exact name of the top-level RTL module to synthesize (required; verify via `xilinx_inspect_project`).
        part: Exact target AMD/Xilinx FPGA/SoC part number including package and speed grade, e.g. "xc7z020clg484-1" (required; never guess—if unknown, ask the user).
        work_dir: Relative path to the project directory (always pass "." for current directory).
        clock_port: Optional top-level clock port name (e.g., "clk_50") for virtual `create_clock` if no XDC exists.
        clock_period_ns: Virtual clock period in nanoseconds (default: 10.0 = 100 MHz).
        xdc_filename: Relative `.xdc` constraints filename (e.g., "board.xdc"). Required if more than one `.xdc` file exists in `work_dir`.
    """
    try:
        return xilinx_synth_design(
            work_dir=work_dir,
            top_module=top_module,
            part=part,
            clock_port=clock_port,
            clock_period_ns=clock_period_ns,
            xdc_filename=xdc_filename,
        )
    except Exception as e:
        return f"STATUS: ERROR - Unexpected failure during `xilinx_synth_design`: {str(e)}"


@mcp_app.tool(name="xilinx_setup_debug")
def xilinx_setup_debug_tool(
    clk_net: str,
    work_dir: str = ".",
    debug_nets: str = "",
    sample_depth: int = 1024,
    input_pipe_stages: int = 1,
    clk_freq_hz: int = 0,
    user_scan_chain: int = 1,
    dcp_filename: str = "build/post_synth.dcp",
) -> str:
    """
    Step 2 (Vivado `create_debug_core` / `implement_debug_core`): Opens `build/post_synth.dcp`,
    inserts an ILA debug core (`u_ila_0`), connects `u_ila_0/clk` and `dbg_hub/clk`, and saves `build/post_ila.dcp`.
    Strict mode: fails immediately if `clk_net` or any net in `debug_nets` does not exist in `SYNTH_CLOCK_NETS` / `SYNTH_PROBEABLE_NETS`.

    Args:
        clk_net: Exact sampling clock net name from `SYNTH_CLOCK_NETS` returned by `xilinx_synth_design`, e.g. "clk_50_IBUF_BUFG" (required; never guess).
        work_dir: Relative path to the project directory (always pass ".").
        debug_nets: Comma-separated exact net names to probe from `SYNTH_PROBEABLE_NETS` (e.g., "tick_1hz, LED1, LED2, KEY1"). If empty, uses nets already marked `MARK_DEBUG` in RTL.
        sample_depth: ILA capture buffer depth, power of 2 from 1024 to 131072 (default: 1024).
        input_pipe_stages: Pipeline register stages on ILA probes for timing closure (default: 1).
        clk_freq_hz: Optional explicit `dbg_hub` input clock frequency in Hz (e.g., 50000000). Leave 0 to let Vivado derive it automatically from XDC `create_clock`.
        user_scan_chain: BSCAN user scan chain index 1..4 for `dbg_hub` (default: 1).
        dcp_filename: Relative input synthesis checkpoint path (default: "build/post_synth.dcp").
    """
    try:
        return xilinx_setup_debug(
            work_dir=work_dir,
            clk_net=clk_net,
            debug_nets=debug_nets,
            sample_depth=sample_depth,
            input_pipe_stages=input_pipe_stages,
            clk_freq_hz=clk_freq_hz,
            user_scan_chain=user_scan_chain,
            dcp_filename=dcp_filename,
        )
    except Exception as e:
        return f"STATUS: ERROR - Unexpected failure during `xilinx_setup_debug`: {str(e)}"


@mcp_app.tool(name="xilinx_get_debug_cores")
def xilinx_get_debug_cores_tool(
    work_dir: str = ".",
    dcp_filename: str = "build/post_route.dcp",
) -> str:
    """
    (Vivado `get_debug_cores` / `get_debug_ports`): Inspects a synthesized or routed `.dcp` checkpoint
    to verify `dbg_hub` and `u_ila_*` instances, their connected clock nets, and `C_USER_SCAN_CHAIN`.

    Args:
        work_dir: Relative path to the project directory (always pass ".").
        dcp_filename: Relative path to the `.dcp` checkpoint file to inspect (default: "build/post_route.dcp").
    """
    try:
        return xilinx_get_debug_cores(work_dir=work_dir, dcp_filename=dcp_filename)
    except Exception as e:
        return f"STATUS: ERROR - Unexpected failure during `xilinx_get_debug_cores`: {str(e)}"


@mcp_app.tool(name="xilinx_implement_design")
def xilinx_implement_design_tool(
    work_dir: str = ".",
    dcp_filename: str = "",
    xdc_filename: str = "",
    allow_unconstrained_pins: bool = False,
) -> str:
    """
    Step 3 (Vivado `opt_design` -> `place_design` -> `route_design`): Implements `build/post_ila.dcp`
    (if present) or `build/post_synth.dcp` and saves `build/post_route.dcp`.

    Args:
        work_dir: Relative path to the project directory (always pass ".").
        dcp_filename: Optional relative input checkpoint path (defaults to `build/post_ila.dcp` if present, else `build/post_synth.dcp`).
        xdc_filename: Relative `.xdc` constraints filename (e.g., "board.xdc"). Required if more than one `.xdc` file exists in `work_dir`.
        allow_unconstrained_pins: User-only override to downgrade `NSTD-1` / `UCIO-1` DRC checks to warnings (never set True unless explicitly instructed by the user).
    """
    try:
        return xilinx_implement_design(
            work_dir=work_dir,
            dcp_filename=dcp_filename,
            xdc_filename=xdc_filename,
            allow_unconstrained_pins=allow_unconstrained_pins,
        )
    except Exception as e:
        return f"STATUS: ERROR - Unexpected failure during `xilinx_implement_design`: {str(e)}"

@mcp_app.tool(name="xilinx_write_bitstream")
def xilinx_write_bitstream_tool(
    bit_name: str,
    work_dir: str = ".",
    dcp_filename: str = "build/post_route.dcp",
    generate_bit: bool = True,
    generate_bin: bool = True,
    generate_ltx: bool = True,
    export_xsa: bool = False,
    allow_unconstrained_pins: bool = False,
) -> str:
    """
    Step 4 (Vivado `write_bitstream` / `write_debug_probes` / `write_hw_platform`): Opens `build/post_route.dcp`
    and generates `.bit`, `.bin`, `.ltx` (and optional `.xsa` for Zynq/MicroBlaze designs) in `build/`.
    Aligned 1:1 with Vivado `write_bitstream <file>`: `bit_name` is required and never guessed.

    Args:
        bit_name: Base filename without extension for generated artifacts, matching `top_module` (e.g., "led_blinker_top") (required).
        work_dir: Relative path to the project directory (always pass ".").
        dcp_filename: Relative routed checkpoint path (default: "build/post_route.dcp").
        generate_bit: Generate JTAG `.bit` bitstream (default: True).
        generate_bin: Generate raw `.bin` bitstream via `-bin_file` (default: True).
        generate_ltx: Generate `.ltx` debug probes file when debug cores exist (default: True).
        export_xsa: Export fixed `.xsa` hardware platform archive (default: False; set True only for designs containing a Zynq PS7 or MicroBlaze processor).
        allow_unconstrained_pins: User-only override to downgrade `NSTD-1` / `UCIO-1` DRC checks to warnings (never set True automatically).
    """

    try:
        return xilinx_write_bitstream(
            work_dir=work_dir,
            bit_name=bit_name,
            dcp_filename=dcp_filename,
            generate_bit=generate_bit,
            generate_bin=generate_bin,
            generate_ltx=generate_ltx,
            export_xsa=export_xsa,
            allow_unconstrained_pins=allow_unconstrained_pins,
        )
    except Exception as e:
        return f"STATUS: ERROR - Unexpected failure during `xilinx_write_bitstream`: {str(e)}"


# =====================================================================
# RTL SIMULATION & LINT LAYER (Vivado `launch_simulation` + Verilator)
# =====================================================================
@mcp_app.tool(name="xilinx_launch_simulation")
def xilinx_launch_simulation_tool(
    rtl_filename: str,
    tb_filename: str = "",
    module_mask: str = "",
    toolkit: str = "both",
) -> str:
    """
    (Vivado `launch_simulation` + Verilator lint): Verifies SystemVerilog/Verilog RTL code.
    - When `tb_filename` is provided: runs Verilator lint + full Vivado XSIM (or Cocotb) testbench simulation (`TESTBENCH_STATUS`).
    - When `tb_filename` is omitted/empty: runs Verilator lint + Vivado `xvlog` compilation & `xelab` elaboration check on the RTL module alone (`STATUS`).

    Args:
        rtl_filename: Relative filename of the implemented RTL module (.v or .sv) to verify (e.g., "binary_counter.sv").
        tb_filename: Optional relative testbench filename (.v, .sv, or .py) in the working directory. Leave empty for RTL check only.
        module_mask: Optional top module identifier (defaults to RTL filename stem).
        toolkit: Verification backend selector ("both", "verilator", or "vivado").
    """
    try:
        return run_vivado_simulation(
            tb_filename=tb_filename,
            rtl_filename=rtl_filename,
            module_mask=module_mask,
            toolkit=toolkit,
        )
    except TypeError:
        return run_vivado_simulation(
            tb_filename=tb_filename,
            rtl_filename=rtl_filename,
            module_mask=module_mask,
        )
    except Exception as e:
        return f"STATUS: ERROR - Unexpected wrapper failure in `xilinx_launch_simulation`: {str(e)}"


# =====================================================================
# XILINX VIVADO NON-PROJECT PIPELINE (TCL-ALIGNED ATOMIC TOOLS)
# =====================================================================
@mcp_app.tool(name="xilinx_inspect_project")
def xilinx_inspect_project_tool(work_dir: str = ".") -> str:
    """
    Step 0 (Call FIRST): Inspects `work_dir` to discover RTL modules, ports, testbenches, XDC files,
    and the exact completion state ([DONE] / [STALE] / [PENDING]) of all build artifacts in `build/`.
    Always pass relative paths (e.g., "."). Use this instead of `tree`, `cat`, or `read_image`.

    Args:
        work_dir: Relative path to the RTL project directory (always pass "." for current directory).
    """
    try:
        return xilinx_inspect_project(work_dir=work_dir)
    except Exception as e:
        return f"STATUS: ERROR - Unexpected failure during `xilinx_inspect_project`: {str(e)}"




@mcp_app.tool(name="xilinx_get_hw_targets")
def xilinx_get_hw_targets_tool(hw_server_url: str = "127.0.0.1:3121") -> str:
    """
    (Vivado `get_hw_targets` / `get_hw_devices`): Scans connected JTAG programmers and AMD/Xilinx FPGA/SoC devices.

    Args:
        hw_server_url: Hardware server host and port (default: "127.0.0.1:3121").
    """
    try:
        return xilinx_get_hw_targets(hw_server_url=hw_server_url)
    except Exception as e:
        return f"STATUS: ERROR - Unexpected failure during `xilinx_get_hw_targets`: {str(e)}"

@mcp_app.tool(name="xilinx_get_hw_ilas")
def xilinx_get_hw_ilas_tool(
    target_mask: str = "",
    device_mask: str = "",
    ltx_path: str = "",
    hw_server_url: str = "127.0.0.1:3121",
) -> str:
    """
    (Vivado `get_hw_ilas`): Scans connected JTAG hardware for active ILA cores, buffer depths,
    trigger capabilities (`TRIGGER_MODE`, `TRIGGER_CONDITION`, `CAPTURE_MODE`), and exact probe names/widths.
    Call this before `xilinx_run_hw_ila` to discover exact `ila_name` and probe names.

    Args:
        target_mask: JTAG target substring/serial filter. Required if more than one JTAG programmer is connected (discover via `xilinx_get_hw_targets`).
        device_mask: FPGA device substring filter (e.g., "xc7z020"). Required if more than one programmable FPGA is on the chain.
        ltx_path: Relative path to the `.ltx` debug probes file (e.g., "build/led_blinker_top.ltx") to resolve signal names.
        hw_server_url: Hardware server host and port (default: "127.0.0.1:3121").
    """
    try:
        return xilinx_get_hw_ilas(
            target_mask=target_mask,
            device_mask=device_mask,
            ltx_path=ltx_path,
            hw_server_url=hw_server_url,
        )
    except Exception as e:
        return f"STATUS: ERROR - Unexpected failure during `xilinx_get_hw_ilas`: {str(e)}"


@mcp_app.tool(name="xilinx_program_hw_devices")
def xilinx_program_hw_devices_tool(
    bit_path: str,
    ltx_path: str = "",
    target_mask: str = "",
    device_mask: str = "",
    hw_server_url: str = "127.0.0.1:3121",
) -> str:
    """
    Step 5 (Vivado `program_hw_devices`): Programs the target AMD/Xilinx FPGA over JTAG with `.bit`
    and attaches `.ltx` debug probes if `ltx_path` is provided.
    Strict mode: fails if `ltx_path` does not exist or if multiple JTAG targets/devices are present without explicit masks.

    Args:
        bit_path: Relative path to the `.bit` bitstream file, e.g. "build/led_blinker_top.bit" (required).
        ltx_path: Relative path to the `.ltx` debug probes file, e.g. "build/led_blinker_top.ltx" (pass whenever design contains ILA cores).
        target_mask: JTAG target substring/serial filter. Required if > 1 JTAG target is connected (discover via `xilinx_get_hw_targets`).
        device_mask: FPGA device substring filter (e.g., "xc7z020"). Required if > 1 FPGA is on the JTAG chain.
        hw_server_url: Hardware server host and port (default: "127.0.0.1:3121").
    """
    try:
        return xilinx_program_hw_devices(
            bit_path=bit_path,
            ltx_path=ltx_path,
            target_mask=target_mask,
            device_mask=device_mask,
            hw_server_url=hw_server_url,
        )
    except Exception as e:
        return f"STATUS: ERROR - Unexpected failure during `xilinx_program_hw_devices`: {str(e)}"


@mcp_app.tool(name="xilinx_run_hw_ila")
def xilinx_run_hw_ila_tool(
    ila_name: str,
    ltx_path: str = "",
    trigger_conditions: str = "",
    trigger_immediate: bool = False,
    trigger_position: int = 16,
    target_mask: str = "",
    device_mask: str = "",
    hw_server_url: str = "127.0.0.1:3121",
    wait_timeout_sec: int = 10,
) -> str:
    """
    Step 6 (Vivado `run_hw_ila` / `wait_on_hw_ila` / `upload_hw_ila_data`): Arms an exact ILA core
    on physical hardware, waits for explicit trigger conditions (or `-trigger_now` when `trigger_immediate=True`),
    uploads the sample buffer, and renders an ASCII digital waveform diagram and Markdown table.
    Strict mode: `ila_name` is required (discover via `xilinx_get_hw_ilas`); you must explicitly set either
    `trigger_immediate=True` or non-empty `trigger_conditions` (never both, never neither).

    Args:
        ila_name: Exact ILA core name from `xilinx_get_hw_ilas` / `xilinx_program_hw_devices`, e.g. "hw_ila_1" (required; never guess).
        ltx_path: Relative path to the `.ltx` debug probes file, e.g. "build/led_blinker_top.ltx" (required to resolve probe names).
        trigger_conditions: Comma-separated AND-combined trigger expressions using exact probe names from `xilinx_get_hw_ilas` (e.g., "KEY1_IBUF == 1'b1, tick_1hz == 1'b1"). Supported operators: ==, !=, <, >, <=, >=. Leave empty when `trigger_immediate=True`.
        trigger_immediate: If True, triggers immediately (`run_hw_ila -trigger_now`) without waiting for conditions (default: False).
        trigger_position: Sample index of the trigger inside the capture window, 0 to DATA_DEPTH-1 (default: 16).
        target_mask: JTAG target substring/serial filter. Required if > 1 JTAG target is connected.
        device_mask: FPGA device substring filter (e.g., "xc7z020"). Required if > 1 FPGA is on the JTAG chain.
        hw_server_url: Hardware server host and port (default: "127.0.0.1:3121").
        wait_timeout_sec: Max seconds to wait for hardware trigger event (default: 10).
    """
    try:
        return xilinx_run_hw_ila(
            ila_name=ila_name,
            ltx_path=ltx_path,
            trigger_conditions=trigger_conditions,
            trigger_immediate=trigger_immediate,
            trigger_position=trigger_position,
            target_mask=target_mask,
            device_mask=device_mask,
            hw_server_url=hw_server_url,
            wait_timeout_sec=wait_timeout_sec,
        )
    except Exception as e:
        return f"STATUS: ERROR - Unexpected failure during `xilinx_run_hw_ila`: {str(e)}"

@mcp_app.tool(name="xilinx_reset_run")
def xilinx_reset_run_tool(work_dir: str = ".") -> str:
    """
    (Vivado `reset_run`): Cleans all generated build artifacts in `<work_dir>/build/`
    (`.dcp`, `.bit`, `.bin`, `.ltx`, `.xsa`, `.rpt`, `.log`) without touching RTL/XDC source files.
    Use this when you want to force a clean rebuild from scratch.

    Args:
        work_dir: Relative path to the RTL project directory (always pass "." for current directory).
    """
    try:
        return xilinx_reset_run(work_dir=work_dir)
    except Exception as e:
        return f"STATUS: ERROR - Unexpected failure during `xilinx_reset_run`: {str(e)}"


# =====================================================================
# SERVER RUNTIME APPLICATION LAUNCH CONTEXT
# =====================================================================
if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    print("\n[SERVER RUN] RTL Expert MCPServer v2 engine initializing...", file=sys.stderr)
    print(
        f"[SERVER RUN] Master configuration file locked onto: {config.PROJECT_ROOT / 'config.py'}\n",
        file=sys.stderr,
        flush=True,
    )

    mcp_app.run()
