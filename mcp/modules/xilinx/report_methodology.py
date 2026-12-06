import shutil
import subprocess
from pathlib import Path

from .common import (
    _format_vivado_failure,
    _run_cmd_pgid,
    get_vivado_env,
    rel_path,
    resolve_llm_path,
)
from .report_drc import _parse_drc_summary


def xilinx_report_methodology(
    work_dir: str = ".",
    dcp_filename: str = "build/post_route.dcp",
    check_cdc: bool = True,
    timeout_seconds: int = 180,
) -> str:
    """
    (Atomic 1:1 - Vivado `report_methodology` + `report_cdc`): Opens a `.dcp` checkpoint,
    runs UltraFast Design Methodology checks (`report_methodology`) and structural CDC checks
    (`report_cdc`), writes `build/methodology.rpt` and `build/cdc.rpt`, and returns structured
    rule violation summaries for CI/CD quality gates.
    """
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
        return f"STATUS: ERROR - Checkpoint not found: {dcp_filename}. Run synthesis or implementation first."

    build_dir = project_dir / "build"
    build_dir.mkdir(parents=True, exist_ok=True)
    meth_rpt = build_dir / "methodology.rpt"
    cdc_rpt = build_dir / "cdc.rpt"
    log_path = build_dir / "report_methodology.log"

    cdc_tcl = f'report_cdc -details -file "{cdc_rpt}"' if check_cdc else ""
    tcl_script = f"""
open_checkpoint "{in_dcp}"
report_methodology -file "{meth_rpt}"
{cdc_tcl}
exit 0
"""

    vivado_env = get_vivado_env()
    tcl_path = build_dir / "run_report_methodology.tcl"
    tcl_path.write_text(tcl_script.strip() + "\n", encoding="utf-8")

    cmd = [vivado_bin, "-mode", "batch", "-nolog", "-nojournal", "-source", str(tcl_path)]
    try:
        res = _run_cmd_pgid(cmd, build_dir, vivado_env, timeout_seconds, pattern_hint="run_report_methodology.tcl")
        raw_out = (res.stdout or "") + "\n" + (res.stderr or "")
        log_path.write_text(raw_out, encoding="utf-8")

        if not meth_rpt.is_file():
            return _format_vivado_failure("report_methodology", raw_out, log_path, base_dir=project_dir)

        meth_text = meth_rpt.read_text(encoding="utf-8", errors="ignore")
        meth_items = _parse_drc_summary(meth_text)

        cdc_items: list[str] = []
        if check_cdc and cdc_rpt.is_file():
            cdc_text = cdc_rpt.read_text(encoding="utf-8", errors="ignore")
            cdc_items = _parse_drc_summary(cdc_text)

        report = [
            f"STATUS: PASS - Methodology & CDC analysis completed on '{rel_path(in_dcp, project_dir)}'.",
            f"Full Reports: {rel_path(meth_rpt, project_dir)}"
            + (f", {rel_path(cdc_rpt, project_dir)}" if check_cdc and cdc_rpt.is_file() else ""),
            f"METHODOLOGY_VIOLATION_GROUPS: {len(meth_items)}",
        ]
        if meth_items:
            report.extend(meth_items)
        else:
            report.append("  - 0 Methodology violations found.")

        if check_cdc:
            report.append(f"CDC_VIOLATION_GROUPS: {len(cdc_items)}")
            if cdc_items:
                report.extend(cdc_items)
            else:
                report.append("  - 0 structural CDC violations found.")

        return "\n".join(report)

    except subprocess.TimeoutExpired:
        return f"STATUS: FAIL - `xilinx_report_methodology` timed out after {timeout_seconds}s."
    except subprocess.CalledProcessError as e:
        err_out = (e.stdout or "") + "\n" + (e.stderr or "")
        log_path.write_text(err_out, encoding="utf-8")
        return _format_vivado_failure("report_methodology", err_out, log_path, base_dir=project_dir)
