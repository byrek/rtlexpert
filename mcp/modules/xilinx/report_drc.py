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


def _parse_drc_summary(drc_text: str) -> list[str]:
    """Extracts the DRC Ruledeck summary table (Rule | Severity | Violations) from report_drc."""
    lines = drc_text.splitlines()
    findings: list[str] = []
    in_table = False
    for line in lines:
        s = line.strip()
        if s.startswith("| Rule") and "Severity" in s and "Violations" in s:
            in_table = True
            continue
        if in_table:
            if s.startswith("+---"):
                if findings:
                    break
                continue
            if s.startswith("|"):
                parts = [p.strip() for p in s.strip("|").split("|")]
                if len(parts) >= 3 and parts[0] and parts[0] != "Rule":
                    rule_id, sev, count = parts[0], parts[1], parts[2]
                    findings.append(f"  - [{rule_id}] ({sev}): {count} violation(s)")
    return findings


def _parse_unconstrained_ports(io_text: str) -> list[str]:
    """Extracts top-level ports missing PACKAGE_PIN or IOSTANDARD from report_io."""
    unconstrained: list[str] = []
    for line in io_text.splitlines():
        s = line.strip()
        if not s.startswith("|") or s.startswith("| Pin Number"):
            continue
        parts = [p.strip() for p in s.strip("|").split("|")]
        if len(parts) >= 6:
            pin_num, pin_name, dir_col, io_std = parts[0], parts[1], parts[3], parts[5]
            if pin_name and pin_name != "Pin Name":
                if not pin_num or pin_num == "unplaced" or not io_std or io_std == "default":
                    unconstrained.append(f"  - {pin_name} (DIR={dir_col}, PIN='{pin_num or 'UNPLACED'}', IOSTANDARD='{io_std or 'UNSET'}')")
    return unconstrained


def xilinx_report_drc(
    work_dir: str = ".",
    dcp_filename: str = "build/post_route.dcp",
    check_io: bool = True,
    timeout_seconds: int = 180,
) -> str:
    """
    (Atomic 1:1 - Vivado `report_drc` + `report_io`): Opens a `.dcp` checkpoint
    (`build/post_route.dcp` or `build/post_synth.dcp`), runs full Design Rule Checks (`report_drc`)
    and I/O pinout checks (`report_io`), writes `build/drc.rpt` and `build/io.rpt`, and returns
    structured DRC violation counts and unconstrained I/O ports for CI/CD gate evaluation.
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
    drc_rpt = build_dir / "drc.rpt"
    io_rpt = build_dir / "io.rpt"
    log_path = build_dir / "report_drc.log"

    io_tcl = f'report_io -file "{io_rpt}"' if check_io else ""
    tcl_script = f"""
open_checkpoint "{in_dcp}"
report_drc -file "{drc_rpt}"
{io_tcl}
exit 0
"""

    vivado_env = get_vivado_env()
    tcl_path = build_dir / "run_report_drc.tcl"
    tcl_path.write_text(tcl_script.strip() + "\n", encoding="utf-8")

    cmd = [vivado_bin, "-mode", "batch", "-nolog", "-nojournal", "-source", str(tcl_path)]
    try:
        res = _run_cmd_pgid(cmd, build_dir, vivado_env, timeout_seconds, pattern_hint="run_report_drc.tcl")
        raw_out = (res.stdout or "") + "\n" + (res.stderr or "")
        log_path.write_text(raw_out, encoding="utf-8")

        if not drc_rpt.is_file():
            return _format_vivado_failure("report_drc", raw_out, log_path, base_dir=project_dir)

        drc_text = drc_rpt.read_text(encoding="utf-8", errors="ignore")
        drc_items = _parse_drc_summary(drc_text)

        unconstrained: list[str] = []
        if check_io and io_rpt.is_file():
            io_text = io_rpt.read_text(encoding="utf-8", errors="ignore")
            unconstrained = _parse_unconstrained_ports(io_text)

        report = [
            f"STATUS: PASS - DRC & I/O inspection completed on '{rel_path(in_dcp, project_dir)}'.",
            f"Full Reports: {rel_path(drc_rpt, project_dir)}"
            + (f", {rel_path(io_rpt, project_dir)}" if check_io and io_rpt.is_file() else ""),
            f"DRC_VIOLATION_GROUPS: {len(drc_items)}",
        ]
        if drc_items:
            report.extend(drc_items)
        else:
            report.append("  - 0 DRC violations found.")

        if check_io:
            report.append(f"UNCONSTRAINED_PORTS_COUNT: {len(unconstrained)}")
            if unconstrained:
                report.extend(unconstrained[:40])
                if len(unconstrained) > 40:
                    report.append(f"  ... ({len(unconstrained) - 40} more unconstrained ports; see {rel_path(io_rpt, project_dir)})")

        return "\n".join(report)

    except subprocess.TimeoutExpired:
        return f"STATUS: FAIL - `xilinx_report_drc` timed out after {timeout_seconds}s."
    except subprocess.CalledProcessError as e:
        err_out = (e.stdout or "") + "\n" + (e.stderr or "")
        log_path.write_text(err_out, encoding="utf-8")
        return _format_vivado_failure("report_drc", err_out, log_path, base_dir=project_dir)
