import re
import shutil
import subprocess
from pathlib import Path

from .common import (
    _extract_vivado_diagnostics,
    _format_vivado_failure,
    _resolve_xdc_tcl,
    _run_cmd_pgid,
    get_vivado_env,
    rel_path,
    resolve_llm_path,
)


def xilinx_implement_design(
    work_dir: str,
    dcp_filename: str = "",
    xdc_filename: str = "",
    allow_unconstrained_pins: bool = False,
    timeout_seconds: int = 600,
) -> str:
    """
    Step 3 (Atomic - Vivado `opt_design` -> `place_design` -> `route_design`):
    Implements `build/post_ila.dcp` (if present) or `build/post_synth.dcp`, saving `build/post_route.dcp`.
    Automatically loads `build/virtual_clock.xdc` if no explicit XDC is provided so timing closure is evaluated.
    """
    vivado_bin = shutil.which("vivado")
    if not vivado_bin:
        return "STATUS: ERROR - 'vivado' was not found in PATH."

    project_dir = resolve_llm_path(work_dir)
    if not project_dir.is_dir():
        return f"STATUS: ERROR - Working directory does not exist: {work_dir}"

    build_dir = project_dir / "build"
    build_dir.mkdir(parents=True, exist_ok=True)

    synth_dcp = build_dir / "post_synth.dcp"
    ila_dcp = build_dir / "post_ila.dcp"

    if dcp_filename and dcp_filename.strip():
        in_dcp = (
            resolve_llm_path(str(project_dir / dcp_filename))
            if not Path(dcp_filename).is_absolute()
            else resolve_llm_path(dcp_filename)
        )
    elif ila_dcp.is_file():
        in_dcp = ila_dcp
    elif synth_dcp.is_file():
        in_dcp = synth_dcp
    else:
        return "STATUS: ERROR - Neither `build/post_ila.dcp` nor `build/post_synth.dcp` found. Run `xilinx_synth_design` first."

    out_dcp = build_dir / "post_route.dcp"
    util_rpt = build_dir / "route_util.rpt"
    timing_rpt = build_dir / "route_timing.rpt"
    log_path = build_dir / "implement.log"

    ok_xdc, xdc_cmd = _resolve_xdc_tcl(
        project_dir=project_dir,
        build_dir=build_dir,
        xdc_filename=xdc_filename,
    )
    if not ok_xdc:
        return xdc_cmd

    drc_override = ""
    if allow_unconstrained_pins:
        drc_override = (
            "set_property SEVERITY {Warning} [get_drc_checks NSTD-1]\n"
            "set_property SEVERITY {Warning} [get_drc_checks UCIO-1]"
        )

    tcl_script = f"""
open_checkpoint "{in_dcp}"
{xdc_cmd}
{drc_override}
opt_design
place_design
route_design
write_checkpoint -force "{out_dcp}"
report_utilization -file "{util_rpt}"
report_timing_summary -file "{timing_rpt}"
exit 0
"""

    vivado_env = get_vivado_env()
    tcl_path = build_dir / "run_implement.tcl"
    tcl_path.write_text(tcl_script.strip() + "\n", encoding="utf-8")

    cmd = [vivado_bin, "-mode", "batch", "-nolog", "-nojournal", "-source", str(tcl_path)]
    try:
        res = _run_cmd_pgid(cmd, build_dir, vivado_env, timeout_seconds, pattern_hint="run_implement.tcl")
        raw_out = (res.stdout or "") + "\n" + (res.stderr or "")
        log_path.write_text(raw_out, encoding="utf-8")

        util_summary = []
        if util_rpt.is_file():
            util_text = util_rpt.read_text(encoding="utf-8", errors="ignore")
            for metric in ("Slice LUTs", "Slice Registers", "Block RAM Tile", "DSPs"):
                m = re.search(
                    rf"\|\s*{re.escape(metric)}\s*\|\s*(\d+)\s*\|\s*\d+\s*\|\s*\d+\s*\|\s*(\d+)\s*\|\s*([\d.]+)\s*\|",
                    util_text,
                )
                if m:
                    util_summary.append(f"  - {metric}: {m.group(1)} / {m.group(2)} ({m.group(3)}%)")

        timing_status = "Not constrained (no clock specified)"
        if timing_rpt.is_file():
            timing_text = timing_rpt.read_text(encoding="utf-8", errors="ignore")
            m_wns = re.search(
                r"Design Timing Summary[\s\S]*?WNS\(ns\)\s+TNS\(ns\)[^\n]*\n(?:\s*-+\s+-+[^\n]*\n)?\s*([-\d.]+|inf)\s+([-\d.]+|inf)",
                timing_text,
            )
            if m_wns:
                wns_val, tns_val = m_wns.group(1), m_wns.group(2)
                if set(wns_val) == {"-"}:
                    timing_status = "Not constrained (no active clock)"
                else:
                    met = "MET" if wns_val == "inf" or float(wns_val) >= 0.0 else "VIOLATED"
                    timing_status = f"{met} (WNS = {wns_val} ns, TNS = {tns_val} ns)"


        _, crit_warnings = _extract_vivado_diagnostics(raw_out, project_dir=project_dir)

        report = [
            f"STATUS: PASS - Implementation (opt/place/route) completed from '{in_dcp.name}'.",
            f"Checkpoint: {rel_path(out_dcp, project_dir)} (Full log: {rel_path(log_path, project_dir)})",
            f"Timing Closure: {timing_status}",
        ]
        if util_summary:
            report.append("Post-Route Resource Utilization:\n" + "\n".join(util_summary))
        if crit_warnings:
            report.append("Critical Warnings:\n" + "\n".join(f"  {w}" for w in crit_warnings))

        return "\n".join(report)

    except subprocess.TimeoutExpired:
        return f"STATUS: FAIL - `xilinx_implement_design` timed out after {timeout_seconds}s."
    except subprocess.CalledProcessError as e:
        err_out = (e.stdout or "") + "\n" + (e.stderr or "")
        log_path.write_text(err_out, encoding="utf-8")
        return _format_vivado_failure("implement_design", err_out, log_path, base_dir=project_dir)
