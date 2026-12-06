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

from cicd import cicd_run_pipeline, cicd_get_status

from xilinx import (
    xilinx_bd_add_ip,
    xilinx_bd_connect,
    xilinx_bd_delete,
    xilinx_bd_set_property,
    xilinx_create_bd,
    xilinx_find_libraries,
    xilinx_generate_bd_wrapper,
    xilinx_get_debug_cores,
    xilinx_get_hw_ilas,
    xilinx_get_hw_targets,
    xilinx_get_hw_vios,
    xilinx_implement_design,
    xilinx_inspect_bd,
    xilinx_inspect_project,
    xilinx_program_hw_devices,
    xilinx_report_ip_status,
    xilinx_report_timing_summary,
    xilinx_reset_run,
    xilinx_run_hw_ila,
    xilinx_set_hw_vio,
    xilinx_setup_debug,
    xilinx_synth_design,
    xilinx_upgrade_ip,
    xilinx_write_bitstream,
    xilinx_read_log,
    xilinx_apply_bd_automation,
    xilinx_report_drc,
    xilinx_report_methodology,
    xilinx_report_power,
    xilinx_write_project_tcl,
    xilinx_bd_disconnect,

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
    data_depth: int = 0,
    target_mask: str = "",
    device_mask: str = "",
    hw_server_url: str = "127.0.0.1:3121",
    wait_timeout_sec: int = 10,
) -> str:
    """
    Step 6 (Vivado `run_hw_ila` / `wait_on_hw_ila` / `upload_hw_ila_data`): Arms an exact ILA core
    on physical hardware, optionally sets capture window depth (`CONTROL.DATA_DEPTH`), waits for
    explicit trigger conditions (or `-trigger_now` when `trigger_immediate=True`), uploads the
    sample buffer, and renders an ASCII digital waveform diagram and Markdown table.
    Strict mode: `ila_name` is required (discover via `xilinx_get_hw_ilas`); you must explicitly set either
    `trigger_immediate=True` or non-empty `trigger_conditions` (never both, never neither).

    Args:
        ila_name: Exact ILA core name from `xilinx_get_hw_ilas` / `xilinx_program_hw_devices`, e.g. "hw_ila_1" (required; never guess).
        ltx_path: Relative path to the `.ltx` debug probes file, e.g. "build/led_blinker_top.ltx" (required to resolve probe names).
        trigger_conditions: Comma-separated AND-combined trigger expressions using exact probe names from `xilinx_get_hw_ilas`. Supports levels (`tick_1hz == 1'b1`, `count_reg[3:0] == 4'h5`), edges (`tick_1hz == 1'bR` rising, `1'bF` falling, `1'bB` both), and don't-cares (`4'b1XX0`). Operators: ==, !=, <, >, <=, >=. Leave empty when `trigger_immediate=True`.
        trigger_immediate: If True, triggers immediately (`run_hw_ila -trigger_now`) without waiting for conditions (default: False).
        trigger_position: Sample index of the trigger inside the capture window, 0 to data_depth-1 (default: 16).
        data_depth: Capture window sample count (`CONTROL.DATA_DEPTH`), power of 2 <= MAX_DATA_DEPTH (e.g., 64, 128, 256, 512, 1024). Use 0 for full synthesized core depth (default: 0).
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
            data_depth=data_depth,
            target_mask=target_mask,
            device_mask=device_mask,
            hw_server_url=hw_server_url,
            wait_timeout_sec=wait_timeout_sec,
        )
    except Exception as e:
        return f"STATUS: ERROR - Unexpected failure during `xilinx_run_hw_ila`: {str(e)}"

@mcp_app.tool(name="xilinx_reset_run")
def xilinx_reset_run_tool(work_dir: str = ".", include_bd: bool = False) -> str:
    """
    (Vivado `reset_run` equivalent): Safely deletes generated build checkpoints, reports, logs,
    and bitstream/XSA artifacts inside `<work_dir>/build/` while preserving all RTL (.v/.sv),
    constraint (.xdc), and (by default) Block Design project files (`build/bd_proj/`).

    Args:
        work_dir: Relative path to the project directory (always pass ".").
        include_bd: Also delete `build/bd_proj/` Block Design project directory (default: False).
    """
    try:
        return xilinx_reset_run(work_dir=work_dir, include_bd=include_bd)
    except Exception as e:
        return f"STATUS: ERROR - Unexpected failure during `xilinx_reset_run`: {str(e)}"



@mcp_app.tool(name="xilinx_inspect_bd")
def xilinx_inspect_bd_tool(work_dir: str = ".", bd_name: str = "") -> str:
    """
    BD Inspection (Vivado `get_bd_cells` / `get_bd_pins` / `get_bd_intf_pins`): Inspects the Block Design
    in `build/bd_proj/` and lists all IP cells, external ports, exact pin/interface names, connection status, and AXI address map.
    Always call this before connecting pins or modifying an existing Block Design.

    Args:
        work_dir: Relative project directory (always pass ".").
        bd_name: Optional Block Design name if multiple `.bd` projects exist in `build/bd_proj/`.
    """
    try:
        return xilinx_inspect_bd(work_dir=work_dir, bd_name=bd_name)
    except Exception as e:
        return f"STATUS: ERROR - Unexpected failure during `xilinx_inspect_bd`: {str(e)}"


@mcp_app.tool(name="xilinx_bd_add_ip")
def xilinx_bd_add_ip_tool(
    cell_name: str,
    work_dir: str = ".",
    ip_vlnv: str = "",
    module_name: str = "",
    rtl_files: str = "",
    config_dict: str = "",
    run_automation: bool = False,
    automation_rule: str = "",
    automation_options: str = "",
    bd_name: str = "",
) -> str:
    """
    BD Step 2 (Vivado `create_bd_cell` + `apply_bd_automation` + `regenerate_bd_layout`):
    Adds a Xilinx IP core (via `ip_vlnv`) OR a custom RTL module (via `module_name` + `rtl_files`)
    to the Block Design, optionally applies board/AXI automation, updates GUI layout, and lists all cell pins.

    Args:
        cell_name: Instance name in Block Design, e.g. "processing_system7_0" or "axi_gpio_0" (required).
        work_dir: Relative project directory (always pass ".").
        ip_vlnv: Exact Xilinx IP VLNV identifier, e.g. "xilinx.com:ip:processing_system7:5.5" or "xilinx.com:ip:axi_gpio:2.0".
        module_name: Custom RTL module name to instantiate via `-type module` (use instead of `ip_vlnv`).
        rtl_files: Comma-separated relative `.v`/`.sv` files needed when `module_name` is used.
        config_dict: Optional comma-separated IP configuration pairs, e.g. "CONFIG.C_GPIO_WIDTH=2, CONFIG.C_ALL_OUTPUTS=1".
        run_automation: Run Vivado `apply_bd_automation` after adding the cell (default: False).
        automation_rule: Automation rule VLNV when `run_automation=True` (e.g., "xilinx.com:bd_rule:processing_system7" or "xilinx.com:bd_rule:axi4").
        automation_options: Tcl dictionary options for `apply_bd_automation` (e.g., "Master {/processing_system7_0/M_AXI_GP0} Clk {Auto}").
        bd_name: Optional Block Design name if multiple exist.
    """
    try:
        return xilinx_bd_add_ip(
            work_dir=work_dir,
            cell_name=cell_name,
            ip_vlnv=ip_vlnv,
            module_name=module_name,
            rtl_files=rtl_files,
            config_dict=config_dict,
            run_automation=run_automation,
            automation_rule=automation_rule,
            automation_options=automation_options,
            bd_name=bd_name,
        )
    except Exception as e:
        return f"STATUS: ERROR - Unexpected failure during `xilinx_bd_add_ip`: {str(e)}"


@mcp_app.tool(name="xilinx_bd_connect")
def xilinx_bd_connect_tool(
    source: str,
    work_dir: str = ".",
    target: str = "",
    make_external: bool = False,
    external_name: str = "",
    bd_name: str = "",
) -> str:
    """
    BD Step 3 (Vivado `connect_bd_net` / `connect_bd_intf_net` / `make_bd_pins_external`):
    Connects two exact Block Design pins/interfaces (`source` -> `target`) OR promotes `source`
    to an external top-level port/interface (`make_external=True`).

    Args:
        source: Exact source BD pin or interface pin from `xilinx_inspect_bd`, e.g. "processing_system7_0/FCLK_CLK0" (required).
        work_dir: Relative project directory (always pass ".").
        target: Exact destination BD pin or interface pin, e.g. "axi_gpio_0/s_axi_aclk" (required unless `make_external=True`).
        make_external: Promote `source` pin/interface to an external top-level port (default: False).
        external_name: Optional external port name when `make_external=True` (e.g., "LED").
        bd_name: Optional Block Design name if multiple exist.
    """
    try:
        return xilinx_bd_connect(
            work_dir=work_dir,
            source=source,
            target=target,
            make_external=make_external,
            external_name=external_name,
            bd_name=bd_name,
        )
    except Exception as e:
        return f"STATUS: ERROR - Unexpected failure during `xilinx_bd_connect`: {str(e)}"


@mcp_app.tool(name="xilinx_generate_bd_wrapper")
def xilinx_generate_bd_wrapper_tool(
    work_dir: str = ".",
    bd_name: str = "",
    assign_addresses: bool = True,
) -> str:
    """
    BD Step 4 (Vivado `validate_bd_design` + `generate_target all` + `make_wrapper -top`):
    Validates the Block Design, assigns AXI address segments, generates all IP targets,
    and creates `<bd_name>_wrapper.v` in `work_dir` ready for `xilinx_synth_design`.

    Args:
        work_dir: Relative project directory (always pass ".").
        bd_name: Optional Block Design name if multiple exist.
        assign_addresses: Automatically assign unmapped AXI address segments via `assign_bd_address` (default: True).
    """
    try:
        return xilinx_generate_bd_wrapper(
            work_dir=work_dir,
            bd_name=bd_name,
            assign_addresses=assign_addresses,
        )
    except Exception as e:
        return f"STATUS: ERROR - Unexpected failure during `xilinx_generate_bd_wrapper`: {str(e)}"
@mcp_app.tool(name="xilinx_find_libraries")
def xilinx_find_libraries_tool(
    search_dir: str = ".",
    bd_file: str = "",
    max_depth: int = 5,
) -> str:
    """
    (Discovery - `.bd` dependency parser + IP-XACT `component.xml` & `board.xml` scanner):
    Parses a `.bd` file (if provided) to list required third-party IP VLNVs, custom HDL modules,
    and target `part`/`board_part`, and scans `search_dir` to locate exact `ip_repo_paths`
    and `board_repo_path` directories on disk. Always call this when working with `.bd` files
    or third-party IP cores so you never guess repository paths.

    Args:
        search_dir: Directory path to scan for `component.xml` and `board.xml` (default: ".", or parent/repo dir like ".." or "/path/to/ip_repo").
        bd_file: Optional relative path to a `.bd` file (e.g., "gpu.bd") to extract its required external IPs and HDL module references.
        max_depth: Maximum folder recursion depth during scan (default: 5).
    """
    try:
        return xilinx_find_libraries(
            search_dir=search_dir,
            bd_file=bd_file,
            max_depth=max_depth,
        )
    except Exception as e:
        return f"STATUS: ERROR - Unexpected failure during `xilinx_find_libraries`: {str(e)}"


@mcp_app.tool(name="xilinx_create_bd")
def xilinx_create_bd_tool(
    part: str,
    work_dir: str = ".",
    bd_name: str = "gpu",
    source_bd_file: str = "",
    ip_repo_paths: str = "",
    board_part: str = "",
    board_repo_path: str = "",
    force: bool = True,
) -> str:
    """
    BD Step 1 (Vivado `create_project` + `create_bd_design` / `import_files`): Creates a persistent Vivado project
    in `build/bd_proj/` (openable in Vivado GUI) and either creates an empty Block Design or imports an existing `.bd` / `.tcl` file.
    Automatically adds local `.v`/`.sv` RTL files from `work_dir` and configures `ip_repo_paths` / `board_repo_path`.

    Args:
        part: Exact AMD/Xilinx FPGA/SoC part number, e.g. "xc7z020clg484-1" (required; never guess).
        work_dir: Relative project directory (always pass ".").
        bd_name: Block Design name (default: "gpu").
        source_bd_file: Optional relative path to an existing `.bd` or `.tcl` file to import (e.g., "gpu.bd").
        ip_repo_paths: Optional comma-separated paths to third-party IP repositories (discovered via `xilinx_find_libraries`).
        board_part: Optional exact board part VLNV from board files.
        board_repo_path: Optional directory containing custom board definition folders (`board.xml`).
        force: Overwrite existing `build/bd_proj` if True (default: True).
    """
    try:
        return xilinx_create_bd(
            work_dir=work_dir,
            part=part,
            bd_name=bd_name,
            source_bd_file=source_bd_file,
            ip_repo_paths=ip_repo_paths,
            board_part=board_part,
            board_repo_path=board_repo_path,
            force=force,
        )
    except Exception as e:
        return f"STATUS: ERROR - Unexpected failure during `xilinx_create_bd`: {str(e)}"
@mcp_app.tool(name="xilinx_report_ip_status")
def xilinx_report_ip_status_tool(
    work_dir: str = ".",
    bd_name: str = "",
) -> str:
    """
    (Vivado `update_ip_catalog` + `report_ip_status`): Verifies whether all IP cores in the
    Block Design (`build/bd_proj/`) match the latest versions and file timestamps in `ip_repo_paths`.
    Always call this after importing a `.bd` project in CI/CD or shared IP workflows; if any IP
    is out-of-date or modified on disk, ask the user whether to upgrade before proceeding.

    Args:
        work_dir: Relative project directory (always pass ".").
        bd_name: Optional Block Design name if multiple `.bd` projects exist in `build/bd_proj/`.
    """
    try:
        return xilinx_report_ip_status(work_dir=work_dir, bd_name=bd_name)
    except Exception as e:
        return f"STATUS: ERROR - Unexpected failure during `xilinx_report_ip_status`: {str(e)}"
@mcp_app.tool(name="xilinx_upgrade_ip")
def xilinx_upgrade_ip_tool(
    work_dir: str = ".",
    ip_names: str = "",
    bd_name: str = "",
) -> str:
    """
    (Vivado `upgrade_ip`): Upgrades locked or out-of-date IP cores in the Block Design
    (`build/bd_proj/`) to match the active Vivado version and `ip_repo_paths`.
    Strict CI/CD rule: NEVER call this automatically—only call AFTER `xilinx_report_ip_status`
    and explicit user approval.

    Args:
        work_dir: Relative project directory (always pass ".").
        ip_names: Optional comma-separated IP instance names to upgrade (e.g., "gpu_rgb2dvi_0_0, gpu_clk_wiz_0_0"). Leave empty to upgrade all locked/out-of-date IPs in the BD.
        bd_name: Optional Block Design name if multiple `.bd` projects exist in `build/bd_proj/`.
    """
    try:
        return xilinx_upgrade_ip(work_dir=work_dir, ip_names=ip_names, bd_name=bd_name)
    except Exception as e:
        return f"STATUS: ERROR - Unexpected failure during `xilinx_upgrade_ip`: {str(e)}"
@mcp_app.tool(name="xilinx_report_timing_summary")
def xilinx_report_timing_summary_tool(
    work_dir: str = ".",
    dcp_filename: str = "build/post_route.dcp",
    max_paths: int = 5,
    check_cdc: bool = True,
) -> str:
    """
    (Vivado `report_timing_summary` + `report_clock_interaction`): Opens a `.dcp` checkpoint
    (`build/post_route.dcp` or `build/post_synth.dcp`) and extracts setup/hold timing summary
    (WNS, TNS, WHS, THS), worst critical paths (`Source`, `Destination`, `Slack`, `Data Path Delay`),
    and clock-domain crossing (CDC) safety status. Call this whenever `xilinx_implement_design`
    reports timing violations (`WNS < 0`) or when verifying multi-clock designs.

    Args:
        work_dir: Relative project directory (always pass ".").
        dcp_filename: Relative `.dcp` checkpoint path (default: "build/post_route.dcp"; can also inspect "build/post_synth.dcp").
        max_paths: Number of worst timing paths to extract (1..50, default: 5).
        check_cdc: Also run `report_clock_interaction` to check clock-domain crossings (default: True).
    """
    try:
        return xilinx_report_timing_summary(
            work_dir=work_dir,
            dcp_filename=dcp_filename,
            max_paths=max_paths,
            check_cdc=check_cdc,
        )
    except Exception as e:
        return f"STATUS: ERROR - Unexpected failure during `xilinx_report_timing_summary`: {str(e)}"

@mcp_app.tool(name="xilinx_bd_set_property")
def xilinx_bd_set_property_tool(
    cell_name: str,
    config_dict: str,
    work_dir: str = ".",
    bd_name: str = "",
) -> str:
    """
    BD Edit (Vivado `set_property -dict [list CONFIG.PARAM VALUE] [get_bd_cells ...]`):
    Modifies configuration parameters (`CONFIG.*`) of an existing IP cell in the Block Design
    (`build/bd_proj/`) without deleting or recreating it, updates GUI layout (`regenerate_bd_layout`),
    and saves `.bd`/`.xpr` + `.tcl`.

    Args:
        cell_name: Exact IP instance name from `xilinx_inspect_bd`, e.g. "clk_wiz_0" or "axi_gpio_0" (required).
        config_dict: Comma-separated configuration pairs, e.g. "CONFIG.CLKOUT1_REQUESTED_OUT_FREQ=148.5, CONFIG.USE_RESET=false" (required).
        work_dir: Relative project directory (always pass ".").
        bd_name: Optional Block Design name if multiple `.bd` projects exist in `build/bd_proj/`.
    """
    try:
        return xilinx_bd_set_property(
            work_dir=work_dir,
            cell_name=cell_name,
            config_dict=config_dict,
            bd_name=bd_name,
        )
    except Exception as e:
        return f"STATUS: ERROR - Unexpected failure during `xilinx_bd_set_property`: {str(e)}"


@mcp_app.tool(name="xilinx_bd_delete")
def xilinx_bd_delete_tool(
    objects: str,
    work_dir: str = ".",
    bd_name: str = "",
) -> str:
    """
    BD Edit (Vivado `delete_bd_objs`): Deletes specified IP cells, nets, interface nets, or external ports
    from the Block Design (`build/bd_proj/`), updates GUI layout (`regenerate_bd_layout`),
    and saves `.bd`/`.xpr` + `.tcl`.

    Args:
        objects: Comma-separated exact BD object names from `xilinx_inspect_bd` (e.g., "axi_gpio_0, user_leds" or "processing_system7_0/FCLK_CLK0") (required).
        work_dir: Relative project directory (always pass ".").
        bd_name: Optional Block Design name if multiple `.bd` projects exist in `build/bd_proj/`.
    """
    try:
        return xilinx_bd_delete(
            work_dir=work_dir,
            objects=objects,
            bd_name=bd_name,
        )
    except Exception as e:
        return f"STATUS: ERROR - Unexpected failure during `xilinx_bd_delete`: {str(e)}"


@mcp_app.tool(name="xilinx_get_hw_vios")
def xilinx_get_hw_vios_tool(
    target_mask: str = "",
    device_mask: str = "",
    ltx_path: str = "",
    hw_server_url: str = "127.0.0.1:3121",
) -> str:
    """
    (Vivado `get_hw_vios` / `refresh_hw_vio`): Scans connected JTAG hardware for Virtual Input/Output (VIO) cores,
    lists all input (`probe_in`) and output (`probe_out`) probes, their bit widths, and current live values.
    Call this before `xilinx_set_hw_vio` to discover exact `vio_name` and output probe names.

    Args:
        target_mask: JTAG target substring/serial filter. Required if > 1 JTAG target is connected.
        device_mask: FPGA device substring filter (e.g., "xc7z020"). Required if > 1 FPGA is on the chain.
        ltx_path: Relative path to the `.ltx` debug probes file (e.g., "build/design_top.ltx") to resolve probe names.
        hw_server_url: Hardware server host and port (default: "127.0.0.1:3121").
    """
    try:
        return xilinx_get_hw_vios(
            target_mask=target_mask,
            device_mask=device_mask,
            ltx_path=ltx_path,
            hw_server_url=hw_server_url,
        )
    except Exception as e:
        return f"STATUS: ERROR - Unexpected failure during `xilinx_get_hw_vios`: {str(e)}"


@mcp_app.tool(name="xilinx_set_hw_vio")
def xilinx_set_hw_vio_tool(
    vio_name: str,
    probe_values: str,
    ltx_path: str = "",
    radix: str = "HEX",
    target_mask: str = "",
    device_mask: str = "",
    hw_server_url: str = "127.0.0.1:3121",
) -> str:
    """
    (Vivado `set_property OUTPUT_VALUE` + `commit_hw_vio` + `refresh_hw_vio`): Drives virtual output
    probes (`probe_out`) on a hardware VIO core over JTAG without touching physical board buttons/switches,
    commits the values to the FPGA fabric, and reads back updated VIO probe states.

    Args:
        vio_name: Exact VIO core name from `xilinx_get_hw_vios`, e.g. "hw_vio_1" (required; never guess).
        probe_values: Comma-separated `probe_name=value` assignments for output probes (e.g., "rst_n=1, mode_sel=3" or "data_in=FF") (required).
        ltx_path: Relative path to the `.ltx` debug probes file (e.g., "build/design_top.ltx") to resolve probe names.
        radix: Value radix for `OUTPUT_VALUE` ("HEX", "BINARY", or "UNSIGNED", default: "HEX").
        target_mask: JTAG target substring/serial filter. Required if > 1 JTAG target is connected.
        device_mask: FPGA device substring filter (e.g., "xc7z020"). Required if > 1 FPGA is on the chain.
        hw_server_url: Hardware server host and port (default: "127.0.0.1:3121").
    """
    try:
        return xilinx_set_hw_vio(
            vio_name=vio_name,
            probe_values=probe_values,
            ltx_path=ltx_path,
            radix=radix,
            target_mask=target_mask,
            device_mask=device_mask,
            hw_server_url=hw_server_url,
        )
    except Exception as e:
        return f"STATUS: ERROR - Unexpected failure during `xilinx_set_hw_vio`: {str(e)}"

@mcp_app.tool(name="xilinx_read_log")
def xilinx_read_log_tool(
    work_dir: str = ".",
    log_file: str = "build/synth.log",
    filter_pattern: str = "ERROR|CRITICAL WARNING|WARNING",
    expand_id: str = "",
    tail_lines: int = 40,
) -> str:
    """
    (Vivado Messages-style Log & Report Reader): Safely inspects Vivado `.log` or `.rpt` files
    inside `build/`. Folds repeated Vivado Message IDs (e.g. `[Board 49-26]`, `[Place 30-68]`)
    just like the Vivado GUI Messages window—showing the first occurrence + `(+N more [ID])`—and
    allows expanding any specific group via `expand_id`.

    Args:
        work_dir: Relative project directory (always pass ".").
        log_file: Relative path to a `.log` or `.rpt` file inside `build/` (e.g., "build/synth.log", "build/implement.log").
        filter_pattern: Case-insensitive regex to filter lines (default: "ERROR|CRITICAL WARNING|WARNING"). Leave empty for raw tail.
        expand_id: Optional Vivado Message ID to expand all occurrences (e.g., "Place 30-68" or "Common 17-55").
        tail_lines: Maximum number of lines/groups to return (1..150, default: 40).
    """
    try:
        return xilinx_read_log(
            work_dir=work_dir,
            log_file=log_file,
            filter_pattern=filter_pattern,
            expand_id=expand_id,
            tail_lines=tail_lines,
        )
    except Exception as e:
        return f"STATUS: ERROR - Unexpected failure during `xilinx_read_log`: {str(e)}"



@mcp_app.tool(name="xilinx_apply_bd_automation")
def xilinx_apply_bd_automation_tool(
    rule: str,
    target_objects: str,
    config: str = "",
    work_dir: str = ".",
    bd_name: str = "",
) -> str:
    """
    BD Automation (1:1 Vivado `apply_bd_automation`): Runs official Vivado Block Design
    connection automation on existing BD interface pins, pins, or cells—automatically inserting
    AXI Interconnect/SmartConnect protocol bridges (e.g. AXI3 <-> AXI4-Lite), clock nets, and resets.
    Prefer this over manual `xilinx_bd_connect` when connecting AXI masters/slaves or Zynq PS7.

    Args:
        rule: Official Vivado BD rule VLNV, e.g. "xilinx.com:bd_rule:axi4", "xilinx.com:bd_rule:processing_system7", or "xilinx.com:bd_rule:clkrst" (required).
        target_objects: Comma-separated exact BD interface pins, pins, or cells from `xilinx_inspect_bd`, e.g. "VDMA/S_AXI_LITE, VTC/ctrl, clk_wiz_0/s_axi_lite" (required).
        config: Optional Vivado `-config` dictionary string, e.g. "Master {/processing_system7_0/M_AXI_GP0} Clk {Auto}" or "Slave {/processing_system7_0/S_AXI_HP0} Clk {Auto}".
        work_dir: Relative project directory (always pass ".").
        bd_name: Optional Block Design name if multiple `.bd` projects exist in `build/bd_proj/`.
    """
    try:
        return xilinx_apply_bd_automation(
            work_dir=work_dir,
            rule=rule,
            target_objects=target_objects,
            config=config,
            bd_name=bd_name,
        )
    except Exception as e:
        return f"STATUS: ERROR - Unexpected failure during `xilinx_apply_bd_automation`: {str(e)}"

@mcp_app.tool(name="xilinx_report_drc")
def xilinx_report_drc_tool(
    work_dir: str = ".",
    dcp_filename: str = "build/post_route.dcp",
    check_io: bool = True,
) -> str:
    """
    (1:1 Vivado `report_drc` + `report_io`): Opens a `.dcp` checkpoint (`build/post_route.dcp`
    or `build/post_synth.dcp`), runs full Design Rule Checks and I/O pinout checks, and returns
    structured DRC violation counts and unconstrained I/O ports for CI/CD quality gates.

    Args:
        work_dir: Relative project directory (always pass ".").
        dcp_filename: Relative `.dcp` checkpoint path (default: "build/post_route.dcp").
        check_io: Also run `report_io` to detect ports missing `PACKAGE_PIN` or `IOSTANDARD` (default: True).
    """
    try:
        return xilinx_report_drc(work_dir=work_dir, dcp_filename=dcp_filename, check_io=check_io)
    except Exception as e:
        return f"STATUS: ERROR - Unexpected failure during `xilinx_report_drc`: {str(e)}"


@mcp_app.tool(name="xilinx_report_methodology")
def xilinx_report_methodology_tool(
    work_dir: str = ".",
    dcp_filename: str = "build/post_route.dcp",
    check_cdc: bool = True,
) -> str:
    """
    (1:1 Vivado `report_methodology` + `report_cdc`): Opens a `.dcp` checkpoint, runs UltraFast
    Design Methodology checks and structural CDC checks, and returns structured violation summaries
    for CI/CD sign-off gates.

    Args:
        work_dir: Relative project directory (always pass ".").
        dcp_filename: Relative `.dcp` checkpoint path (default: "build/post_route.dcp").
        check_cdc: Also run `report_cdc` to check clock-domain crossing synchronizers (default: True).
    """
    try:
        return xilinx_report_methodology(work_dir=work_dir, dcp_filename=dcp_filename, check_cdc=check_cdc)
    except Exception as e:
        return f"STATUS: ERROR - Unexpected failure during `xilinx_report_methodology`: {str(e)}"


@mcp_app.tool(name="xilinx_report_power")
def xilinx_report_power_tool(
    work_dir: str = ".",
    dcp_filename: str = "build/post_route.dcp",
) -> str:
    """
    (1:1 Vivado `report_power`): Opens a `.dcp` checkpoint and runs vectorless power & thermal
    estimation, returning Total On-Chip Power (W), Dynamic/Static Power, Junction Temperature (C),
    and Thermal Margin for CI/CD thermal budget checks.

    Args:
        work_dir: Relative project directory (always pass ".").
        dcp_filename: Relative `.dcp` checkpoint path (default: "build/post_route.dcp").
    """
    try:
        return xilinx_report_power(work_dir=work_dir, dcp_filename=dcp_filename)
    except Exception as e:
        return f"STATUS: ERROR - Unexpected failure during `xilinx_report_power`: {str(e)}"


@mcp_app.tool(name="xilinx_write_project_tcl")
def xilinx_write_project_tcl_tool(
    work_dir: str = ".",
    output_tcl: str = "recreate_project.tcl",
    xpr_filename: str = "",
    use_bd_tcl: bool = True,
    force: bool = True,
) -> str:
    """
    (1:1 Vivado `write_project_tcl`): Exports an existing Vivado `.xpr` project (defaults to
    `build/bd_proj/*.xpr`) into a clean, portable Tcl script (`output_tcl`) with relative paths
    for version control (Git) and headless CI/CD project reconstruction.

    Args:
        work_dir: Relative project directory (always pass ".").
        output_tcl: Relative path for the exported project Tcl script (default: "recreate_project.tcl").
        xpr_filename: Optional relative path to a specific `.xpr` file. Auto-detects `build/bd_proj/*.xpr` if omitted.
        use_bd_tcl: Reference `.bd` files cleanly without copying generated IP outputs (default: True).
        force: Overwrite `output_tcl` if it already exists (default: True).
    """
    try:
        return xilinx_write_project_tcl(
            work_dir=work_dir,
            output_tcl=output_tcl,
            xpr_filename=xpr_filename,
            use_bd_tcl=use_bd_tcl,
            force=force,
        )
    except Exception as e:
        return f"STATUS: ERROR - Unexpected failure during `xilinx_write_project_tcl`: {str(e)}"

@mcp_app.tool(name="xilinx_bd_disconnect")
def xilinx_bd_disconnect_tool(
    pins: str,
    work_dir: str = ".",
    bd_name: str = "",
) -> str:
    """
    BD Edit (1:1 Vivado `disconnect_bd_net` / `disconnect_bd_intf_net`): Disconnects one or
    more Block Design pins or interface pins from their currently attached nets without deleting
    the nets themselves or other branches. Always call this before `xilinx_bd_connect` when
    rewiring an already-connected input pin.

    Args:
        pins: Comma-separated exact BD pin or interface pin names from `xilinx_inspect_bd`, e.g. "VIDEO2RGB/aresetn" (required).
        work_dir: Relative project directory (always pass ".").
        bd_name: Optional Block Design name if multiple `.bd` projects exist in `build/bd_proj/`.
    """
    try:
        return xilinx_bd_disconnect(work_dir=work_dir, pins=pins, bd_name=bd_name)
    except Exception as e:
        return f"STATUS: ERROR - Unexpected failure during `xilinx_bd_disconnect`: {str(e)}"


@mcp_app.tool(name="cicd_run_pipeline")
def cicd_run_pipeline_tool(
    work_dir: str = ".",
    vendor: str = "xilinx",
    top_module: str = "",
    part: str = "",
    xdc_filename: str = "",
    max_stage: int = 3,
    run_sim: bool = False,
    export_xsa: bool = False,
    ip_repo_paths: str = "",
    stop_on_fail: bool = True,
    force_rerun: bool = False,
) -> str:
    """
    (Layer-2 Vendor-Agnostic CI/CD Pipeline Runner with Smart Cache): Orchestrates staged
    FPGA/SoC CI/CD quality gates (Stage 1..4), skips previously passed stages when live SHA-256
    input fingerprints and on-disk checkpoints are unchanged (unless `force_rerun=True`),
    records provenance in `build/cicd_manifest.json`, and appends QoR metrics to `build/cicd_history.jsonl`.

    Args:
        work_dir: Relative project directory (always pass ".").
        vendor: EDA toolchain adapter name (e.g., "xilinx"; extensible to "altera", "yosys").
        top_module: Exact top-level RTL/wrapper module name (required when max_stage >= 2).
        part: Exact target FPGA/SoC part number (required when max_stage >= 2).
        xdc_filename: Relative constraints file path if > 1 constraints file exists.
        max_stage: Highest CI/CD stage to execute (1=Lint/Sim, 2=Synth/DRC/CDC, 3=P&R Sign-Off, 4=Release Artifacts; default: 3).
        run_sim: Run RTL testbench simulation during Stage 1 (default: False).
        export_xsa: Export hardware `.xsa` platform during Stage 4 (default: False).
        ip_repo_paths: Optional comma-separated IP repository paths to fingerprint in `cicd_manifest.json`.
        stop_on_fail: Abort remaining stages immediately on first gate failure (Fail-Fast, default: True).
        force_rerun: Bypass content-addressable cache and re-execute all requested stages from scratch (default: False).
    """
    try:
        return cicd_run_pipeline(
            work_dir=work_dir,
            vendor=vendor,
            top_module=top_module,
            part=part,
            xdc_filename=xdc_filename,
            max_stage=max_stage,
            run_sim=run_sim,
            export_xsa=export_xsa,
            ip_repo_paths=ip_repo_paths,
            stop_on_fail=stop_on_fail,
            force_rerun=force_rerun,
        )
    except Exception as e:
        return f"STATUS: ERROR - Unexpected failure during `cicd_run_pipeline`: {str(e)}"

@mcp_app.tool(name="cicd_get_status")
def cicd_get_status_tool(
    work_dir: str = ".",
    start_index: int | None = None,
    page_size: int = 5,
    include_raw_records: bool = True,
) -> str:
    """
    (Layer-2 Vendor-Agnostic CI/CD Status & Paginated History Reader):
    Inspects `build/cicd_manifest.json` and paginates `build/cicd_history.jsonl` in slices of
    `page_size` (defaults to 5 records: the latest 5 when `start_index` is None, or records
    `start_index .. start_index + page_size - 1` when `start_index` is provided, e.g., 0 -> 0..4,
    10 -> 10..14) so an agent can bisect historical regressions without flooding the context window.

    Args:
        work_dir: Relative project directory (always pass ".").
        start_index: Optional 0-based starting record index in `build/cicd_history.jsonl` (omit for latest 5).
        page_size: Number of history records per page (1..25, default: 5).
        include_raw_records: Include full single-line JSON records for exact fingerprint/metric diffing (default: True).
    """
    try:
        return cicd_get_status(
            work_dir=work_dir,
            start_index=start_index,
            page_size=page_size,
            include_raw_records=include_raw_records,
        )
    except Exception as e:
        return f"STATUS: ERROR - Unexpected failure during `cicd_get_status`: {str(e)}"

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
