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
from .inspect_bd import _locate_bd_project


def xilinx_bd_connect(
    work_dir: str,
    source: str,
    target: str = "",
    make_external: bool = False,
    external_name: str = "",
    bd_name: str = "",
    timeout_seconds: int = 120,
) -> str:
    """
    BD Step 3 (Atomic - Vivado `connect_bd_net` / `connect_bd_intf_net` / `make_bd_pins_external`):
    Connects two exact BD pins or interface pins (e.g. `source='processing_system7_0/FCLK_CLK0'`,
    `target='axi_gpio_0/s_axi_aclk'`), OR promotes `source` to a top-level external port/interface
    when `make_external=True`. Updates layout, saves `.bd`/`.xpr`, and exports `.tcl`.
    """
    if not source or not source.strip():
        return "STATUS: ERROR - `source` pin or interface path is required (e.g., 'processing_system7_0/FCLK_CLK0')."

    clean_src = source.strip()
    clean_dst = target.strip() if target else ""

    if not make_external and not clean_dst:
        return "STATUS: ERROR - Provide `target` pin/interface to connect, or set `make_external=True`."

    if make_external and clean_dst:
        return "STATUS: ERROR - Ambiguous operation: do not specify `target` when `make_external=True`."

    vivado_bin = shutil.which("vivado")
    if not vivado_bin:
        return "STATUS: ERROR - 'vivado' was not found in PATH."

    project_dir = resolve_llm_path(work_dir)
    if not project_dir.is_dir():
        return f"STATUS: ERROR - Working directory does not exist: {work_dir}"

    ok, xpr_or_err, bd_path = _locate_bd_project(project_dir, bd_name)
    if not ok:
        return str(xpr_or_err)

    xpr_path = Path(xpr_or_err)
    bd_file = Path(bd_path)
    bd_proj_dir = xpr_path.parent
    tcl_export_path = bd_proj_dir / f"{bd_file.stem}.tcl"
    log_path = bd_proj_dir / "bd_connect.log"

    if make_external:
        clean_ext = external_name.strip() if (external_name and external_name.strip()) else ""
        rename_pin_tcl = (
            f'set ext_p [get_bd_ports -quiet -of_objects [get_bd_nets -quiet -of_objects $src_pin]]\n'
            f'if {{[llength $ext_p] == 1}} {{ set_property NAME "{clean_ext}" $ext_p }}\n'
            if clean_ext
            else ""
        )
        rename_intf_tcl = (
            f'set ext_ip [get_bd_intf_ports -quiet -of_objects [get_bd_intf_nets -quiet -of_objects $src_intf]]\n'
            f'if {{[llength $ext_ip] == 1}} {{ set_property NAME "{clean_ext}" $ext_ip }}\n'
            if clean_ext
            else ""
        )
        action_tcl = f"""
set src_pin [get_bd_pins -quiet "{clean_src}"]
set src_intf [get_bd_intf_pins -quiet "{clean_src}"]
if {{[llength $src_pin] == 1}} {{
    make_bd_pins_external $src_pin
    {rename_pin_tcl}
    set final_p [get_bd_ports -quiet -of_objects [get_bd_nets -quiet -of_objects $src_pin]]
    puts "BD_CONNECTED: EXTERNAL_PIN $final_p <- {clean_src}"
}} elseif {{[llength $src_intf] == 1}} {{
    make_bd_intf_pins_external $src_intf
    {rename_intf_tcl}
    set final_ip [get_bd_intf_ports -quiet -of_objects [get_bd_intf_nets -quiet -of_objects $src_intf]]
    puts "BD_CONNECTED: EXTERNAL_INTF $final_ip <- {clean_src}"
}} else {{
    puts "ERROR: Source pin/interface '{clean_src}' not found in Block Design. Call `xilinx_inspect_bd` first."
    close_project
    exit 1
}}
"""

    else:
        action_tcl = f"""
set src_pin [get_bd_pins -quiet "{clean_src}"]
if {{[llength $src_pin] == 0}} {{ set src_pin [get_bd_ports -quiet "{clean_src}"] }}

set dst_pin [get_bd_pins -quiet "{clean_dst}"]
if {{[llength $dst_pin] == 0}} {{ set dst_pin [get_bd_ports -quiet "{clean_dst}"] }}

set src_intf [get_bd_intf_pins -quiet "{clean_src}"]
if {{[llength $src_intf] == 0}} {{ set src_intf [get_bd_intf_ports -quiet "{clean_src}"] }}

set dst_intf [get_bd_intf_pins -quiet "{clean_dst}"]
if {{[llength $dst_intf] == 0}} {{ set dst_intf [get_bd_intf_ports -quiet "{clean_dst}"] }}

if {{[llength $src_pin] == 1 && [llength $dst_pin] == 1}} {{
    connect_bd_net $src_pin $dst_pin
    puts "BD_CONNECTED: NET {clean_src} <-> {clean_dst}"
}} elseif {{[llength $src_intf] == 1 && [llength $dst_intf] == 1}} {{
    connect_bd_intf_net $src_intf $dst_intf
    puts "BD_CONNECTED: INTF_NET {clean_src} <-> {clean_dst}"
}} else {{
    puts "ERROR: Could not match '{clean_src}' and '{clean_dst}' as compatible BD pins or interface pins. Call `xilinx_inspect_bd` to check exact names."
    close_project
    exit 1
}}
"""

    tcl_script = f"""
open_project "{xpr_path}"
open_bd_design "{bd_file}"
{action_tcl}
regenerate_bd_layout
save_bd_design
catch {{write_bd_tcl -force "{tcl_export_path}"}}
close_project
exit 0
"""

    vivado_env = get_vivado_env()
    tcl_path = bd_proj_dir / "run_bd_connect.tcl"
    tcl_path.write_text(tcl_script.strip() + "\n", encoding="utf-8")

    cmd = [vivado_bin, "-mode", "batch", "-nolog", "-nojournal", "-source", str(tcl_path)]
    try:
        res = _run_cmd_pgid(cmd, bd_proj_dir, vivado_env, timeout_seconds, pattern_hint="run_bd_connect.tcl")
        raw_out = (res.stdout or "") + "\n" + (res.stderr or "")
        log_path.write_text(raw_out, encoding="utf-8")

        conn_lines = [line.strip() for line in raw_out.splitlines() if line.strip().startswith("BD_CONNECTED:")]
        _, crit_warnings = _extract_vivado_diagnostics(raw_out, project_dir=project_dir)

        report = [
            f"STATUS: PASS - Block Design connection updated in '{bd_file.stem}'.",
            f"Updated GUI Project: {rel_path(xpr_path, project_dir)} | Exported TCL: {rel_path(tcl_export_path, project_dir)}",
        ]
        if conn_lines:
            report.append("\n".join(conn_lines))
        if crit_warnings:
            report.append("Critical Warnings:\n" + "\n".join(f"  {w}" for w in crit_warnings))
        return "\n".join(report)

    except subprocess.TimeoutExpired:
        return f"STATUS: FAIL - `xilinx_bd_connect` timed out after {timeout_seconds}s."
    except subprocess.CalledProcessError as e:
        err_out = (e.stdout or "") + "\n" + (e.stderr or "")
        log_path.write_text(err_out, encoding="utf-8")
        return _format_vivado_failure("bd_connect", err_out, log_path, base_dir=project_dir)
