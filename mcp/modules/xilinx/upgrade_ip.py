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


def xilinx_upgrade_ip(
    work_dir: str = ".",
    ip_names: str = "",
    bd_name: str = "",
    timeout_seconds: int = 240,
) -> str:
    """
    (Atomic - Vivado `upgrade_ip` + `save_bd_design` + `write_bd_tcl`): Upgrades locked or
    out-of-date IP cores in the Block Design (`build/bd_proj/`) to match the active Vivado
    version and `ip_repo_paths`. Only call this AFTER `xilinx_report_ip_status` and explicit
    user confirmation.
    """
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
    log_path = bd_proj_dir / "upgrade_ip.log"

    if ip_names and ip_names.strip():
        targets = [n.strip() for n in ip_names.split(",") if n.strip()]
        target_tcl = f'set target_ips [get_ips -quiet [list {" ".join(targets)}]]'
    else:
        target_tcl = "set target_ips [get_ips -quiet]"

    tcl_script = f"""
open_project "{xpr_path}"
update_ip_catalog -rebuild -quiet
open_bd_design "{bd_file}"

{target_tcl}
if {{[llength $target_ips] == 0}} {{
    puts "ERROR: No matching IP cores found to upgrade."
    close_project
    exit 1
}}

set upgraded_count 0
foreach ip $target_ips {{
    set locked [get_property IS_LOCKED $ip]
    set upg [get_property UPGRADE_VERSIONS $ip]
    if {{$locked || $upg ne ""}} {{
        upgrade_ip -vlnv [get_property IPDEF $ip] $ip
        puts "IP_UPGRADED: $ip ([get_property IPDEF $ip])"
        incr upgraded_count
    }} else {{
        puts "IP_ALREADY_CURRENT: $ip"
    }}
}}
puts "IP_UPGRADED_TOTAL: $upgraded_count"

regenerate_bd_layout
save_bd_design
write_bd_tcl -force "{tcl_export_path}"
close_project
exit 0
"""

    vivado_env = get_vivado_env()
    tcl_path = bd_proj_dir / "run_upgrade_ip.tcl"
    tcl_path.write_text(tcl_script.strip() + "\n", encoding="utf-8")

    cmd = [vivado_bin, "-mode", "batch", "-nolog", "-nojournal", "-source", str(tcl_path)]
    try:
        res = _run_cmd_pgid(cmd, bd_proj_dir, vivado_env, timeout_seconds, pattern_hint="run_upgrade_ip.tcl")
        raw_out = (res.stdout or "") + "\n" + (res.stderr or "")
        log_path.write_text(raw_out, encoding="utf-8")

        status_lines = [
            line.strip()
            for line in raw_out.splitlines()
            if line.strip().startswith(("IP_UPGRADED:", "IP_ALREADY_CURRENT:", "IP_UPGRADED_TOTAL:"))
        ]
        _, crit_warnings = _extract_vivado_diagnostics(raw_out, project_dir=project_dir)

        report = [
            f"STATUS: PASS - IP upgrade completed for Block Design '{bd_file.stem}'.",
            f"Updated GUI Project: {rel_path(xpr_path, project_dir)} | Exported TCL: {rel_path(tcl_export_path, project_dir)}",
        ]
        if status_lines:
            report.append("Upgrade Details:\n" + "\n".join(f"  {l}" for l in status_lines))
        if crit_warnings:
            report.append("Critical Warnings:\n" + "\n".join(f"  {w}" for w in crit_warnings))
        report.append("Next Action: Call `xilinx_inspect_bd` or `xilinx_generate_bd_wrapper` to validate and generate the HDL wrapper.")
        return "\n".join(report)

    except subprocess.TimeoutExpired:
        return f"STATUS: FAIL - `xilinx_upgrade_ip` timed out after {timeout_seconds}s."
    except subprocess.CalledProcessError as e:
        err_out = (e.stdout or "") + "\n" + (e.stderr or "")
        log_path.write_text(err_out, encoding="utf-8")
        return _format_vivado_failure("upgrade_ip", err_out, log_path, base_dir=project_dir)
