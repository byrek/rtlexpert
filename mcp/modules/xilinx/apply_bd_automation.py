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


def xilinx_apply_bd_automation(
    work_dir: str,
    rule: str,
    target_objects: str,
    config: str = "",
    bd_name: str = "",
    timeout_seconds: int = 180,
) -> str:
    """
    BD Automation (Atomic 1:1 - Vivado `apply_bd_automation`):
    Runs official Vivado Block Design connection automation (e.g., `xilinx.com:bd_rule:axi4`,
    `xilinx.com:bd_rule:processing_system7`, `xilinx.com:bd_rule:clkrst`, `xilinx.com:bd_rule:board`)
    on one or more BD interface pins, pins, or cells (`target_objects`), automatically inserting
    AXI Interconnect / SmartConnect protocol converters, clock nets, and resets, then updates
    schematic layout (`regenerate_bd_layout`) and saves `.bd`/`.xpr` + `.tcl`.
    """
    if not rule or not rule.strip():
        return (
            "STATUS: ERROR - `rule` is required (e.g., 'xilinx.com:bd_rule:axi4', "
            "'xilinx.com:bd_rule:processing_system7', 'xilinx.com:bd_rule:clkrst')."
        )

    if not target_objects or not target_objects.strip():
        return (
            "STATUS: ERROR - `target_objects` is required (comma-separated BD interface pins, pins, "
            "or cell names from `xilinx_inspect_bd`, e.g. 'VDMA/S_AXI_LITE, VTC/ctrl, clk_wiz_0/s_axi_lite')."
        )

    targets = [t.strip() for t in target_objects.split(",") if t.strip()]
    if not targets:
        return "STATUS: ERROR - `target_objects` contained no valid BD object names."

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
    log_path = bd_proj_dir / "apply_bd_automation.log"

    clean_rule = rule.strip()
    cfg_arg = f"-config {{{config.strip()}}}" if (config and config.strip()) else ""

    auto_lines = []
    for obj_name in targets:
        auto_lines.append(
            f'set obj [get_bd_intf_pins -quiet "{obj_name}"]\n'
            f'if {{[llength $obj] == 0}} {{ set obj [get_bd_pins -quiet "{obj_name}"] }}\n'
            f'if {{[llength $obj] == 0}} {{ set obj [get_bd_cells -quiet "{obj_name}"] }}\n'
            f'if {{[llength $obj] != 1}} {{\n'
            f'    puts "ERROR: Exact BD object \'{obj_name}\' not found (checked intf_pins, pins, cells). Call `xilinx_inspect_bd` first."\n'
            f'    close_project\n'
            f'    exit 1\n'
            f'}}\n'
            f'apply_bd_automation -rule "{clean_rule}" {cfg_arg} $obj\n'
            f'puts "AUTOMATION_APPLIED: {clean_rule} -> {obj_name}"'
        )

    tcl_script = f"""
open_project "{xpr_path}"
open_bd_design "{bd_file}"

{chr(10).join(auto_lines)}

regenerate_bd_layout
save_bd_design
catch {{write_bd_tcl -force "{tcl_export_path}"}}
close_project
exit 0
"""

    vivado_env = get_vivado_env()
    tcl_path = bd_proj_dir / "run_apply_bd_automation.tcl"
    tcl_path.write_text(tcl_script.strip() + "\n", encoding="utf-8")

    cmd = [vivado_bin, "-mode", "batch", "-nolog", "-nojournal", "-source", str(tcl_path)]
    try:
        res = _run_cmd_pgid(cmd, bd_proj_dir, vivado_env, timeout_seconds, pattern_hint="run_apply_bd_automation.tcl")
        raw_out = (res.stdout or "") + "\n" + (res.stderr or "")
        log_path.write_text(raw_out, encoding="utf-8")

        applied_lines = [line.strip() for line in raw_out.splitlines() if line.strip().startswith("AUTOMATION_APPLIED:")]
        _, crit_warnings = _extract_vivado_diagnostics(raw_out, project_dir=project_dir)

        report = [
            f"STATUS: PASS - Applied BD automation '{clean_rule}' in '{bd_file.stem}'.",
            f"Updated GUI Project: {rel_path(xpr_path, project_dir)} | Exported TCL: {rel_path(tcl_export_path, project_dir)}",
        ]
        if applied_lines:
            report.append("\n".join(applied_lines))
        if crit_warnings:
            report.append("Critical Warnings:\n" + "\n".join(f"  {w}" for w in crit_warnings))
        report.append("Next Action: Call `xilinx_inspect_bd` to verify generated interconnects/clocks or `xilinx_generate_bd_wrapper` to validate and generate the HDL wrapper.")
        return "\n".join(report)

    except subprocess.TimeoutExpired:
        return f"STATUS: FAIL - `xilinx_apply_bd_automation` timed out after {timeout_seconds}s."
    except subprocess.CalledProcessError as e:
        err_out = (e.stdout or "") + "\n" + (e.stderr or "")
        log_path.write_text(err_out, encoding="utf-8")
        return _format_vivado_failure("apply_bd_automation", err_out, log_path, base_dir=project_dir)
