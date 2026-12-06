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
def _extract_timing_highlights(rpt_text: str, max_paths: int = 5) -> str:
    """Extracts Design Timing Summary table and worst timing paths sorted by lowest slack."""
    lines = rpt_text.splitlines()
    out = []

    for i, line in enumerate(lines):
        if "Design Timing Summary" in line:
            out.extend(lines[i : min(i + 16, len(lines))])
            break

    scored_blocks: list[tuple[float, str]] = []
    cur_block: list[str] = []
    cur_slack = float("inf")
    in_path = False

    for line in lines:
        s = line.strip()
        if s.startswith("Slack ("):
            if cur_block:
                scored_blocks.append((cur_slack, "\n".join(cur_block)))
            cur_block = [f"  {s}"]
            in_path = True
            try:
                val_str = s.split(":", 1)[1].strip().split("ns")[0].strip()
                cur_slack = float("inf") if val_str == "inf" else float(val_str)
            except (IndexError, ValueError):
                cur_slack = float("inf")
        elif in_path:
            if s.startswith(("Source:", "Destination:", "Path Group:", "Path Type:", "Requirement:", "Data Path Delay:", "Clock Path Skew:")):
                cur_block.append(f"    {s}")
            elif s.startswith("Location             Delay type"):
                in_path = False
    if cur_block:
        scored_blocks.append((cur_slack, "\n".join(cur_block)))

    scored_blocks.sort(key=lambda item: item[0])
    worst_blocks = [blk for _, blk in scored_blocks[:max_paths]]

    if worst_blocks:
        out.append("\nWorst Timing Paths (sorted by worst slack):")
        out.extend(worst_blocks)

    return "\n".join(out).strip()



def _extract_cdc_highlights(cdc_text: str) -> str:
    """Extracts Clock Interaction matrix / unsafe CDC pairs from Vivado report_clock_interaction."""
    lines = cdc_text.splitlines()
    out = []
    for i, line in enumerate(lines):
        if "Clock Pair Classification" in line or "Source Clock" in line:
            out.extend(lines[i : min(i + 25, len(lines))])
            break
    return "\n".join(out).strip()


def xilinx_report_timing_summary(
    work_dir: str = ".",
    dcp_filename: str = "build/post_route.dcp",
    max_paths: int = 5,
    check_cdc: bool = True,
    timeout_seconds: int = 180,
) -> str:
    """
    (Atomic - Vivado `report_timing_summary` + `report_clock_interaction`): Opens a `.dcp`
    checkpoint (`build/post_route.dcp` or `build/post_synth.dcp`), generates detailed setup/hold
    timing reports and clock-domain crossing (CDC) interaction tables, and returns a concise
    summary of WNS/TNS/WHS/THS, critical paths, and unsafe clock crossings.
    """
    if max_paths < 1 or max_paths > 50:
        return f"STATUS: ERROR - `max_paths` must be between 1 and 50, got {max_paths}."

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
    timing_rpt = build_dir / "timing_summary.rpt"
    cdc_rpt = build_dir / "clock_interaction.rpt"
    log_path = build_dir / "report_timing.log"

    cdc_tcl = (
        f'report_clock_interaction -delay_type min_max -significant_digits 3 -file "{cdc_rpt}"'
        if check_cdc
        else ""
    )

    tcl_script = f"""
open_checkpoint "{in_dcp}"
report_timing_summary -delay_type min_max -report_unconstrained -check_timing_verbose -max_paths {max_paths} -input_pins -routable_nets -file "{timing_rpt}"
{cdc_tcl}
exit 0
"""

    vivado_env = get_vivado_env()
    tcl_path = build_dir / "run_report_timing.tcl"
    tcl_path.write_text(tcl_script.strip() + "\n", encoding="utf-8")

    cmd = [vivado_bin, "-mode", "batch", "-nolog", "-nojournal", "-source", str(tcl_path)]
    try:
        res = _run_cmd_pgid(cmd, build_dir, vivado_env, timeout_seconds, pattern_hint="run_report_timing.tcl")
        raw_out = (res.stdout or "") + "\n" + (res.stderr or "")
        log_path.write_text(raw_out, encoding="utf-8")

        if not timing_rpt.is_file():
            return _format_vivado_failure("report_timing_summary", raw_out, log_path, base_dir=project_dir)

        rpt_text = timing_rpt.read_text(encoding="utf-8", errors="ignore")
        timing_summary = _extract_timing_highlights(rpt_text, max_paths=max_paths)

        report = [
            f"STATUS: PASS - Timing analysis completed on '{rel_path(in_dcp, project_dir)}'.",
            f"Full Reports: {rel_path(timing_rpt, project_dir)}"
            + (f", {rel_path(cdc_rpt, project_dir)}" if check_cdc and cdc_rpt.is_file() else ""),
        ]
        if timing_summary:
            report.append(timing_summary)

        if check_cdc and cdc_rpt.is_file():
            cdc_text = cdc_rpt.read_text(encoding="utf-8", errors="ignore")
            cdc_summary = _extract_cdc_highlights(cdc_text)
            if cdc_summary:
                report.append("\nClock Domain Interaction (CDC):\n" + cdc_summary)

        return "\n".join(report)

    except subprocess.TimeoutExpired:
        return f"STATUS: FAIL - `xilinx_report_timing_summary` timed out after {timeout_seconds}s."
    except subprocess.CalledProcessError as e:
        err_out = (e.stdout or "") + "\n" + (e.stderr or "")
        log_path.write_text(err_out, encoding="utf-8")
        return _format_vivado_failure("report_timing_summary", err_out, log_path, base_dir=project_dir)
