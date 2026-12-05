import re
import shutil
import subprocess

from .common import (
    _extract_vivado_diagnostics,
    _format_vivado_failure,
    _resolve_xdc_tcl,
    _run_cmd_pgid,
    get_vivado_env,
    rel_path,
    resolve_llm_path,
)

def xilinx_synth_design(
    work_dir: str,
    top_module: str,
    part: str,
    clock_port: str = "",
    clock_period_ns: float = 10.0,
    xdc_filename: str = "",
    timeout_seconds: int = 300,
) -> str:
    """
    Step 1 (Atomic - Vivado `synth_design`): Synthesizes all .v/.sv RTL files in `work_dir` into `build/post_synth.dcp`.
    Persists virtual clock constraints in `build/virtual_clock.xdc` so downstream `xilinx_implement_design`
    maintains active timing closure checks even without a board pinout XDC.
    """
    if not part or not part.strip():
        return "STATUS: ERROR - Target FPGA `part` is required (e.g., 'xc7z020clg484-1')."

    vivado_bin = shutil.which("vivado")
    if not vivado_bin:
        return "STATUS: ERROR - 'vivado' was not found in PATH."


    project_dir = resolve_llm_path(work_dir)
    if not project_dir.is_dir():
        return f"STATUS: ERROR - Working directory does not exist: {work_dir}"

    hdl_files = sorted(
        str(f.resolve())
        for ext in ("*.sv", "*.v")
        for f in project_dir.glob(ext)
        if not f.name.startswith("tb_") and f.name != "tb_generated.v"
    )
    if not hdl_files:
        return f"STATUS: ERROR - No synthesizable .v or .sv files found in {rel_path(project_dir)}"

    build_dir = project_dir / "build"
    build_dir.mkdir(parents=True, exist_ok=True)
    for stale_file in ("post_ila.dcp", "post_route.dcp"):
        (build_dir / stale_file).unlink(missing_ok=True)
    dcp_path = build_dir / "post_synth.dcp"
    util_rpt = build_dir / "synth_util.rpt"
    timing_rpt = build_dir / "synth_timing.rpt"
    log_path = build_dir / "synth.log"

    read_hdl_cmds = "\n".join(
        f'read_verilog -sv "{f}"' if f.endswith(".sv") else f'read_verilog "{f}"'
        for f in hdl_files
    )

    ok_xdc, xdc_block = _resolve_xdc_tcl(
        project_dir=project_dir,
        build_dir=build_dir,
        xdc_filename=xdc_filename,
        clock_port=clock_port,
        clock_period_ns=clock_period_ns,
        create_virtual_if_missing=True,
    )
    if not ok_xdc:
        return xdc_block
    bd_proj_dir = build_dir / "bd_proj"
    bd_setup_tcl = ""
    if bd_proj_dir.is_dir():
        active_bds = sorted(bd_proj_dir.rglob("*.bd"))
        if len(active_bds) > 1:
            names = ", ".join(b.name for b in active_bds)
            return f"STATUS: ERROR - Multiple `.bd` files found in `build/bd_proj` ({names})."
        if len(active_bds) == 1:
            bd_file = active_bds[0].resolve()
            bd_tcl_lines = []
            # Propagate ip_repo_paths from the BD project if configured
            xprs = sorted(bd_proj_dir.glob("*.xpr"))
            if xprs:
                xpr_text = xprs[0].read_text(encoding="utf-8", errors="ignore")
                import re as _re
                m_repo = _re.search(r'<Option Name="IPRepoPath" Val="([^"]+)"', xpr_text)
                if m_repo and m_repo.group(1).strip():
                    bd_tcl_lines.append(f'set_property ip_repo_paths [list "{m_repo.group(1).strip()}"] [current_project]')
                    bd_tcl_lines.append("update_ip_catalog -rebuild")
            bd_tcl_lines.append(f'read_bd "{bd_file}"')
            bd_tcl_lines.append(f'generate_target synthesis [get_files "{bd_file}"]')
            bd_setup_tcl = "\n".join(bd_tcl_lines)

    tcl_script = f"""
set_part {part}
{read_hdl_cmds}
{xdc_block}
synth_design -top {top_module} -part {part}
write_checkpoint -force "{dcp_path}"
report_utilization -file "{util_rpt}"
report_timing_summary -file "{timing_rpt}"

set clk_nets [get_nets -hierarchical -filter {{TYPE == GLOBAL_CLOCK}}]
puts "SYNTH_CLOCK_NETS: [join $clk_nets {{, }}]"

set all_nets [get_nets -hierarchical]
set probeable [list]
foreach n $all_nets {{
    set pins [get_pins -quiet -of_objects $n]
    if {{[llength $pins] > 0}} {{
        lappend probeable $n
    }}
}}
puts "SYNTH_PROBEABLE_NETS: [join [lrange [lsort -unique $probeable] 0 39] {{, }}]"

set dbg_nets [get_nets -hierarchical -filter {{MARK_DEBUG == 1}}]
puts "SYNTH_MARK_DEBUG_COUNT: [llength $dbg_nets]"
exit 0
"""

    vivado_env = get_vivado_env()
    tcl_path = build_dir / "run_synth.tcl"
    tcl_path.write_text(tcl_script.strip() + "\n", encoding="utf-8")

    cmd = [vivado_bin, "-mode", "batch", "-nolog", "-nojournal", "-source", str(tcl_path)]
    try:
        res = _run_cmd_pgid(cmd, build_dir, vivado_env, timeout_seconds, pattern_hint="run_synth.tcl")
        raw_out = (res.stdout or "") + "\n" + (res.stderr or "")
        log_path.write_text(raw_out, encoding="utf-8")

        util_summary = []
        if util_rpt.is_file():
            util_text = util_rpt.read_text(encoding="utf-8", errors="ignore")
            for metric in ("Slice LUTs*", "Slice Registers", "Block RAM Tile", "DSPs"):
                m = re.search(
                    rf"\|\s*{re.escape(metric)}\s*\|\s*(\d+)\s*\|\s*\d+\s*\|\s*\d+\s*\|\s*(\d+)\s*\|\s*([\d.]+)\s*\|",
                    util_text,
                )
                if m:
                    clean_name = metric.replace("*", "")
                    util_summary.append(f"  - {clean_name}: {m.group(1)} / {m.group(2)} ({m.group(3)}%)")

        wns_info = "Not constrained"
        if timing_rpt.is_file():
            timing_text = timing_rpt.read_text(encoding="utf-8", errors="ignore")
            m_wns = re.search(
                r"Design Timing Summary[\s\S]*?WNS\(ns\)\s+TNS\(ns\)[\s\S]*?\n\s*([-\d.]+|inf)\s+([-\d.]+|inf)",
                timing_text,
            )
            if m_wns:
                wns_val, tns_val = m_wns.group(1), m_wns.group(2)
                if set(wns_val) != {"-"}:
                    wns_info = f"WNS = {wns_val} ns, TNS = {tns_val} ns"

        net_lines = [
            line.strip()
            for line in raw_out.splitlines()
            if line.strip().startswith(("SYNTH_CLOCK_NETS:", "SYNTH_PROBEABLE_NETS:", "SYNTH_MARK_DEBUG_COUNT:"))
        ]
        _, crit_warnings = _extract_vivado_diagnostics(raw_out, project_dir=project_dir)

        report = [
            f"STATUS: PASS - `synth_design` completed for '{top_module}' ({part}).",
            f"Checkpoint: {rel_path(dcp_path, project_dir)} (Full log: {rel_path(log_path, project_dir)})",
            f"Timing Estimate: {wns_info}",
        ]
        if util_summary:
            report.append("Resource Utilization:\n" + "\n".join(util_summary))
        if net_lines:
            report.append("Synthesized Nets (use these exact names in `xilinx_setup_debug`):\n" + "\n".join(net_lines))
        if crit_warnings:
            report.append("Critical Warnings:\n" + "\n".join(f"  {w}" for w in crit_warnings))

        return "\n".join(report)

    except subprocess.TimeoutExpired:
        return f"STATUS: FAIL - `xilinx_synth_design` timed out after {timeout_seconds}s."
    except subprocess.CalledProcessError as e:
        err_out = (e.stdout or "") + "\n" + (e.stderr or "")
        log_path.write_text(err_out, encoding="utf-8")
        return _format_vivado_failure("synth_design", err_out, log_path, base_dir=project_dir)
