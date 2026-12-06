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


def xilinx_bd_disconnect(
    work_dir: str,
    pins: str,
    bd_name: str = "",
    timeout_seconds: int = 120,
) -> str:
    """
    BD Edit (Atomic 1:1 - Vivado `disconnect_bd_net` / `disconnect_bd_intf_net`):
    Disconnects one or more Block Design pins or interface pins (`pins`) from their
    currently attached nets without deleting the nets themselves or other branches,
    updates GUI schematic layout (`regenerate_bd_layout`), and saves `.bd`/`.xpr` + `.tcl`.
    """
    if not pins or not pins.strip():
        return (
            "STATUS: ERROR - `pins` is required (comma-separated BD pin or interface pin names "
            "from `xilinx_inspect_bd`, e.g., 'VIDEO2RGB/aresetn' or 'VDMA/S_AXI_LITE')."
        )

    pin_list = [p.strip() for p in pins.split(",") if p.strip()]
    if not pin_list:
        return "STATUS: ERROR - `pins` contained no valid BD pin names."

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
    log_path = bd_proj_dir / "bd_disconnect.log"

    disc_blocks = []
    for target in pin_list:
        disc_blocks.append(
            f'set p_obj [get_bd_pins -quiet "{target}"]\n'
            f'set ip_obj [get_bd_intf_pins -quiet "{target}"]\n'
            f'if {{[llength $p_obj] == 1}} {{\n'
            f'    set net_obj [get_bd_nets -quiet -of_objects $p_obj]\n'
            f'    if {{[llength $net_obj] == 0}} {{\n'
            f'        puts "BD_ALREADY_UNCONNECTED: {target}"\n'
            f'    }} else {{\n'
            f'        disconnect_bd_net $net_obj $p_obj\n'
            f'        puts "BD_DISCONNECTED_PIN: {target} (from $net_obj)"\n'
            f'    }}\n'
            f'}} elseif {{[llength $ip_obj] == 1}} {{\n'
            f'    set inet_obj [get_bd_intf_nets -quiet -of_objects $ip_obj]\n'
            f'    if {{[llength $inet_obj] == 0}} {{\n'
            f'        puts "BD_ALREADY_UNCONNECTED: {target}"\n'
            f'    }} else {{\n'
            f'        disconnect_bd_intf_net $inet_obj $ip_obj\n'
            f'        puts "BD_DISCONNECTED_INTF: {target} (from $inet_obj)"\n'
            f'    }}\n'
            f'}} else {{\n'
            f'    puts "ERROR: Exact BD pin or interface pin \'{target}\' not found. Call `xilinx_inspect_bd` first."\n'
            f'    close_project\n'
            f'    exit 1\n'
            f'}}'
        )

    tcl_script = f"""
open_project "{xpr_path}"
open_bd_design "{bd_file}"

{chr(10).join(disc_blocks)}

regenerate_bd_layout
save_bd_design
catch {{write_bd_tcl -force "{tcl_export_path}"}}
close_project
exit 0
"""

    vivado_env = get_vivado_env()
    tcl_path = bd_proj_dir / "run_bd_disconnect.tcl"
    tcl_path.write_text(tcl_script.strip() + "\n", encoding="utf-8")

    cmd = [vivado_bin, "-mode", "batch", "-nolog", "-nojournal", "-source", str(tcl_path)]
    try:
        res = _run_cmd_pgid(cmd, bd_proj_dir, vivado_env, timeout_seconds, pattern_hint="run_bd_disconnect.tcl")
        raw_out = (res.stdout or "") + "\n" + (res.stderr or "")
        log_path.write_text(raw_out, encoding="utf-8")

        status_lines = [
            line.strip()
            for line in raw_out.splitlines()
            if line.strip().startswith(("BD_DISCONNECTED_", "BD_ALREADY_UNCONNECTED:"))
        ]
        _, crit_warnings = _extract_vivado_diagnostics(raw_out, project_dir=project_dir)

        report = [
            f"STATUS: PASS - Disconnected requested BD pin(s) in '{bd_file.stem}'.",
            f"Updated GUI Project: {rel_path(xpr_path, project_dir)} | Exported TCL: {rel_path(tcl_export_path, project_dir)}",
        ]
        if status_lines:
            report.append("\n".join(status_lines))
        if crit_warnings:
            report.append("Critical Warnings:\n" + "\n".join(f"  {w}" for w in crit_warnings))
        report.append("Next Action: Call `xilinx_bd_connect` to attach the new source net or `xilinx_generate_bd_wrapper` to validate.")
        return "\n".join(report)

    except subprocess.TimeoutExpired:
        return f"STATUS: FAIL - `xilinx_bd_disconnect` timed out after {timeout_seconds}s."
    except subprocess.CalledProcessError as e:
        err_out = (e.stdout or "") + "\n" + (e.stderr or "")
        log_path.write_text(err_out, encoding="utf-8")
        return _format_vivado_failure("bd_disconnect", err_out, log_path, base_dir=project_dir)
