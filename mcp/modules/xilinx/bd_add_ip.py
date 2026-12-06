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


def xilinx_bd_add_ip(
    work_dir: str,
    cell_name: str,
    ip_vlnv: str = "",
    module_name: str = "",
    rtl_files: str = "",
    config_dict: str = "",
    run_automation: bool = False,
    automation_rule: str = "",
    automation_options: str = "",
    bd_name: str = "",
    timeout_seconds: int = 180,
) -> str:
    """
    BD Step 2 (Atomic - Vivado `create_bd_cell` + `apply_bd_automation` + `regenerate_bd_layout`):
    Adds a Xilinx IP core (by exact `ip_vlnv`, e.g. 'xilinx.com:ip:processing_system7:5.5')
    OR an RTL module (`module_name` + `rtl_files`) into the Block Design, optionally applies
    official `apply_bd_automation` (pulling board presets from `preset.xml`), updates layout,
    saves `.bd`/`.xpr` for Vivado GUI viewing, and lists all pins of the added cell.
    """
    if not cell_name or not cell_name.strip():
        return "STATUS: ERROR - `cell_name` is required (e.g., 'processing_system7_0' or 'axi_gpio_0')."

    has_ip = bool(ip_vlnv and ip_vlnv.strip())
    has_mod = bool(module_name and module_name.strip())
    if has_ip == has_mod:
        return (
            "STATUS: ERROR - Specify exactly one of `ip_vlnv` (for Xilinx IP, e.g. 'xilinx.com:ip:axi_gpio:2.0') "
            "or `module_name` (for custom RTL module reference)."
        )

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
    log_path = bd_proj_dir / "bd_add_ip.log"
    clean_cell = cell_name.strip()

    if has_ip:
        create_tcl = f'create_bd_cell -type ip -vlnv "{ip_vlnv.strip()}" "{clean_cell}"'
    else:
        add_files_lines = []
        if rtl_files and rtl_files.strip():
            for rf in rtl_files.split(","):
                rf = rf.strip()
                if not rf:
                    continue
                resolved_rf = (
                    resolve_llm_path(str(project_dir / rf))
                    if not Path(rf).is_absolute()
                    else resolve_llm_path(rf)
                )
                if not resolved_rf.is_file():
                    return f"STATUS: ERROR - RTL source file not found: {rf}"
                add_files_lines.append(f'add_files -norecurse "{resolved_rf}"')
        add_files_lines.append("update_compile_order -fileset sources_1")
        add_files_lines.append(f'create_bd_cell -type module -reference "{module_name.strip()}" "{clean_cell}"')
        create_tcl = "\n".join(add_files_lines)

    config_tcl = ""
    if config_dict and config_dict.strip():
        pairs = []
        for item in config_dict.split(","):
            item = item.strip()
            if not item:
                continue
            if "=" not in item:
                return f"STATUS: ERROR - Invalid `config_dict` entry '{item}'. Expected 'CONFIG.PARAM=VALUE'."
            k, v = item.split("=", 1)
            pairs.append(f"{k.strip()} {{{v.strip()}}}")
        if pairs:
            config_tcl = f'set_property -dict [list {" ".join(pairs)}] [get_bd_cells "{clean_cell}"]'

    auto_tcl = ""
    if run_automation:
        if not automation_rule or not automation_rule.strip():
            return (
                "STATUS: ERROR - `automation_rule` is required when `run_automation=True` "
                "(e.g., 'xilinx.com:bd_rule:processing_system7' or 'xilinx.com:bd_rule:axi4')."
            )
        opts = f"-config {{{automation_options.strip()}}}" if automation_options and automation_options.strip() else ""
        auto_tcl = (
            f'apply_bd_automation -rule "{automation_rule.strip()}" {opts} '
            f'[get_bd_cells "{clean_cell}"]'
        )

    tcl_script = f"""
open_project "{xpr_path}"
open_bd_design "{bd_file}"

if {{[llength [get_bd_cells -quiet "{clean_cell}"]] > 0}} {{
    puts "ERROR: Cell '{clean_cell}' already exists in Block Design."
    close_project
    exit 1
}}

{create_tcl}
{config_tcl}
{auto_tcl}

regenerate_bd_layout
save_bd_design
catch {{write_bd_tcl -force "{tcl_export_path}"}}

set cell_obj [get_bd_cells "{clean_cell}"]
puts "ADDED_CELL: {clean_cell}"
foreach ip [get_bd_intf_pins -quiet -of_objects $cell_obj] {{
    puts "  INTF_PIN: {clean_cell}/[get_property NAME $ip] (MODE=[get_property MODE $ip])"
}}
foreach p [get_bd_pins -quiet -of_objects $cell_obj] {{
    if {{[llength [get_bd_intf_pins -quiet -of_objects $p]] > 0}} {{ continue }}
    puts "  PIN: {clean_cell}/[get_property NAME $p] (DIR=[get_property DIR $p], TYPE=[get_property TYPE $p])"
}}


close_project
exit 0
"""


    vivado_env = get_vivado_env()
    tcl_path = bd_proj_dir / "run_bd_add_ip.tcl"
    tcl_path.write_text(tcl_script.strip() + "\n", encoding="utf-8")

    cmd = [vivado_bin, "-mode", "batch", "-nolog", "-nojournal", "-source", str(tcl_path)]
    try:
        res = _run_cmd_pgid(cmd, bd_proj_dir, vivado_env, timeout_seconds, pattern_hint="run_bd_add_ip.tcl")
        raw_out = (res.stdout or "") + "\n" + (res.stderr or "")
        log_path.write_text(raw_out, encoding="utf-8")

        pin_lines = [
            line.rstrip()
            for line in raw_out.splitlines()
            if line.strip().startswith(("ADDED_CELL:", "INTF_PIN:", "PIN:"))
        ]
        _, crit_warnings = _extract_vivado_diagnostics(raw_out, project_dir=project_dir)

        report = [
            f"STATUS: PASS - Added cell '{clean_cell}' to Block Design '{bd_file.stem}'.",
            f"Updated GUI Project: {rel_path(xpr_path, project_dir)} | Exported TCL: {rel_path(tcl_export_path, project_dir)}",
        ]
        if pin_lines:
            report.append("Available Pins & Interfaces:\n" + "\n".join(pin_lines))
        if crit_warnings:
            report.append("Critical Warnings:\n" + "\n".join(f"  {w}" for w in crit_warnings))
        return "\n".join(report)

    except subprocess.TimeoutExpired:
        return f"STATUS: FAIL - `xilinx_bd_add_ip` timed out after {timeout_seconds}s."
    except subprocess.CalledProcessError as e:
        err_out = (e.stdout or "") + "\n" + (e.stderr or "")
        log_path.write_text(err_out, encoding="utf-8")
        return _format_vivado_failure("bd_add_ip", err_out, log_path, base_dir=project_dir)
