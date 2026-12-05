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


def xilinx_bd_delete(
    work_dir: str,
    objects: str,
    bd_name: str = "",
    timeout_seconds: int = 120,
) -> str:
    """
    BD Edit (Atomic - Vivado `delete_bd_objs`): Deletes specified IP cells, nets, interface nets,
    or external ports/interfaces from the Block Design (`build/bd_proj/`), updates GUI layout
    (`regenerate_bd_layout`), saves `.bd`/`.xpr`, and exports `.tcl`.
    """
    if not objects or not objects.strip():
        return "STATUS: ERROR - `objects` is required (e.g., 'axi_gpio_0, user_leds'). Call `xilinx_inspect_bd` first."

    obj_list = [o.strip() for o in objects.split(",") if o.strip()]
    if not obj_list:
        return "STATUS: ERROR - `objects` contained no valid BD object names."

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
    log_path = bd_proj_dir / "bd_delete.log"

    delete_lines = []
    for obj_name in obj_list:
        delete_lines.append(
            f'set target_obj [get_bd_cells -quiet "{obj_name}"]\n'
            f'if {{[llength $target_obj] == 0}} {{ set target_obj [get_bd_nets -quiet "{obj_name}"] }}\n'
            f'if {{[llength $target_obj] == 0}} {{ set target_obj [get_bd_intf_nets -quiet "{obj_name}"] }}\n'
            f'if {{[llength $target_obj] == 0}} {{ set target_obj [get_bd_ports -quiet "{obj_name}"] }}\n'
            f'if {{[llength $target_obj] == 0}} {{ set target_obj [get_bd_intf_ports -quiet "{obj_name}"] }}\n'
            f'if {{[llength $target_obj] == 0}} {{\n'
            f'    puts "ERROR: BD object \'{obj_name}\' not found (checked cells, nets, intf_nets, ports, intf_ports). Call `xilinx_inspect_bd` first."\n'
            f'    close_project\n'
            f'    exit 1\n'
            f'}}\n'
            f'delete_bd_objs $target_obj\n'
            f'puts "BD_DELETED: {obj_name}"'
        )

    tcl_script = f"""
open_project "{xpr_path}"
open_bd_design "{bd_file}"

{chr(10).join(delete_lines)}

regenerate_bd_layout
save_bd_design
write_bd_tcl -force "{tcl_export_path}"
close_project
exit 0
"""

    vivado_env = get_vivado_env()
    tcl_path = bd_proj_dir / "run_bd_delete.tcl"
    tcl_path.write_text(tcl_script.strip() + "\n", encoding="utf-8")

    cmd = [vivado_bin, "-mode", "batch", "-nolog", "-nojournal", "-source", str(tcl_path)]
    try:
        res = _run_cmd_pgid(cmd, bd_proj_dir, vivado_env, timeout_seconds, pattern_hint="run_bd_delete.tcl")
        raw_out = (res.stdout or "") + "\n" + (res.stderr or "")
        log_path.write_text(raw_out, encoding="utf-8")

        del_lines = [line.strip() for line in raw_out.splitlines() if line.strip().startswith("BD_DELETED:")]
        _, crit_warnings = _extract_vivado_diagnostics(raw_out, project_dir=project_dir)

        report = [
            f"STATUS: PASS - Deleted BD object(s) from '{bd_file.stem}'.",
            f"Updated GUI Project: {rel_path(xpr_path, project_dir)} | Exported TCL: {rel_path(tcl_export_path, project_dir)}",
        ]
        if del_lines:
            report.append("\n".join(del_lines))
        if crit_warnings:
            report.append("Critical Warnings:\n" + "\n".join(f"  {w}" for w in crit_warnings))
        return "\n".join(report)

    except subprocess.TimeoutExpired:
        return f"STATUS: FAIL - `xilinx_bd_delete` timed out after {timeout_seconds}s."
    except subprocess.CalledProcessError as e:
        err_out = (e.stdout or "") + "\n" + (e.stderr or "")
        log_path.write_text(err_out, encoding="utf-8")
        return _format_vivado_failure("bd_delete", err_out, log_path, base_dir=project_dir)
