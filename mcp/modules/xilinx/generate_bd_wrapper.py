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


def xilinx_generate_bd_wrapper(
    work_dir: str = ".",
    bd_name: str = "",
    assign_addresses: bool = True,
    copy_wrapper_to_workdir: bool = True,
    timeout_seconds: int = 300,
) -> str:
    """
    BD Step 4 (Atomic - Vivado `assign_bd_address` + `validate_bd_design` + `generate_target all` + `make_wrapper -top`):
    Validates the Block Design, assigns AXI memory addresses (if `assign_addresses=True`),
    generates all IP synthesis/simulation targets, creates `<bd_name>_wrapper.v`, and copies it
    into `work_dir` so `xilinx_synth_design` can synthesize it alongside custom RTL modules.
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
    log_path = bd_proj_dir / "generate_bd_wrapper.log"

    addr_tcl = "assign_bd_address -quiet" if assign_addresses else ""

    tcl_script = f"""
open_project "{xpr_path}"
open_bd_design "{bd_file}"

{addr_tcl}
validate_bd_design
regenerate_bd_layout
save_bd_design
write_bd_tcl -force "{tcl_export_path}"

generate_target all [get_files "{bd_file}"]
set wrapper_path [make_wrapper -files [get_files "{bd_file}"] -top]
puts "BD_WRAPPER_PATH: $wrapper_path"

set segs [get_bd_addr_segs -quiet -hierarchical]
foreach s $segs {{
    set offset ""
    set range ""
    catch {{set offset [get_property OFFSET $s]}}
    catch {{set range [get_property RANGE $s]}}
    if {{$offset ne ""}} {{
        puts "BD_ADDR_MAP: $s | OFFSET=$offset | RANGE=$range"
    }}
}}

close_project
exit 0
"""

    vivado_env = get_vivado_env()
    tcl_path = bd_proj_dir / "run_generate_bd_wrapper.tcl"
    tcl_path.write_text(tcl_script.strip() + "\n", encoding="utf-8")

    cmd = [vivado_bin, "-mode", "batch", "-nolog", "-nojournal", "-source", str(tcl_path)]
    try:
        res = _run_cmd_pgid(cmd, bd_proj_dir, vivado_env, timeout_seconds, pattern_hint="run_generate_bd_wrapper.tcl")
        raw_out = (res.stdout or "") + "\n" + (res.stderr or "")
        log_path.write_text(raw_out, encoding="utf-8")

        wrapper_src = None
        addr_lines = []
        for line in raw_out.splitlines():
            s = line.strip()
            if s.startswith("BD_WRAPPER_PATH:"):
                cand = Path(s.split(":", 1)[1].strip())
                if cand.is_file():
                    wrapper_src = cand
            elif s.startswith("BD_ADDR_MAP:"):
                addr_lines.append("  " + s)
        if wrapper_src is None:
            err_msg = _format_vivado_failure("generate_bd_wrapper", raw_out, log_path, base_dir=project_dir)
            if "BD 5-336" in raw_out or "is locked" in raw_out:
                err_msg += (
                    "\nACTION REQUIRED: The Block Design is locked (e.g., from an older Vivado version or missing `ip_repo_paths`). "
                    "Do NOT call `xilinx_reset_run`. Call `xilinx_report_ip_status` and then `xilinx_upgrade_ip` (with user approval) first."
                )
            return err_msg


        final_wrapper_path = wrapper_src
        if copy_wrapper_to_workdir:
            dest_wrapper = project_dir / wrapper_src.name
            shutil.copy2(wrapper_src, dest_wrapper)
            final_wrapper_path = dest_wrapper

        _, crit_warnings = _extract_vivado_diagnostics(raw_out, project_dir=project_dir)
        report = [
            f"STATUS: PASS - Block Design '{bd_file.stem}' validated and HDL wrapper generated.",
            f"Top Wrapper HDL: {rel_path(final_wrapper_path, project_dir)} (top_module='{final_wrapper_path.stem}')",
            f"Vivado GUI Project: {rel_path(xpr_path, project_dir)} | Exported TCL: {rel_path(tcl_export_path, project_dir)}",
        ]
        if addr_lines:
            report.append("AXI Address Map:\n" + "\n".join(addr_lines))
        if crit_warnings:
            report.append("Critical Warnings:\n" + "\n".join(f"  {w}" for w in crit_warnings))
        report.append(
            f"Next Action: Run `xilinx_inspect_project` or `xilinx_synth_design` with `top_module=\"{final_wrapper_path.stem}\"` "
            "(and `export_xsa=True` in `xilinx_write_bitstream` if Zynq PS7 is present)."
        )
        return "\n".join(report)

    except subprocess.TimeoutExpired:
        return f"STATUS: FAIL - `xilinx_generate_bd_wrapper` timed out after {timeout_seconds}s."
    except subprocess.CalledProcessError as e:
        err_out = (e.stdout or "") + "\n" + (e.stderr or "")
        log_path.write_text(err_out, encoding="utf-8")
        return _format_vivado_failure("generate_bd_wrapper", err_out, log_path, base_dir=project_dir)
