import re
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


def xilinx_report_power(
    work_dir: str = ".",
    dcp_filename: str = "build/post_route.dcp",
    timeout_seconds: int = 180,
) -> str:
    """
    (Atomic 1:1 - Vivado `report_power`): Opens a `.dcp` checkpoint (`build/post_route.dcp`
    or `build/post_synth.dcp`), runs vectorless power & thermal estimation (`report_power`),
    writes `build/power.rpt`, and extracts Total On-Chip Power (W), Dynamic/Static Power,
    Junction Temperature (C), Thermal Margin, and Confidence Level for CI/CD thermal checks.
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
    power_rpt = build_dir / "power.rpt"
    log_path = build_dir / "report_power.log"

    tcl_script = f"""
open_checkpoint "{in_dcp}"
report_power -file "{power_rpt}"
exit 0
"""

    vivado_env = get_vivado_env()
    tcl_path = build_dir / "run_report_power.tcl"
    tcl_path.write_text(tcl_script.strip() + "\n", encoding="utf-8")

    cmd = [vivado_bin, "-mode", "batch", "-nolog", "-nojournal", "-source", str(tcl_path)]
    try:
        res = _run_cmd_pgid(cmd, build_dir, vivado_env, timeout_seconds, pattern_hint="run_report_power.tcl")
        raw_out = (res.stdout or "") + "\n" + (res.stderr or "")
        log_path.write_text(raw_out, encoding="utf-8")

        if not power_rpt.is_file():
            return _format_vivado_failure("report_power", raw_out, log_path, base_dir=project_dir)

        pwr_text = power_rpt.read_text(encoding="utf-8", errors="ignore")
        metrics: list[str] = []
        for label in (
            "Total On-Chip Power (W)",
            "Dynamic (W)",
            "Device Static (W)",
            "Junction Temperature (C)",
            "Thermal Margin",
            "Effective TJA (C/W)",
            "Confidence Level",
        ):

            m = re.search(rf"\|\s*{re.escape(label)}\s*\|\s*([^|\n]+)\|", pwr_text)
            if m:
                metrics.append(f"  - {label}: {m.group(1).strip()}")

        report = [
            f"STATUS: PASS - Power & thermal estimation completed on '{rel_path(in_dcp, project_dir)}'.",
            f"Full Report: {rel_path(power_rpt, project_dir)}",
        ]
        if metrics:
            report.append("Power & Thermal Summary:\n" + "\n".join(metrics))
        else:
            report.append(f"Summary table could not be parsed; inspect {rel_path(power_rpt, project_dir)}.")

        return "\n".join(report)

    except subprocess.TimeoutExpired:
        return f"STATUS: FAIL - `xilinx_report_power` timed out after {timeout_seconds}s."
    except subprocess.CalledProcessError as e:
        err_out = (e.stdout or "") + "\n" + (e.stderr or "")
        log_path.write_text(err_out, encoding="utf-8")
        return _format_vivado_failure("report_power", err_out, log_path, base_dir=project_dir)
