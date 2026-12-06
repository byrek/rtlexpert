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


def xilinx_bd_set_property(
    work_dir: str,
    cell_name: str,
    config_dict: str,
    bd_name: str = "",
    timeout_seconds: int = 120,
) -> str:
    """
    BD Edit (Atomic - Vivado `set_property -dict [list CONFIG.PARAM VALUE] [get_bd_cells ...]`):
    Modifies configuration properties (`CONFIG.*`) of an existing IP cell in the Block Design
    (`build/bd_proj/`) without deleting or recreating it, updates GUI layout (`regenerate_bd_layout`),
    saves `.bd`/`.xpr`, and exports `.tcl`.
    """
    if not cell_name or not cell_name.strip():
        return "STATUS: ERROR - `cell_name` is required (e.g., 'clk_wiz_0' or 'axi_gpio_0')."

    if not config_dict or not config_dict.strip():
        return "STATUS: ERROR - `config_dict` is required (e.g., 'CONFIG.CLKOUT1_REQUESTED_OUT_FREQ=148.5')."

    pairs = []
    for item in config_dict.split(","):
        item = item.strip()
        if not item:
            continue
        if "=" not in item:
            return f"STATUS: ERROR - Invalid `config_dict` entry '{item}'. Expected 'CONFIG.PARAM=VALUE'."
        k, v = item.split("=", 1)
        pairs.append(f"{k.strip()} {{{v.strip()}}}")

    if not pairs:
        return "STATUS: ERROR - `config_dict` contained no valid 'CONFIG.PARAM=VALUE' entries."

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
    log_path = bd_proj_dir / "bd_set_property.log"
    clean_cell = cell_name.strip()

    tcl_script = f"""
open_project "{xpr_path}"
open_bd_design "{bd_file}"

set cell_obj [get_bd_cells -quiet "{clean_cell}"]
if {{[llength $cell_obj] != 1}} {{
    puts "ERROR: Exact BD cell '{clean_cell}' not found in Block Design. Call `xilinx_inspect_bd` first."
    close_project
    exit 1
}}

set_property -dict [list {" ".join(pairs)}] $cell_obj
puts "BD_PROP_UPDATED: {clean_cell}"

regenerate_bd_layout
save_bd_design
write_bd_tcl -force "{tcl_export_path}"
close_project
exit 0
"""

    vivado_env = get_vivado_env()
    tcl_path = bd_proj_dir / "run_bd_set_property.tcl"
    tcl_path.write_text(tcl_script.strip() + "\n", encoding="utf-8")

    cmd = [vivado_bin, "-mode", "batch", "-nolog", "-nojournal", "-source", str(tcl_path)]
    try:
        res = _run_cmd_pgid(cmd, bd_proj_dir, vivado_env, timeout_seconds, pattern_hint="run_bd_set_property.tcl")
        raw_out = (res.stdout or "") + "\n" + (res.stderr or "")
        log_path.write_text(raw_out, encoding="utf-8")

        _, crit_warnings = _extract_vivado_diagnostics(raw_out, project_dir=project_dir)
        report = [
            f"STATUS: PASS - Updated properties on '{clean_cell}' in Block Design '{bd_file.stem}'.",
            f"Updated GUI Project: {rel_path(xpr_path, project_dir)} | Exported TCL: {rel_path(tcl_export_path, project_dir)}",
        ]
        if crit_warnings:
            report.append("Critical Warnings:\n" + "\n".join(f"  {w}" for w in crit_warnings))
        report.append("Next Action: Call `xilinx_generate_bd_wrapper` to validate and regenerate the HDL wrapper.")
        return "\n".join(report)

    except subprocess.TimeoutExpired:
        return f"STATUS: FAIL - `xilinx_bd_set_property` timed out after {timeout_seconds}s."
    except subprocess.CalledProcessError as e:
        err_out = (e.stdout or "") + "\n" + (e.stderr or "")
        log_path.write_text(err_out, encoding="utf-8")
        return _format_vivado_failure("bd_set_property", err_out, log_path, base_dir=project_dir)
