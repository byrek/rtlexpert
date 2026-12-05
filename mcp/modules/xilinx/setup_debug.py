import shutil
import subprocess
from pathlib import Path

from .common import (
    _extract_vivado_diagnostics,
    _format_vivado_failure,
    _run_cmd_pgid,
    get_vivado_env,
    rel_path,
    resolve_llm_path,
)


def xilinx_setup_debug(
    work_dir: str,
    clk_net: str,
    debug_nets: str = "",
    sample_depth: int = 1024,
    input_pipe_stages: int = 1,
    clk_freq_hz: int = 0,
    user_scan_chain: int = 1,
    dcp_filename: str = "build/post_synth.dcp",
    timeout_seconds: int = 300,
) -> str:
    """
    Step 2 (Atomic - Vivado `create_debug_core` / `implement_debug_core`): Opens `post_synth.dcp`,
    inserts an ILA debug core (`u_ila_0`), resolves requested net names strictly without silent
    clock fallbacks, connects `u_ila_0/clk` and `dbg_hub/clk`, runs `implement_debug_core`,
    and saves `build/post_ila.dcp`.
    """
    if not clk_net or not clk_net.strip():
        return "STATUS: ERROR - `clk_net` is required (e.g., 'clk_IBUF_BUFG')."

    vivado_bin = shutil.which("vivado")
    if not vivado_bin:
        return "STATUS: ERROR - 'vivado' was not found in PATH."

    project_dir = resolve_llm_path(work_dir)
    if not project_dir.is_dir():
        return f"STATUS: ERROR - Working directory does not exist: {work_dir}"

    in_dcp = (
        resolve_llm_path(str(project_dir / dcp_filename))
        if not Path(dcp_filename).is_absolute()
        else resolve_llm_path(dcp_filename)
    )
    if not in_dcp.is_file():
        return f"STATUS: ERROR - Input synthesis checkpoint not found: {dcp_filename}"

    valid_depths = (1024, 2048, 4096, 8192, 16384, 32768, 65536, 131072)
    if sample_depth not in valid_depths:
        return f"STATUS: ERROR - Invalid sample_depth={sample_depth}. Allowed values: {valid_depths}"

    if user_scan_chain not in (1, 2, 3, 4):
        return f"STATUS: ERROR - Invalid user_scan_chain={user_scan_chain}. Allowed values: 1, 2, 3, 4."

    build_dir = project_dir / "build"
    build_dir.mkdir(parents=True, exist_ok=True)
    out_dcp = build_dir / "post_ila.dcp"
    log_path = build_dir / "setup_debug.log"

    net_list = [n.strip() for n in debug_nets.split(",") if n and n.strip()]
    resolve_nets_tcl = "\n".join(f'resolve_and_mark_net "{n}"' for n in net_list)

    freq_override_tcl = (
        f"    set_property C_CLK_INPUT_FREQ_HZ {int(clk_freq_hz)} [get_debug_cores dbg_hub]\n"
        f"    set_property C_ENABLE_CLK_DIVIDER false [get_debug_cores dbg_hub]"
        if clk_freq_hz and int(clk_freq_hz) > 0
        else ""
    )

    tcl_script = f"""
open_checkpoint "{in_dcp}"

set req_clk "{clk_net.strip()}"
set clk_candidates [list $req_clk "${{req_clk}}_IBUF_BUFG" "${{req_clk}}_IBUF"]
set clk_driver ""
foreach c $clk_candidates {{
    set found [get_nets -hierarchical -quiet $c]
    if {{[llength $found] > 0 && [llength [get_pins -quiet -of_objects [lindex $found 0]]] > 0}} {{
        set clk_driver [lindex $found 0]
        break
    }}
}}
if {{$clk_driver eq ""}} {{
    set avail_gclks [get_nets -hierarchical -quiet -filter {{TYPE == GLOBAL_CLOCK}}]
    puts "ERROR: Sampling clock net '$req_clk' not found in fabric. Available global clocks: [join $avail_gclks {{, }}]"
    exit 1
}}
puts "ILA_RESOLVED_CLK: $clk_driver"
proc resolve_and_mark_net {{pattern}} {{
    set candidates [list "${{pattern}}_IBUF" "${{pattern}}_OBUF" "${{pattern}}_IBUF[*]" "${{pattern}}_OBUF[*]" $pattern "${{pattern}}[*]"]
    set marked_any 0
    foreach cand $candidates {{
        set nets [get_nets -hierarchical -quiet $cand]
        foreach n $nets {{
            if {{[llength [get_pins -quiet -of_objects $n]] > 0}} {{
                set_property MARK_DEBUG true $n
                set marked_any 1
            }}
        }}
        if {{$marked_any}} {{
            break
        }}
    }}
    if {{!$marked_any}} {{
        puts "ERROR: Requested debug net '$pattern' not found or not probeable in synthesized netlist."
        exit 1
    }}
}}

{resolve_nets_tcl}

set dbg_nets [lsort -unique [get_nets -hierarchical -filter {{MARK_DEBUG == 1}}]]
if {{[llength $dbg_nets] == 0}} {{
    puts "ERROR: No MARK_DEBUG nets found in design. Pass explicit comma-separated net names in `debug_nets`."
    exit 1
}}

array unset bus_map
foreach net $dbg_nets {{
    if {{[regexp {{^(.*)\\[(\\d+)\\]$}} $net -> base idx]}} {{
        lappend bus_map($base) [list $idx $net]
    }} else {{
        set bus_map($net) [list [list 0 $net]]
    }}
}}

set bus_names [lsort [array names bus_map]]
puts "ILA_TOTAL_PROBES: [llength $bus_names]"

create_debug_core u_ila_0 ila
set_property C_DATA_DEPTH {sample_depth} [get_debug_cores u_ila_0]
set_property C_TRIGIN_EN false [get_debug_cores u_ila_0]
set_property C_TRIGOUT_EN false [get_debug_cores u_ila_0]
set_property C_ADV_TRIGGER false [get_debug_cores u_ila_0]
set_property C_INPUT_PIPE_STAGES {input_pipe_stages} [get_debug_cores u_ila_0]
set_property ALL_PROBE_SAME_MU true [get_debug_cores u_ila_0]
set_property ALL_PROBE_SAME_MU_CNT 1 [get_debug_cores u_ila_0]

set_property port_width 1 [get_debug_ports u_ila_0/clk]
connect_debug_port u_ila_0/clk $clk_driver

set probe_idx 0
foreach bname $bus_names {{
    set entries [lsort -integer -index 0 $bus_map($bname)]
    set width [llength $entries]
    set ordered_nets [list]
    foreach item $entries {{
        lappend ordered_nets [lindex $item 1]
    }}

    if {{$probe_idx == 0}} {{
        set port_name "u_ila_0/probe0"
    }} else {{
        set port_name "u_ila_0/probe$probe_idx"
        create_debug_port u_ila_0 probe
    }}

    set_property port_width $width [get_debug_ports $port_name]
    connect_debug_port $port_name $ordered_nets
    puts "  ILA_CONNECTED: $port_name <- $bname (width=$width)"
    incr probe_idx
}}

if {{[llength [get_debug_cores -quiet dbg_hub]] == 0}} {{
    create_debug_core dbg_hub debug_hub
}}
set_property C_USER_SCAN_CHAIN {user_scan_chain} [get_debug_cores dbg_hub]
{freq_override_tcl}
connect_debug_port dbg_hub/clk $clk_driver

implement_debug_core

write_checkpoint -force "{out_dcp}"
exit 0
"""

    vivado_env = get_vivado_env()
    tcl_path = build_dir / "run_setup_debug.tcl"
    tcl_path.write_text(tcl_script.strip() + "\n", encoding="utf-8")

    cmd = [vivado_bin, "-mode", "batch", "-nolog", "-nojournal", "-source", str(tcl_path)]
    try:
        res = _run_cmd_pgid(cmd, build_dir, vivado_env, timeout_seconds, pattern_hint="run_setup_debug.tcl")
        raw_out = (res.stdout or "") + "\n" + (res.stderr or "")
        log_path.write_text(raw_out, encoding="utf-8")

        connected_lines = [
            line.strip()
            for line in raw_out.splitlines()
            if line.strip().startswith(("ILA_RESOLVED_CLK:", "ILA_TOTAL_PROBES:", "ILA_CONNECTED:"))
        ]
        _, crit_warnings = _extract_vivado_diagnostics(raw_out, project_dir=project_dir)

        report = [
            f"STATUS: PASS - ILA core 'u_ila_0' inserted and implemented (depth={sample_depth}).",
            f"Checkpoint: {rel_path(out_dcp, project_dir)} (Full log: {rel_path(log_path, project_dir)})",
        ]
        if connected_lines:
            report.append("Probes Summary:\n" + "\n".join(connected_lines))
        if crit_warnings:
            report.append("Critical Warnings:\n" + "\n".join(f"  {w}" for w in crit_warnings))
        return "\n".join(report)

    except subprocess.TimeoutExpired:
        return f"STATUS: FAIL - `xilinx_setup_debug` timed out after {timeout_seconds}s."
    except subprocess.CalledProcessError as e:
        err_out = (e.stdout or "") + "\n" + (e.stderr or "")
        log_path.write_text(err_out, encoding="utf-8")
        return _format_vivado_failure("setup_debug", err_out, log_path, base_dir=project_dir)
