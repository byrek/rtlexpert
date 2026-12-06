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
    Step 1 (Atomic - Vivado `synth_design`):
    - When a Block Design project exists in `build/bd_proj/*.xpr`, opens that project
      (preserving IP catalog, `.bd` subcores, include paths, and OOC runs per UG892),
      adds any local RTL wrapper/sources and XDC constraints, and runs `synth_design`.
    - For pure RTL projects (no `.bd`), runs non-project `create_project -in_memory`.
    Saves `build/post_synth.dcp` (clearing stale `post_ila.dcp` / `post_route.dcp`).
    """
    if not top_module or not top_module.strip():
        return "STATUS: ERROR - `top_module` is required (e.g., 'led_blinker_top' or 'gpu_wrapper')."

    if not part or not part.strip():
        return "STATUS: ERROR - `part` is required (e.g., 'xc7z020clg484-1'). Never guess target FPGA part."

    clean_top = top_module.strip()
    clean_part = part.strip()

    vivado_bin = shutil.which("vivado")
    if not vivado_bin:
        return "STATUS: ERROR - 'vivado' was not found in PATH."

    project_dir = resolve_llm_path(work_dir)
    if not project_dir.is_dir():
        return f"STATUS: ERROR - Working directory does not exist: {work_dir}"

    sv_files = sorted(f for f in project_dir.glob("*.sv") if not f.name.startswith("tb_"))
    v_files = sorted(f for f in project_dir.glob("*.v") if not f.name.startswith("tb_"))
    if not sv_files and not v_files:
        return f"STATUS: ERROR - No synthesizable .v or .sv files found in {work_dir}"

    build_dir = project_dir / "build"
    build_dir.mkdir(parents=True, exist_ok=True)
    for stale_name in ("post_ila.dcp", "post_route.dcp"):
        (build_dir / stale_name).unlink(missing_ok=True)

    dcp_path = build_dir / "post_synth.dcp"
    util_rpt = build_dir / "synth_utilization.rpt"
    timing_rpt = build_dir / "synth_timing.rpt"
    log_path = build_dir / "synth.log"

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
    bd_xprs = sorted(bd_proj_dir.glob("*.xpr")) if bd_proj_dir.is_dir() else []

    if len(bd_xprs) > 1:
        names = ", ".join(p.name for p in bd_xprs)
        return f"STATUS: ERROR - Multiple `.xpr` projects found in `build/bd_proj` ({names})."

    if len(bd_xprs) == 1:
        bd_xpr = bd_xprs[0].resolve()
        active_bds = sorted(bd_proj_dir.rglob("*.bd"))
        if len(active_bds) != 1:
            return f"STATUS: ERROR - Expected exactly 1 `.bd` file inside `build/bd_proj`, found {len(active_bds)}."
        bd_file = active_bds[0].resolve()

        add_cmds = [f'open_project "{bd_xpr}"']
        for f in v_files + sv_files:
            resolved_f = f.resolve()
            add_cmds.append(
                f'if {{[llength [get_files -quiet "{resolved_f}"]] == 0}} {{ add_files -norecurse "{resolved_f}" }}'
            )
        add_cmds.append(f'set_property synth_checkpoint_mode None [get_files "{bd_file}"]')
        add_cmds.append(f'generate_target synthesis [get_files "{bd_file}"]')
        add_cmds.append("update_compile_order -fileset sources_1")
        setup_block = "\n".join(add_cmds)

        close_block = "close_project"
    else:
        read_cmds = [f'create_project -in_memory -part "{clean_part}"']
        for f in v_files:
            read_cmds.append(f'read_verilog "{f.resolve()}"')
        for f in sv_files:
            read_cmds.append(f'read_verilog -sv "{f.resolve()}"')
        setup_block = "\n".join(read_cmds)
        close_block = ""
    tcl_script = f"""
{setup_block}
{xdc_block}
synth_design -top "{clean_top}" -part "{clean_part}"
write_checkpoint -force "{dcp_path}"
report_utilization -file "{util_rpt}"
report_timing_summary -delay_type min_max -max_paths 3 -file "{timing_rpt}"

set clk_nets [list]
foreach n [lsort -unique [get_nets -hierarchical -quiet -filter {{TYPE == GLOBAL_CLOCK}}]] {{
    if {{![string match "*/U0/*" $n] && ![string match "*/inst/*" $n]}} {{
        lappend clk_nets $n
    }}
}}
puts "SYNTH_CLOCK_NETS: [join [lrange $clk_nets 0 24] {{, }}]"

set probe_nets [list]
foreach n [get_nets -hierarchical -quiet] {{
    if {{[llength [get_pins -quiet -of_objects $n]] > 0}} {{
        lappend probe_nets $n
        if {{[llength $probe_nets] >= 40}} {{ break }}
    }}
}}
puts "SYNTH_PROBEABLE_NETS: [join $probe_nets {{, }}]"
{close_block}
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

        if not dcp_path.is_file():
            return _format_vivado_failure("synth_design", raw_out, log_path, base_dir=project_dir)

        wns_line = "Timing: No clock constraints applied (check XDC or pass `clock_port`)"
        if timing_rpt.is_file():
            t_txt = timing_rpt.read_text(encoding="utf-8", errors="ignore")
            m = re.search(
                r"WNS\(ns\)\s+TNS\(ns\).*?\n\s*-+\s+-+.*?\n\s*([-\d.NA]+)\s+([-\d.NA]+)",
                t_txt,
                re.DOTALL,
            )
            if m:
                wns_line = f"Estimated Post-Synth Timing: WNS = {m.group(1)} ns, TNS = {m.group(2)} ns"

        util_summary = []
        if util_rpt.is_file():
            u_txt = util_rpt.read_text(encoding="utf-8", errors="ignore")
            for res_name in ("Slice LUTs*", "Slice Registers", "Block RAM Tile", "DSPs"):
                um = re.search(rf"\|\s*{re.escape(res_name)}\s*\|\s*(\d+)\s*\|\s*\d+\s*\|\s*(?:\d+\s*\|\s*)?(\d+)\s*\|\s*([\d.]+)", u_txt)
                if um:
                    util_summary.append(f"  - {res_name.rstrip('*')}: {um.group(1)} / {um.group(2)} ({um.group(3)}%)")

        clk_nets_line = ""
        probe_nets_line = ""
        for line in raw_out.splitlines():
            s = line.strip()
            if s.startswith("SYNTH_CLOCK_NETS:"):
                clk_nets_line = s
            elif s.startswith("SYNTH_PROBEABLE_NETS:"):
                probe_nets_line = s

        _, crit_warnings = _extract_vivado_diagnostics(raw_out, project_dir=project_dir)

        report = [
            f"STATUS: PASS - Synthesis completed for top module '{clean_top}' ({clean_part}).",
            f"Checkpoint: {rel_path(dcp_path, project_dir)} (Full log: {rel_path(log_path, project_dir)})",
            wns_line,
        ]
        if util_summary:
            report.append("Resource Utilization:\n" + "\n".join(util_summary))
        if clk_nets_line:
            report.append(clk_nets_line)
        if probe_nets_line:
            report.append(probe_nets_line)
        if crit_warnings:
            report.append("Critical Warnings:\n" + "\n".join(f"  {w}" for w in crit_warnings))
        return "\n".join(report)

    except subprocess.TimeoutExpired:
        return f"STATUS: FAIL - `xilinx_synth_design` timed out after {timeout_seconds}s."
    except subprocess.CalledProcessError as e:
        err_out = (e.stdout or "") + "\n" + (e.stderr or "")
        log_path.write_text(err_out, encoding="utf-8")
        return _format_vivado_failure("synth_design", err_out, log_path, base_dir=project_dir)
