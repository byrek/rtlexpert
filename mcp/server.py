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
    Persists virtual clock constraints in `build/virtual_clock.xdc` if `clock_port` is given and no XDC is provided.

    Args:
        top_module: Name of the top-level RTL module to synthesize (required).
        part: Exact target Xilinx FPGA part number including package and speed grade, e.g. "xc7z020clg484-1" (required; never guess).
        work_dir: Relative path to the project directory (always pass "." for current directory).
        clock_port: Optional top-level clock port name (e.g., "clk") for virtual `create_clock`.
        clock_period_ns: Virtual clock period in nanoseconds (default: 10.0 = 100 MHz).
        xdc_filename: Optional relative XDC constraints filename (e.g., "board.xdc").
    """
    if not part or not part.strip():
        return "STATUS: ERROR - `part` is required (e.g., 'xc7z020clg484-1'). Ask the user for the exact FPGA part and package."

    try:
        return xilinx_synth_design(
            work_dir=work_dir,
            top_module=top_module,
            part=part.strip(),
            clock_port=clock_port,
            clock_period_ns=clock_period_ns,
            xdc_filename=xdc_filename,
        )
    except Exception as e:
        return f"STATUS: ERROR - Unexpected failure during `xilinx_synth_design`: {str(e)}"


@mcp_app.tool(name="xilinx_setup_debug")
def xilinx_setup_debug_tool(
    work_dir: str = ".",
    clk_net: str = "",
    debug_nets: str = "",
    sample_depth: int = 1024,
    input_pipe_stages: int = 1,
    dcp_filename: str = "build/post_synth.dcp",
) -> str:
    """
    Step 2 (Vivado `create_debug_core` / `implement_debug_core`): Inserts an ILA core (`u_ila_0`) into `build/post_synth.dcp`,
    connects `u_ila_0/clk` and `dbg_hub/clk`, and saves `build/post_ila.dcp`.
    DO NOT edit .sv/.v files to add `mark_debug` attributes; pass signal names in `debug_nets`.

    Args:
        work_dir: Relative path to the project directory (always pass "." for current directory).
        clk_net: Sampling clock net name (e.g., "clk_IBUF_BUFG" or "clk" - auto-resolved to global clock buffer).
        debug_nets: Comma-separated signal/net names to probe (e.g., "count, enable, rst_n").
        sample_depth: ILA capture buffer depth (power of 2: 1024, 2048, 4096, etc.; default: 1024).
        input_pipe_stages: Pipeline register stages on ILA probes for timing closure (default: 1).
        dcp_filename: Relative input checkpoint path (default: "build/post_synth.dcp").
    """
    try:
        return xilinx_setup_debug(
            work_dir=work_dir,
            clk_net=clk_net,
            debug_nets=debug_nets,
            sample_depth=sample_depth,
            input_pipe_stages=input_pipe_stages,
            dcp_filename=dcp_filename,
        )
    except Exception as e:
        return f"STATUS: ERROR - Unexpected failure during `xilinx_setup_debug`: {str(e)}"
@mcp_app.tool(name="xilinx_implement_design")
def xilinx_implement_design_tool(
    work_dir: str = ".",
    dcp_filename: str = "",
    xdc_filename: str = "",
    allow_unconstrained_pins: bool = False,
) -> str:
    """
    Step 3 (Vivado `opt_design` -> `place_design` -> `route_design`): Runs physical implementation on
    `build/post_ila.dcp` (if present) or `build/post_synth.dcp`, saving `build/post_route.dcp` and reporting
    post-route timing closure (WNS/TNS) and utilization.
    POLICY: Never set `allow_unconstrained_pins=True` unless the user explicitly instructs you to bypass DRC.
    If DRC UCIO-1 or NSTD-1 fails, STOP and ask the user for the board `.xdc` file.

    Args:
        work_dir: Relative path to the project directory (always pass "." for current directory).
        dcp_filename: Optional relative input checkpoint path. Defaults to `build/post_ila.dcp` if present, else `build/post_synth.dcp`.
        xdc_filename: Optional relative XDC constraints filename (auto-loads `*.xdc` in `work_dir` if omitted).
        allow_unconstrained_pins: User-only override to bypass NSTD-1 / UCIO-1 DRC checks (default: False; NEVER enable automatically).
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
    work_dir: str = ".",
    bit_name: str = "",
    dcp_filename: str = "build/post_route.dcp",
    generate_bit: bool = True,
    generate_bin: bool = True,
    generate_ltx: bool = True,
    export_xsa: bool = False,
    allow_unconstrained_pins: bool = False,
) -> str:
    """
    Step 4 (Vivado `write_bitstream` / `write_debug_probes` / `write_hw_platform`): Generates `.bit`, `.bin`,
    `.ltx` (ILA probes), and optional `.xsa` (PetaLinux/Vitis) from `build/post_route.dcp`.
    POLICY: Never set `allow_unconstrained_pins=True` on your own. If DRC UCIO-1 or NSTD-1 occurs,
    STOP immediately and ask the user for the board `.xdc` file or pin assignments.

    Args:
        work_dir: Relative path to the project directory (always pass "." for current directory).
        bit_name: Base filename for output artifacts (defaults to "design_top").
        dcp_filename: Relative input routed checkpoint path (default: "build/post_route.dcp").
        generate_bit: Write standard JTAG `.bit` bitstream (default: True).
        generate_bin: Write raw `.bin` bitstream via `-bin_file` for Linux FPGA Manager (default: True).
        generate_ltx: Write `.ltx` debug probes file if ILA/VIO cores are present (default: True).
        export_xsa: Export `.xsa` hardware platform archive (default: False; enable only for Zynq/MicroBlaze designs).
        allow_unconstrained_pins: User-only override to bypass NSTD-1 / UCIO-1 DRC checks (default: False; NEVER enable automatically).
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
    (Vivado `get_hw_ilas`): Scans a selected Xilinx JTAG target/device for active ILA debug cores and probes.

    Args:
        target_mask: Substring or ID of the JTAG target (e.g., "210357A7D00EA"). Leave empty for first target.
        device_mask: Substring or name of the FPGA device (e.g., "xc7z020"). Leave empty to scan all FPGA devices.
        ltx_path: Optional relative path to the Vivado debug probes file (e.g., "build/design_top.ltx").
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
    Step 5 (Vivado `program_hw_devices`): Programs the connected AMD/Xilinx FPGA with a `.bit` bitstream
    and attaches `.ltx` debug probes (auto-detected next to `.bit` if `ltx_path` is omitted).

    Args:
        bit_path: Relative path to the `.bit` bitstream file (e.g., "build/design_top.bit").
        ltx_path: Optional relative path to the `.ltx` debug probes file (e.g., "build/design_top.ltx").
        target_mask: Optional substring/serial of the JTAG target.
        device_mask: Optional substring of the FPGA device (e.g., "xc7z020"). Skips `arm_dap` automatically.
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
    ltx_path: str = "",
    trigger_conditions: str = "",
    trigger_immediate: bool = False,
    trigger_position: int = 16,
    ila_name: str = "hw_ila_1",
    target_mask: str = "",
    device_mask: str = "",
    hw_server_url: str = "127.0.0.1:3121",
    wait_timeout_sec: int = 10,
) -> str:
    """
    Step 6 (Vivado `run_hw_ila` / `upload_hw_ila_data`): Arms an ILA core on physical hardware,
    waits for the trigger (or captures immediately if `trigger_immediate=True`), and returns an ASCII
    waveform diagram and Markdown table of captured signal transitions.
    Tip: Call `xilinx_get_hw_ilas` first if you do not know the exact probe names or supported trigger capabilities.

    Args:
        ltx_path: Relative path to the `.ltx` probes file (e.g., "build/design_top.ltx") to resolve signal names.
        trigger_conditions: Comma-separated AND-combined hardware trigger expressions using exact probe names from `xilinx_get_hw_ilas` (e.g., "enable_IBUF == 1'b1, count_reg == 4'h5"). Supported operators: ==, !=, <, >, <=, >=. Supported value formats: Verilog literals (1'b1, 4'hA, 8'd10) or plain binary/hex/int. Leave empty when `trigger_immediate=True`.
        trigger_immediate: If True, triggers immediately (`run_hw_ila -trigger_now`) without waiting for conditions (default: False).
        trigger_position: Sample index of the trigger inside the capture window, 0 to DATA_DEPTH-1 (default: 16).
        ila_name: Exact ILA core name (default: "hw_ila_1").
        target_mask: Optional JTAG target substring.
        device_mask: Optional FPGA device substring (e.g., "xc7z020").
        hw_server_url: Hardware server host and port (default: "127.0.0.1:3121").
        wait_timeout_sec: Max seconds to wait for hardware trigger event (default: 10).
    """
    try:
        return xilinx_run_hw_ila(
            ltx_path=ltx_path,
            trigger_conditions=trigger_conditions,
            trigger_immediate=trigger_immediate,
            trigger_position=trigger_position,
            ila_name=ila_name,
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

@mcp_app.tool(name="xilinx_get_debug_cores")
def xilinx_get_debug_cores_tool(
    work_dir: str = ".",
    dcp_filename: str = "build/post_route.dcp",
) -> str:
    """
    (Vivado `get_debug_cores` / `get_debug_ports`): Inspects a synthesized or routed `.dcp` checkpoint
    to verify `dbg_hub` and `u_ila_*` instances, their connected clock nets, and `C_USER_SCAN_CHAIN`.
    Always pass relative paths (e.g., `work_dir="."`, `dcp_filename="build/post_route.dcp"`).

    Args:
        work_dir: Relative path to the project directory (default: ".").
        dcp_filename: Relative path to the `.dcp` checkpoint file (default: "build/post_route.dcp").
    """
    try:
        return xilinx_get_debug_cores(work_dir=work_dir, dcp_filename=dcp_filename)
    except Exception as e:
        return f"STATUS: ERROR - Unexpected failure during `xilinx_get_debug_cores`: {str(e)}"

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
