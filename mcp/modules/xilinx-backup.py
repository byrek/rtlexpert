import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

CURRENT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CURRENT_DIR.parent
for p in (str(PROJECT_ROOT), str(CURRENT_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from rtl_tools import _run_cmd_pgid, get_vivado_env


def _resolve_llm_path(raw_path: str) -> Path:
    """
    Resolves user/LLM path strings and repairs common local-LLM BPE tokenizer
    space-insertion artifacts (e.g., '.../s sandbox/...' -> '.../sandbox/...').
    """
    cleaned = raw_path.strip()
    p = Path(cleaned)
    if p.exists():
        return p.resolve()

    fixed = re.sub(r"/([a-zA-Z])\s+\1([a-zA-Z0-9_.-]+)", r"/\1\2", cleaned)
    p_fixed = Path(fixed)
    if p_fixed.exists():
        return p_fixed.resolve()

    return p.resolve()


def _rel_path(path: Path, base: Path | None = None) -> str:
    """
    Returns a clean POSIX relative path for LLM/DPO trajectory cleanliness,
    preventing machine-specific absolute home paths from leaking into tool outputs.
    """
    try:
        root = base.resolve() if base else Path.cwd().resolve()
        rel = path.resolve().relative_to(root).as_posix()
        return rel if rel else "."
    except ValueError:
        return path.name


def _sanitize_vivado_line(line: str, project_dir: Path) -> str:
    """Strips absolute project directory prefixes from Vivado warnings/messages."""
    prefix = str(project_dir.resolve()) + "/"
    return line.replace(prefix, "")


def _extract_vivado_diagnostics(
    raw_output: str, project_dir: Path | None = None, max_lines: int = 12
) -> tuple[list[str], list[str]]:
    """Extracts (errors, critical_warnings) from Vivado batch output with sanitized relative paths."""
    errors = []
    crit_warnings = []
    for line in raw_output.splitlines():
        s = line.strip()
        if project_dir is not None:
            s = _sanitize_vivado_line(s, project_dir)
        if s.startswith("ERROR:"):
            errors.append(s)
        elif s.startswith("CRITICAL WARNING:"):
            crit_warnings.append(s)
    return errors[:max_lines], crit_warnings[:max_lines]


def _format_vivado_failure(stage_name: str, raw_output: str, log_path: Path, base_dir: Path | None = None) -> str:
    errors, crit_warnings = _extract_vivado_diagnostics(raw_output, project_dir=base_dir)
    lines = [f"STATUS: FAIL - Vivado `{stage_name}` failed. (Full log: {_rel_path(log_path, base_dir)})"]
    if errors:
        lines.append("Errors:\n" + "\n".join(f"  {e}" for e in errors))
    if crit_warnings:
        lines.append("Critical Warnings:\n" + "\n".join(f"  {w}" for w in crit_warnings))
    if not errors and not crit_warnings:
        tail = [l.strip() for l in raw_output.splitlines() if l.strip()][-10:]
        if base_dir is not None:
            tail = [_sanitize_vivado_line(t, base_dir) for t in tail]
        lines.append("Output Tail:\n" + "\n".join(f"  {t}" for t in tail))

    combined = "\n".join(errors + crit_warnings)
    if "DRC UCIO-1" in combined or "DRC NSTD-1" in combined:
        lines.append(
            "\nACTION REQUIRED (STOP): Missing physical board pinout (`PACKAGE_PIN` / `IOSTANDARD`) in XDC.\n"
            "Do NOT retry with `allow_unconstrained_pins=True` and do NOT edit `.sv` files.\n"
            "Ask the user to provide the board `.xdc` file or specify the pin assignments now."
        )
    return "\n".join(lines)


def _resolve_xdc_tcl(
    project_dir: Path,
    build_dir: Path,
    xdc_filename: str = "",
    clock_port: str = "",
    clock_period_ns: float = 10.0,
    create_virtual_if_missing: bool = False,
) -> tuple[bool, str]:
    """
    Resolves XDC constraints into TCL `read_xdc` commands (single source of truth for synth & implement):
    1. Explicit `xdc_filename` if provided.
    2. All `*.xdc` files found in `project_dir`.
    3. Virtual clock `build/virtual_clock.xdc` (created if `create_virtual_if_missing=True` and `clock_port` given).
    Returns (success, tcl_commands_or_error_msg).
    """
    virt_xdc_path = build_dir / "virtual_clock.xdc"

    if xdc_filename and xdc_filename.strip():
        xdc_path = (
            _resolve_llm_path(str(project_dir / xdc_filename))
            if not Path(xdc_filename).is_absolute()
            else _resolve_llm_path(xdc_filename)
        )
        if not xdc_path.is_file():
            return False, f"STATUS: ERROR - Provided XDC file not found: {xdc_filename}"
        virt_xdc_path.unlink(missing_ok=True)
        return True, f'read_xdc "{xdc_path}"'

    project_xdcs = sorted(project_dir.glob("*.xdc"))
    if project_xdcs:
        virt_xdc_path.unlink(missing_ok=True)
        return True, "\n".join(f'read_xdc "{xdc_f.resolve()}"' for xdc_f in project_xdcs)

    if create_virtual_if_missing and clock_port and clock_port.strip():
        virt_xdc_path.write_text(
            f'create_clock -name sys_clk -period {clock_period_ns} [get_ports "{clock_port.strip()}"]\n',
            encoding="utf-8",
        )
        return True, f'read_xdc "{virt_xdc_path}"'

    if virt_xdc_path.is_file():
        return True, f'read_xdc "{virt_xdc_path}"'

    return True, ""
def xilinx_inspect_project(work_dir: str = ".") -> str:
    """
    Step 0 (Discovery & Pipeline State Check): Fast pure-Python inspection of `work_dir`.
    Lists RTL modules (with parsed ports), testbenches, XDC/XPR files, and evaluates
    the exact completion state ([DONE] / [STALE] / [PENDING]) of all build stages in `build/`.
    """
    project_dir = _resolve_llm_path(work_dir)
    if not project_dir.is_dir():
        return f"STATUS: ERROR - Directory does not exist: {work_dir}"

    rtl_files = []
    tb_files = []
    for ext in ("*.sv", "*.v"):
        for f in sorted(project_dir.glob(ext)):
            if f.name.startswith("tb_") or f.name == "tb_generated.v":
                tb_files.append(f)
            else:
                rtl_files.append(f)

    xdc_files = sorted(project_dir.glob("*.xdc"))
    xpr_files = sorted(project_dir.glob("*.xpr"))

    source_files = rtl_files + xdc_files
    latest_src_mtime = max((f.stat().st_mtime for f in source_files), default=0.0)

    module_summaries = []
    mod_re = re.compile(r"\bmodule\s+([a-zA-Z_][a-zA-Z0-9_$]*)\s*(?:#\s*\([\s\S]*?\))?\s*\(([\s\S]*?)\)\s*;")
    for f in rtl_files:
        text = f.read_text(encoding="utf-8", errors="ignore")
        clean_text = re.sub(r"//.*", "", text)
        matches = mod_re.findall(clean_text)
        if matches:
            for mod_name, port_block in matches:
                ports = [" ".join(p.strip().split()) for p in port_block.split(",") if p.strip()]
                module_summaries.append(f"  - {f.name}: module `{mod_name}` | ports: {', '.join(ports)}")
        else:
            module_summaries.append(f"  - {f.name}: (no module header parsed)")

    build_dir = project_dir / "build"
    synth_dcp = build_dir / "post_synth.dcp"
    ila_dcp = build_dir / "post_ila.dcp"
    route_dcp = build_dir / "post_route.dcp"

    bit_files = sorted(build_dir.glob("*.bit")) if build_dir.is_dir() else []
    bin_files = sorted(build_dir.glob("*.bin")) if build_dir.is_dir() else []
    ltx_files = sorted(build_dir.glob("*.ltx")) if build_dir.is_dir() else []
    xsa_files = sorted(build_dir.glob("*.xsa")) if build_dir.is_dir() else []
    hw_artifacts = bit_files + bin_files + ltx_files + xsa_files

    def _stage_state(path: Path) -> str:
        if not path.is_file():
            return "PENDING"
        if latest_src_mtime > 0 and path.stat().st_mtime < latest_src_mtime:
            return "STALE (sources modified after build)"
        return "DONE"

    s1_state = _stage_state(synth_dcp)
    s2_state = _stage_state(ila_dcp) if ila_dcp.is_file() else "SKIPPED / NOT INSERTED"
    s3_state = _stage_state(route_dcp)

    s4_outputs = bit_files + bin_files + xsa_files
    if s4_outputs:
        newest_art_mtime = max(f.stat().st_mtime for f in s4_outputs)
        if latest_src_mtime > 0 and newest_art_mtime < latest_src_mtime:
            s4_state = "STALE (sources modified after bitstream/XSA generation)"
        else:
            s4_state = "DONE"
    else:
        s4_state = "PENDING"

    if s4_state == "DONE":
        next_action = (
            "PROJECT READY FOR HARDWARE / PETALINUX: Artifacts in `build/` are up-to-date. "
            "Do NOT rebuild unless requested; proceed to `xilinx_program_hw_devices` or `xilinx_run_hw_ila`."
        )
    elif s3_state == "DONE":
        next_action = "Call Step 4 (`xilinx_write_bitstream`) to generate .bit/.bin/.ltx/.xsa files."
    elif s1_state == "DONE":
        if s2_state == "DONE":
            next_action = "Call Step 3 (`xilinx_implement_design`) to run place & route on `build/post_ila.dcp`."
        else:
            next_action = "Call Step 2 (`xilinx_setup_debug`) to add ILA probes, OR Step 3 (`xilinx_implement_design`) directly."
    else:
        next_action = "Call Step 1 (`xilinx_synth_design`) to synthesize the RTL design from scratch."

    pipeline_lines = [
        f"  - Step 1 [xilinx_synth_design]     : {s1_state}",
        f"  - Step 2 [xilinx_setup_debug]      : {s2_state}",
        f"  - Step 3 [xilinx_implement_design] : {s3_state}",
        f"  - Step 4 [xilinx_write_bitstream]  : {s4_state}",
    ]

    report = [
        f"STATUS: PASS - Project inspection for '{_rel_path(project_dir)}':",
        f"Recommended Next Action: {next_action}",
        "Pipeline Stage Status:\n" + "\n".join(pipeline_lines),
        "RTL Source Files & Modules:\n" + ("\n".join(module_summaries) if module_summaries else "  - None found"),
        "Testbenches: " + (", ".join(f.name for f in tb_files) if tb_files else "None"),
        "XDC Constraints: " + (", ".join(f.name for f in xdc_files) if xdc_files else "None (native Vivado DRC UCIO-1/NSTD-1 will require pinout XDC at bitstream stage unless design uses internal PS7 clocks)"),
    ]
    if xpr_files:
        report.append("Vivado Project Files (.xpr): " + ", ".join(f.name for f in xpr_files))
    if hw_artifacts:
        rel_artifacts = [_rel_path(f, project_dir) for f in hw_artifacts]
        report.append("Hardware & PetaLinux Artifacts (in build/): " + ", ".join(rel_artifacts))

    return "\n".join(report)
def xilinx_synth_design(
    work_dir: str,
    top_module: str,
    part: str = "xc7z020clg400-1",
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
    vivado_bin = shutil.which("vivado")
    if not vivado_bin:
        return "STATUS: ERROR - 'vivado' was not found in PATH."

    project_dir = _resolve_llm_path(work_dir)
    if not project_dir.is_dir():
        return f"STATUS: ERROR - Working directory does not exist: {work_dir}"

    hdl_files = sorted(
        str(f.resolve())
        for ext in ("*.sv", "*.v")
        for f in project_dir.glob(ext)
        if not f.name.startswith("tb_") and f.name != "tb_generated.v"
    )
    if not hdl_files:
        return f"STATUS: ERROR - No synthesizable .v or .sv files found in {_rel_path(project_dir)}"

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
            f"Checkpoint: {_rel_path(dcp_path, project_dir)} (Full log: {_rel_path(log_path, project_dir)})",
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
def xilinx_setup_debug(
    work_dir: str,
    clk_net: str,
    debug_nets: str = "",
    sample_depth: int = 1024,
    input_pipe_stages: int = 1,
    dcp_filename: str = "build/post_synth.dcp",
    timeout_seconds: int = 300,
) -> str:
    """
    Step 2 (Atomic - Vivado `create_debug_core` / `implement_debug_core`): Opens `post_synth.dcp`,
    inserts an ILA debug core (`u_ila_0`), resolves top-level port names to internal fabric nets,
    connects `u_ila_0/clk` and `dbg_hub/clk`, and saves `build/post_ila.dcp`.
    """
    vivado_bin = shutil.which("vivado")
    if not vivado_bin:
        return "STATUS: ERROR - 'vivado' was not found in PATH."

    project_dir = _resolve_llm_path(work_dir)
    if not project_dir.is_dir():
        return f"STATUS: ERROR - Working directory does not exist: {work_dir}"

    in_dcp = (
        _resolve_llm_path(str(project_dir / dcp_filename))
        if not Path(dcp_filename).is_absolute()
        else _resolve_llm_path(dcp_filename)
    )
    if not in_dcp.is_file():
        return f"STATUS: ERROR - Input synthesis checkpoint not found: {dcp_filename}"

    valid_depths = (1024, 2048, 4096, 8192, 16384, 32768, 65536, 131072)
    if sample_depth not in valid_depths:
        return f"STATUS: ERROR - Invalid sample_depth={sample_depth}. Allowed values: {valid_depths}"

    build_dir = project_dir / "build"
    build_dir.mkdir(parents=True, exist_ok=True)
    out_dcp = build_dir / "post_ila.dcp"
    log_path = build_dir / "setup_debug.log"

    net_list = [n.strip() for n in debug_nets.split(",") if n and n.strip()]
    resolve_nets_tcl = "\n".join(f'resolve_and_mark_net "{n}"' for n in net_list)

    tcl_script = f"""
open_checkpoint "{in_dcp}"

set req_clk "{clk_net.strip()}"
set clk_candidates [list $req_clk "${{req_clk}}_IBUF_BUFG" "${{req_clk}}_IBUF"]
set clk_driver ""
foreach c $clk_candidates {{
    set found [get_nets -hierarchical -quiet $c]
    if {{[llength $found] > 0 && [llength [get_pins -quiet -of_objects [lindex $found 0]]] > 0}} {{
        set clk_driver [lindex $found 0]
        break
    }}
}}
if {{$clk_driver eq ""}} {{
    set gclks [get_nets -hierarchical -filter {{TYPE == GLOBAL_CLOCK}}]
    if {{[llength $gclks] > 0}} {{
        set clk_driver [lindex $gclks 0]
    }} else {{
        puts "ERROR: Sampling clock net '$req_clk' not found in fabric."
        exit 1
    }}
}}
puts "ILA_RESOLVED_CLK: $clk_driver"

proc resolve_and_mark_net {{pattern}} {{
    set candidates [list "${{pattern}}_IBUF" "${{pattern}}_OBUF" "${{pattern}}_IBUF[*]" "${{pattern}}_OBUF[*]" $pattern "${{pattern}}[*]"]
    set marked_any 0
    foreach cand $candidates {{
        set nets [get_nets -hierarchical -quiet $cand]
        foreach n $nets {{
            if {{[llength [get_pins -quiet -of_objects $n]] > 0}} {{
                set_property MARK_DEBUG true $n
                set marked_any 1
            }}
        }}
        if {{$marked_any}} {{
            break
        }}
    }}
    if {{!$marked_any}} {{
        puts "ILA_WARN_UNMATCHED: $pattern"
    }}
}}

{resolve_nets_tcl}

set dbg_nets [lsort -unique [get_nets -hierarchical -filter {{MARK_DEBUG == 1}}]]
if {{[llength $dbg_nets] == 0}} {{
    puts "ERROR: No probeable fabric nets matched. Pass `debug_nets` as comma-separated net names."
    exit 1
}}

array unset bus_map
foreach net $dbg_nets {{
    if {{[regexp {{^(.*)\\[(\\d+)\\]$}} $net -> base idx]}} {{
        lappend bus_map($base) [list $idx $net]
    }} else {{
        set bus_map($net) [list [list 0 $net]]
    }}
}}

set bus_names [lsort [array names bus_map]]
puts "ILA_TOTAL_PROBES: [llength $bus_names]"

create_debug_core u_ila_0 ila
set_property C_DATA_DEPTH {sample_depth} [get_debug_cores u_ila_0]
set_property C_TRIGIN_EN false [get_debug_cores u_ila_0]
set_property C_TRIGOUT_EN false [get_debug_cores u_ila_0]
set_property C_ADV_TRIGGER false [get_debug_cores u_ila_0]
set_property C_INPUT_PIPE_STAGES {input_pipe_stages} [get_debug_cores u_ila_0]
set_property ALL_PROBE_SAME_MU true [get_debug_cores u_ila_0]
set_property ALL_PROBE_SAME_MU_CNT 1 [get_debug_cores u_ila_0]

set_property port_width 1 [get_debug_ports u_ila_0/clk]
connect_debug_port u_ila_0/clk $clk_driver
if {{[llength [get_debug_cores -quiet dbg_hub]] > 0}} {{
    set_property C_CLK_INPUT_FREQ_HZ 100000000 [get_debug_cores dbg_hub]
    set_property C_ENABLE_CLK_DIVIDER false [get_debug_cores dbg_hub]
    set_property C_USER_SCAN_CHAIN 1 [get_debug_cores dbg_hub]
    connect_debug_port dbg_hub/clk $clk_driver
}}

set probe_idx 0
foreach bname $bus_names {{
    set entries [lsort -integer -index 0 $bus_map($bname)]
    set width [llength $entries]
    set ordered_nets [list]
    foreach item $entries {{
        lappend ordered_nets [lindex $item 1]
    }}

    if {{$probe_idx == 0}} {{
        set port_name "u_ila_0/probe0"
    }} else {{
        set port_name "u_ila_0/probe$probe_idx"
        create_debug_port u_ila_0 probe
    }}

    set_property port_width $width [get_debug_ports $port_name]
    connect_debug_port $port_name $ordered_nets
    puts "  ILA_CONNECTED: $port_name <- $bname (width=$width)"
    incr probe_idx
}}

implement_debug_core
write_checkpoint -force "{out_dcp}"
exit 0
"""

    vivado_env = get_vivado_env()
    tcl_path = build_dir / "run_setup_debug.tcl"
    tcl_path.write_text(tcl_script.strip() + "\n", encoding="utf-8")

    cmd = [vivado_bin, "-mode", "batch", "-nolog", "-nojournal", "-source", str(tcl_path)]
    try:
        res = _run_cmd_pgid(cmd, build_dir, vivado_env, timeout_seconds, pattern_hint="run_setup_debug.tcl")
        raw_out = (res.stdout or "") + "\n" + (res.stderr or "")
        log_path.write_text(raw_out, encoding="utf-8")

        connected_lines = [
            line.strip()
            for line in raw_out.splitlines()
            if line.strip().startswith(("ILA_RESOLVED_CLK:", "ILA_TOTAL_PROBES:", "ILA_CONNECTED:", "ILA_WARN_UNMATCHED:"))
        ]
        _, crit_warnings = _extract_vivado_diagnostics(raw_out, project_dir=project_dir)

        report = [
            f"STATUS: PASS - ILA core 'u_ila_0' inserted and implemented (depth={sample_depth}).",
            f"Checkpoint: {_rel_path(out_dcp, project_dir)} (Full log: {_rel_path(log_path, project_dir)})",
        ]
        if connected_lines:
            report.append("Probes Summary:\n" + "\n".join(connected_lines))
        if crit_warnings:
            report.append("Critical Warnings:\n" + "\n".join(f"  {w}" for w in crit_warnings))
        return "\n".join(report)

    except subprocess.TimeoutExpired:
        return f"STATUS: FAIL - `xilinx_setup_debug` timed out after {timeout_seconds}s."
    except subprocess.CalledProcessError as e:
        err_out = (e.stdout or "") + "\n" + (e.stderr or "")
        log_path.write_text(err_out, encoding="utf-8")
        return _format_vivado_failure("setup_debug", err_out, log_path, base_dir=project_dir)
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

    project_dir = _resolve_llm_path(work_dir)
    if not project_dir.is_dir():
        return f"STATUS: ERROR - Working directory does not exist: {work_dir}"

    build_dir = project_dir / "build"
    build_dir.mkdir(parents=True, exist_ok=True)

    if dcp_filename and dcp_filename.strip():
        in_dcp = (
            _resolve_llm_path(str(project_dir / dcp_filename))
            if not Path(dcp_filename).is_absolute()
            else _resolve_llm_path(dcp_filename)
        )
    elif (build_dir / "post_ila.dcp").is_file():
        in_dcp = build_dir / "post_ila.dcp"
    else:
        in_dcp = build_dir / "post_synth.dcp"

    if not in_dcp.is_file():
        return f"STATUS: ERROR - Input checkpoint not found: {_rel_path(in_dcp, project_dir)}. Run `xilinx_synth_design` first."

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
                r"Design Timing Summary[\s\S]*?WNS\(ns\)\s+TNS\(ns\)[\s\S]*?\n\s*([-\d.]+|inf)\s+([-\d.]+|inf)",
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
            f"Checkpoint: {_rel_path(out_dcp, project_dir)} (Full log: {_rel_path(log_path, project_dir)})",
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
def xilinx_write_bitstream(
    work_dir: str,
    bit_name: str = "",
    dcp_filename: str = "build/post_route.dcp",
    generate_bit: bool = True,
    generate_bin: bool = True,
    generate_ltx: bool = True,
    export_xsa: bool = True,
    allow_unconstrained_pins: bool = False,
    timeout_seconds: int = 300,
) -> str:
    """
    Step 4 (Atomic - Vivado `write_bitstream` / `write_debug_probes` / `write_hw_platform`):
    Opens `build/post_route.dcp` and generates `.bit`, `.bin`, `.ltx`, and `.xsa` artifacts.
    """
    vivado_bin = shutil.which("vivado")
    if not vivado_bin:
        return "STATUS: ERROR - 'vivado' was not found in PATH."

    project_dir = _resolve_llm_path(work_dir)
    if not project_dir.is_dir():
        return f"STATUS: ERROR - Working directory does not exist: {work_dir}"

    in_dcp = (
        _resolve_llm_path(str(project_dir / dcp_filename))
        if not Path(dcp_filename).is_absolute()
        else _resolve_llm_path(dcp_filename)
    )
    if not in_dcp.is_file():
        return f"STATUS: ERROR - Routed checkpoint not found: {dcp_filename}. Run `xilinx_implement_design` first."

    build_dir = project_dir / "build"
    build_dir.mkdir(parents=True, exist_ok=True)
    log_path = build_dir / "bitstream.log"

    stem = bit_name.strip().removesuffix(".bit").removesuffix(".xsa") if bit_name and bit_name.strip() else "design_top"
    bit_path = build_dir / f"{stem}.bit"
    bin_path = build_dir / f"{stem}.bin"
    ltx_path = build_dir / f"{stem}.ltx"
    xsa_path = build_dir / f"{stem}.xsa"

    ok_xdc, xdc_cmd = _resolve_xdc_tcl(
        project_dir=project_dir,
        build_dir=build_dir,
    )
    if not ok_xdc:
        return xdc_cmd

    drc_override = ""
    if allow_unconstrained_pins:
        drc_override = (
            "set_property SEVERITY {Warning} [get_drc_checks NSTD-1]\n"
            "set_property SEVERITY {Warning} [get_drc_checks UCIO-1]"
        )

    need_bit = generate_bit or generate_bin or export_xsa
    bin_flag = "-bin_file " if generate_bin else ""

    bit_tcl = f'write_bitstream -force {bin_flag}"{bit_path}"' if need_bit else ""
    cleanup_bit_tcl = f'file delete -force "{bit_path}"' if (need_bit and not generate_bit) else ""

    ltx_tcl = ""
    if generate_ltx:
        ltx_tcl = f"""
set dbg_cores [get_debug_cores -quiet]
if {{[llength $dbg_cores] > 0}} {{
    write_debug_probes -force "{ltx_path}"
    puts "ART_LTX_OK: {ltx_path}"
}} else {{
    puts "ART_LTX_SKIP: No debug cores in design."
}}
"""

    xsa_tcl = ""
    if export_xsa:
        xsa_tcl = f"""
write_hw_platform -fixed -include_bit -force -file "{xsa_path}"
puts "ART_XSA_OK: {xsa_path}"
"""

    tcl_script = f"""
open_checkpoint "{in_dcp}"
{xdc_cmd}
{drc_override}
{bit_tcl}
{ltx_tcl}
{xsa_tcl}
{cleanup_bit_tcl}
exit 0
"""

    vivado_env = get_vivado_env()
    tcl_path = build_dir / "run_bitstream.tcl"
    tcl_path.write_text(tcl_script.strip() + "\n", encoding="utf-8")

    cmd = [vivado_bin, "-mode", "batch", "-nolog", "-nojournal", "-source", str(tcl_path)]
    try:
        res = _run_cmd_pgid(cmd, build_dir, vivado_env, timeout_seconds, pattern_hint="run_bitstream.tcl")
        raw_out = (res.stdout or "") + "\n" + (res.stderr or "")
        log_path.write_text(raw_out, encoding="utf-8")

        generated_items = []
        for label, path in (
            ("Bitstream (.bit)", bit_path),
            ("Linux Binary (.bin)", bin_path),
            ("Debug Probes (.ltx)", ltx_path),
            ("PetaLinux/Vitis Export (.xsa)", xsa_path),
        ):
            if path.is_file():
                size_kb = path.stat().st_size / 1024.0
                generated_items.append(f"  - {label}: {_rel_path(path, project_dir)} ({size_kb:.1f} KB)")

        if not generated_items:
            return _format_vivado_failure("write_bitstream", raw_out, log_path, base_dir=project_dir)

        _, crit_warnings = _extract_vivado_diagnostics(raw_out, project_dir=project_dir)
        report = [
            f"STATUS: PASS - Hardware & PetaLinux artifact generation completed. (Full log: {_rel_path(log_path, project_dir)})",
            "Generated Artifacts:\n" + "\n".join(generated_items),
        ]
        if crit_warnings:
            report.append("Critical Warnings:\n" + "\n".join(f"  {w}" for w in crit_warnings))
        return "\n".join(report)

    except subprocess.TimeoutExpired:
        return f"STATUS: FAIL - `xilinx_write_bitstream` timed out after {timeout_seconds}s."
    except subprocess.CalledProcessError as e:
        err_out = (e.stdout or "") + "\n" + (e.stderr or "")
        log_path.write_text(err_out, encoding="utf-8")
        return _format_vivado_failure("write_bitstream", err_out, log_path, base_dir=project_dir)
def xilinx_get_hw_targets(hw_server_url: str = "127.0.0.1:3121", timeout_seconds: int = 30) -> str:
    """
    (Vivado `get_hw_targets` / `get_hw_devices`): Scans connected JTAG hardware targets
    and AMD/Xilinx FPGA/SoC devices via Vivado Hardware Manager.
    """
    vivado_bin = shutil.which("vivado_lab") or shutil.which("vivado")
    if not vivado_bin:
        return "STATUS: ERROR - Neither 'vivado' nor 'vivado_lab' was found in PATH."

    tcl_script = f"""
open_hw_manager
if {{[catch {{connect_hw_server -url {hw_server_url} -allow_non_jtag}} err]}} {{
    puts "HW_SCAN_ERROR: $err"
    exit 1
}}
set targets [get_hw_targets]
if {{[llength $targets] == 0}} {{
    puts "HW_SCAN_EMPTY: No JTAG hardware targets detected on {hw_server_url}."
    disconnect_hw_server
    close_hw_manager
    exit 0
}}
foreach t $targets {{
    puts "HW_TARGET: $t"
    if {{[catch {{open_hw_target $t}} open_err]}} {{
        puts "  HW_TARGET_ERR: $open_err"
        continue
    }}
    set devices [get_hw_devices]
    foreach d $devices {{
        set part [get_property PART $d]
        puts "  HW_DEVICE: $d (PART=$part)"
    }}
    close_hw_target $t
}}
disconnect_hw_server
close_hw_manager
exit 0
"""

    vivado_env = get_vivado_env()
    with tempfile.TemporaryDirectory(prefix="rtl_hw_scan_") as tmp_dir:
        work_dir = Path(tmp_dir)
        tcl_path = work_dir / "scan_hw.tcl"
        tcl_path.write_text(tcl_script.strip() + "\n", encoding="utf-8")

        cmd = [vivado_bin, "-mode", "batch", "-nolog", "-nojournal", "-source", str(tcl_path)]
        try:
            res = _run_cmd_pgid(cmd, work_dir, vivado_env, timeout_seconds, pattern_hint="scan_hw.tcl")
            raw_out = (res.stdout or "") + "\n" + (res.stderr or "")
            parsed_lines = [
                line.strip()
                for line in raw_out.splitlines()
                if line.strip().startswith(("HW_TARGET:", "HW_DEVICE:", "HW_SCAN_EMPTY:", "HW_TARGET_ERR:"))
            ]
            if not parsed_lines:
                return f"STATUS: PASS - Scan completed, no targets found.\nRaw output:\n{raw_out.strip()[-800:]}"
            return "STATUS: PASS - Hardware scan results:\n" + "\n".join(parsed_lines)

        except subprocess.TimeoutExpired:
            return f"STATUS: FAIL - Hardware scan timed out after {timeout_seconds}s (check hw_server or USB cable)."
        except subprocess.CalledProcessError as e:
            err_out = (e.stdout or "") + "\n" + (e.stderr or "")
            return f"STATUS: FAIL - Hardware scan failed.\nTrace:\n{err_out.strip()[-1000:]}"


def xilinx_get_hw_ilas(
    target_mask: str = "",
    device_mask: str = "",
    ltx_path: str = "",
    hw_server_url: str = "127.0.0.1:3121",
    timeout_seconds: int = 30,
) -> str:
    """
    (Vivado `get_hw_ilas`): Scans a selected Xilinx JTAG target/device for Integrated Logic Analyzer (ILA) cores
    and lists their status and probes.
    """
    vivado_bin = shutil.which("vivado_lab") or shutil.which("vivado")
    if not vivado_bin:
        return "STATUS: ERROR - Neither 'vivado' nor 'vivado_lab' was found in PATH."

    ltx_setup = ""
    if ltx_path and ltx_path.strip():
        resolved_ltx = _resolve_llm_path(ltx_path)
        if not resolved_ltx.is_file():
            return f"STATUS: ERROR - Provided .ltx probes file does not exist: {ltx_path}"
        ltx_setup = f'set_property PROBES.FILE "{resolved_ltx}" $dev'

    target_filter = f"*{target_mask.strip()}*" if target_mask.strip() else "*"
    device_filter = f"*{device_mask.strip()}*" if device_mask.strip() else "*"

    tcl_script = f"""
open_hw_manager
if {{[catch {{connect_hw_server -url {hw_server_url} -allow_non_jtag}} err]}} {{
    puts "ILA_SCAN_ERROR: $err"
    exit 1
}}

set targets [get_hw_targets {target_filter}]
if {{[llength $targets] == 0}} {{
    puts "ILA_SCAN_EMPTY: No JTAG target matched '{target_filter}'."
    disconnect_hw_server
    close_hw_manager
    exit 0
}}

set target [lindex $targets 0]
puts "HW_TARGET: $target"
if {{[catch {{open_hw_target $target}} open_err]}} {{
    puts "ILA_SCAN_ERROR: Failed to open target: $open_err"
    disconnect_hw_server
    close_hw_manager
    exit 1
}}

set devices [get_hw_devices {device_filter}]
if {{[llength $devices] == 0}} {{
    puts "ILA_SCAN_EMPTY: No device matched '{device_filter}' on target."
    close_hw_target $target
    disconnect_hw_server
    close_hw_manager
    exit 0
}}

foreach dev $devices {{
    set part [get_property PART $dev]
    if {{$part eq "arm_dap"}} {{
        continue
    }}
    current_hw_device $dev
    {ltx_setup}
    refresh_hw_device -update_hw_probes false $dev
    puts "HW_DEVICE: $dev (PART=$part)"

    set ilas [get_hw_ilas -of_objects $dev]
    if {{[llength $ilas] == 0}} {{
        puts "  ILA_NONE: No active ILA cores detected on $dev. If .ltx exists, the ILA sampling clock is NOT toggling on hardware (check board XDC clock pin)."
    }} else {{
        foreach ila $ilas {{
            set status [get_property STATUS.CAPTURE_STATUS $ila]
            set depth [get_property CONTROL.DATA_DEPTH $ila]
            set probes [get_hw_probes -of_objects $ila]
            puts "  HW_ILA: $ila (STATUS=$status, DEPTH=$depth, PROBES=[llength $probes])"
            foreach p $probes {{
                set width [get_property WIDTH $p]
                puts "    ILA_PROBE: $p (WIDTH=$width)"
            }}
        }}
    }}
}}

close_hw_target $target
disconnect_hw_server
close_hw_manager
exit 0
"""

    vivado_env = get_vivado_env()
    with tempfile.TemporaryDirectory(prefix="rtl_ila_scan_") as tmp_dir:
        work_dir = Path(tmp_dir)
        tcl_path = work_dir / "scan_ilas.tcl"
        tcl_path.write_text(tcl_script.strip() + "\n", encoding="utf-8")

        cmd = [vivado_bin, "-mode", "batch", "-nolog", "-nojournal", "-source", str(tcl_path)]
        try:
            res = _run_cmd_pgid(cmd, work_dir, vivado_env, timeout_seconds, pattern_hint="scan_ilas.tcl")
            raw_out = (res.stdout or "") + "\n" + (res.stderr or "")
            parsed_lines = [
                line.strip()
                for line in raw_out.splitlines()
                if line.strip().startswith(
                    ("HW_TARGET:", "HW_DEVICE:", "HW_ILA:", "ILA_PROBE:", "ILA_NONE:", "ILA_SCAN_EMPTY:")
                )
            ]
            if not parsed_lines:
                return f"STATUS: PASS - Scan completed, no ILA output parsed.\nRaw output:\n{raw_out.strip()[-800:]}"
            return "STATUS: PASS - ILA scan results:\n" + "\n".join(parsed_lines)

        except subprocess.TimeoutExpired:
            return f"STATUS: FAIL - ILA scan timed out after {timeout_seconds}s."
        except subprocess.CalledProcessError as e:
            err_out = (e.stdout or "") + "\n" + (e.stderr or "")
            return f"STATUS: FAIL - ILA scan failed.\nTrace:\n{err_out.strip()[-1000:]}"
def xilinx_program_hw_devices(
    bit_path: str,
    ltx_path: str = "",
    target_mask: str = "",
    device_mask: str = "",
    hw_server_url: str = "127.0.0.1:3121",
    timeout_seconds: int = 60,
) -> str:
    """
    (Vivado `program_hw_devices`): Programs the target AMD/Xilinx FPGA with `.bit`
    and attaches `.ltx` debug probes (auto-detected alongside `.bit` if `ltx_path` is omitted or mismatched).
    """
    vivado_bin = shutil.which("vivado_lab") or shutil.which("vivado")
    if not vivado_bin:
        return "STATUS: ERROR - Neither 'vivado' nor 'vivado_lab' was found in PATH."

    resolved_bit = _resolve_llm_path(bit_path)
    if not resolved_bit.is_file():
        return f"STATUS: ERROR - Bitstream file not found: {bit_path}"

    # Robust .ltx lookup (supports directory path, filename only, or auto-detection next to .bit)
    resolved_ltx = None
    if ltx_path and ltx_path.strip():
        cand = _resolve_llm_path(ltx_path)
        for trial in (cand, resolved_bit.parent / cand.name, resolved_bit.with_suffix(".ltx")):
            if trial.is_file():
                resolved_ltx = trial.resolve()
                break
    else:
        auto_ltx = resolved_bit.with_suffix(".ltx")
        if auto_ltx.is_file():
            resolved_ltx = auto_ltx.resolve()

    ltx_cmd = (
        f'set_property PROBES.FILE "{resolved_ltx}" $target_dev\n'
        f'set_property FULL_PROBES.FILE "{resolved_ltx}" $target_dev'
        if resolved_ltx
        else ""
    )

    target_filter = f"*{target_mask.strip()}*" if target_mask.strip() else "*"
    device_filter = f"*{device_mask.strip()}*" if device_mask.strip() else "*"

    tcl_script = f"""
open_hw_manager
if {{[catch {{connect_hw_server -url {hw_server_url} -allow_non_jtag}} err]}} {{
    puts "PROG_ERROR: $err"
    exit 1
}}

set targets [get_hw_targets {target_filter}]
if {{[llength $targets] == 0}} {{
    puts "ERROR: No JTAG target matched '{target_filter}' on {hw_server_url}."
    disconnect_hw_server
    close_hw_manager
    exit 1
}}

set target [lindex $targets 0]
puts "HW_TARGET: $target"
open_hw_target $target

set target_dev ""
foreach d [get_hw_devices {device_filter}] {{
    set part [get_property PART $d]
    if {{$part ne "arm_dap"}} {{
        set target_dev $d
        break
    }}
}}

if {{$target_dev eq ""}} {{
    puts "ERROR: No programmable FPGA device matched '{device_filter}' (skipped arm_dap)."
    close_hw_target $target
    disconnect_hw_server
    close_hw_manager
    exit 1
}}

current_hw_device $target_dev
set_property PROGRAM.FILE "{resolved_bit}" $target_dev
{ltx_cmd}

program_hw_devices $target_dev
refresh_hw_device $target_dev

set done_pin [get_property REGISTER.CONFIG_STATUS.BIT14_DONE_PIN $target_dev]
puts "PROG_DEVICE: $target_dev (PART=[get_property PART $target_dev], DONE_PIN=$done_pin)"

set ilas [get_hw_ilas -of_objects $target_dev]
puts "PROG_DETECTED_ILAS: [llength $ilas]"
foreach ila $ilas {{
    puts "  HW_ILA: $ila (STATUS=[get_property STATUS.CAPTURE_STATUS $ila])"
}}

close_hw_target $target
disconnect_hw_server
close_hw_manager
exit 0
"""

    vivado_env = get_vivado_env()
    with tempfile.TemporaryDirectory(prefix="rtl_hw_prog_") as tmp_dir:
        work_dir = Path(tmp_dir)
        tcl_path = work_dir / "program_hw.tcl"
        tcl_path.write_text(tcl_script.strip() + "\n", encoding="utf-8")

        cmd = [vivado_bin, "-mode", "batch", "-nolog", "-nojournal", "-source", str(tcl_path)]
        try:
            res = _run_cmd_pgid(cmd, work_dir, vivado_env, timeout_seconds, pattern_hint="program_hw.tcl")
            raw_out = (res.stdout or "") + "\n" + (res.stderr or "")
            parsed = [
                line.strip()
                for line in raw_out.splitlines()
                if line.strip().startswith(("HW_TARGET:", "PROG_DEVICE:", "PROG_DETECTED_ILAS:", "HW_ILA:"))
            ]
            ltx_note = f" (with probes: {_rel_path(resolved_ltx)})" if resolved_ltx else " (no .ltx probes attached)"
            return (
                f"STATUS: PASS - FPGA programmed successfully with '{_rel_path(resolved_bit)}'{ltx_note}.\n"
                + "\n".join(parsed)
            )
        except subprocess.TimeoutExpired:
            return f"STATUS: FAIL - `xilinx_program_hw_devices` timed out after {timeout_seconds}s."
        except subprocess.CalledProcessError as e:
            err_out = (e.stdout or "") + "\n" + (e.stderr or "")
            return _format_vivado_failure("program_hw_devices", err_out, tcl_path)
def xilinx_run_hw_ila(
    ltx_path: str = "",
    trigger_conditions: str = "",
    trigger_immediate: bool = False,
    trigger_position: int = 16,
    ila_name: str = "hw_ila_1",
    target_mask: str = "",
    device_mask: str = "",
    hw_server_url: str = "127.0.0.1:3121",
    wait_timeout_sec: int = 10,
    max_rows: int = 40,
) -> str:
    """
    (Vivado `run_hw_ila` / `wait_on_hw_ila` / `upload_hw_ila_data`): Arms an ILA core on hardware,
    waits for trigger (or captures immediately), uploads the sample buffer, and formats an ASCII waveform table.
    """
    vivado_bin = shutil.which("vivado_lab") or shutil.which("vivado")
    if not vivado_bin:
        return "STATUS: ERROR - Neither 'vivado' nor 'vivado_lab' was found in PATH."

    ltx_cmd = ""
    if ltx_path and ltx_path.strip():
        resolved_ltx = _resolve_llm_path(ltx_path)
        if not resolved_ltx.is_file():
            return f"STATUS: ERROR - Debug probes (.ltx) file not found: {ltx_path}"
        ltx_cmd = f'set_property PROBES.FILE "{resolved_ltx}" $target_dev'

    # Parse trigger conditions (e.g., "enable_IBUF == 1, count_reg == 4'h5")
    trig_tcl_lines = ["reset_hw_ila -trigger [get_hw_ilas $ila]"]
    if trigger_immediate:
        trig_tcl_lines.append("set_property CONTROL.TRIGGER_CONDITION ALWAYS [get_hw_ilas $ila]")
        trig_tcl_lines.append("set run_flags {-trigger_now}")
    else:
        trig_tcl_lines.append("set_property CONTROL.TRIGGER_CONDITION AND [get_hw_ilas $ila]")
        trig_tcl_lines.append(f"set_property CONTROL.TRIGGER_POSITION {trigger_position} [get_hw_ilas $ila]")
        trig_tcl_lines.append('set run_flags ""')
        if trigger_conditions and trigger_conditions.strip():
            for cond in trigger_conditions.split(","):
                cond = cond.strip()
                if not cond:
                    continue
                m = re.match(r"^([a-zA-Z0-9_./\[\]*]+)\s*(==|!=|<|>|<=|>=)\s*(.+)$", cond)
                if not m:
                    return f"STATUS: ERROR - Invalid trigger condition syntax: '{cond}'. Expected format: 'probe_name == value'."
                p_pat, op, val = m.group(1), m.group(2), m.group(3).strip()
                trig_tcl_lines.append(
                    f'set matched_p [get_hw_probes -of_objects $ila "*{p_pat}*"]\n'
                    f'if {{[llength $matched_p] == 0}} {{ puts "ERROR: Trigger probe \'*{p_pat}*\' not found in ILA."; exit 1 }}\n'
                    f'set_property TRIGGER_COMPARE_VALUE "{op}{val}" [lindex $matched_p 0]'
                )

    trig_block = "\n".join(trig_tcl_lines)
    target_filter = f"*{target_mask.strip()}*" if target_mask.strip() else "*"
    device_filter = f"*{device_mask.strip()}*" if device_mask.strip() else "*"

    with tempfile.TemporaryDirectory(prefix="rtl_ila_cap_") as tmp_dir:
        work_dir = Path(tmp_dir)
        csv_path = work_dir / "ila_capture.csv"
        tcl_path = work_dir / "capture_ila.tcl"

        tcl_script = f"""
open_hw_manager
if {{[catch {{connect_hw_server -url {hw_server_url} -allow_non_jtag}} err]}} {{
    puts "ILA_CAP_ERROR: $err"
    exit 1
}}

set targets [get_hw_targets {target_filter}]
if {{[llength $targets] == 0}} {{
    puts "ERROR: No JTAG target matched '{target_filter}'."
    disconnect_hw_server
    close_hw_manager
    exit 1
}}

set target [lindex $targets 0]
open_hw_target $target

set target_dev ""
foreach d [get_hw_devices {device_filter}] {{
    if {{[get_property PART $d] ne "arm_dap"}} {{
        set target_dev $d
        break
    }}
}}
if {{$target_dev eq ""}} {{
    puts "ERROR: No FPGA device matched '{device_filter}'."
    close_hw_target $target
    disconnect_hw_server
    close_hw_manager
    exit 1
}}

current_hw_device $target_dev
{ltx_cmd}
refresh_hw_device -update_hw_probes false $target_dev

set ilas [get_hw_ilas -of_objects $target_dev "*{ila_name}*"]
if {{[llength $ilas] == 0}} {{
    set ilas [get_hw_ilas -of_objects $target_dev]
}}
if {{[llength $ilas] == 0}} {{
    puts "ERROR: No ILA cores detected on $target_dev (verify bitstream is loaded and ILA clock is toggling)."
    close_hw_target $target
    disconnect_hw_server
    close_hw_manager
    exit 1
}}

set ila [lindex $ilas 0]
puts "CAP_ILA: $ila (DEPTH=[get_property CONTROL.DATA_DEPTH $ila])"

{trig_block}

if {{$run_flags eq "-trigger_now"}} {{
    run_hw_ila -trigger_now $ila
}} else {{
    run_hw_ila $ila
}}

wait_on_hw_ila -timeout {wait_timeout_sec} $ila
set cap_status [get_property STATUS.CAPTURE_STATUS $ila]
puts "CAP_STATUS: $cap_status"

if {{$cap_status ne "FULL"}} {{
    puts "CAP_TIMEOUT: ILA did not trigger within {wait_timeout_sec}s (STATUS=$cap_status). Check if clock is toggling or use trigger_immediate=True."
    close_hw_target $target
    disconnect_hw_server
    close_hw_manager
    exit 0
}}

set data [upload_hw_ila_data $ila]
write_hw_ila_data -csv_file -force "{csv_path}" $data
puts "CAP_CSV_WRITTEN: ila_capture.csv"

close_hw_target $target
disconnect_hw_server
close_hw_manager
exit 0
"""

        tcl_path.write_text(tcl_script.strip() + "\n", encoding="utf-8")
        vivado_env = get_vivado_env()
        cmd = [vivado_bin, "-mode", "batch", "-nolog", "-nojournal", "-source", str(tcl_path)]

        try:
            res = _run_cmd_pgid(cmd, work_dir, vivado_env, wait_timeout_sec + 25, pattern_hint="capture_ila.tcl")
            raw_out = (res.stdout or "") + "\n" + (res.stderr or "")

            for line in raw_out.splitlines():
                if line.strip().startswith("CAP_TIMEOUT:"):
                    return f"STATUS: FAIL - {line.strip()}"

            if not csv_path.is_file():
                return _format_vivado_failure("run_hw_ila", raw_out, tcl_path)

            # Format captured CSV into a concise Markdown table and ASCII waveform for the agent
            csv_lines = [l.strip() for l in csv_path.read_text(encoding="utf-8", errors="ignore").splitlines() if l.strip()]
            if len(csv_lines) < 2:
                return "STATUS: PASS - ILA triggered, but captured CSV buffer was empty."

            header_cols = [c.strip() for c in csv_lines[0].split(",")]
            # Skip Vivado radix metadata row if present (e.g., "Radix - Unsigned")
            data_start = 2 if len(csv_lines) > 2 and csv_lines[1].startswith("Radix") else 1
            sample_rows = csv_lines[data_start : data_start + max_rows]

            md_table = [
                "| " + " | ".join(header_cols) + " |",
                "| " + " | ".join("---" for _ in header_cols) + " |",
            ]
            for row in sample_rows:
                cols = [c.strip() for c in row.split(",")]
                md_table.append("| " + " | ".join(cols) + " |")
            parsed_rows = [[c.strip() for c in row.split(",")] for row in sample_rows]
            ascii_wave = _render_ila_ascii_waveform(header_cols, parsed_rows, max_samples=24)

            total_samples = len(csv_lines) - data_start
            return (
                f"STATUS: PASS - Captured {total_samples} ILA samples (showing first {len(sample_rows)} cycles):\n\n"
                f"{ascii_wave}\n\n"
                + "\n".join(md_table)
            )
        except subprocess.TimeoutExpired:
            return f"STATUS: FAIL - `xilinx_run_hw_ila` timed out after {wait_timeout_sec + 25}s."
        except subprocess.CalledProcessError as e:
            err_out = (e.stdout or "") + "\n" + (e.stderr or "")
            return _format_vivado_failure("run_hw_ila", err_out, tcl_path)
def xilinx_reset_run(work_dir: str = ".") -> str:
    """
    (Vivado `reset_run` equivalent): Safely removes all generated build checkpoints, reports,
    logs, and bitstream/XSA artifacts inside `<work_dir>/build/` while preserving all RTL (.v/.sv)
    and constraint (.xdc) source files.
    """
    project_dir = _resolve_llm_path(work_dir)
    if not project_dir.is_dir():
        return f"STATUS: ERROR - Directory does not exist: {work_dir}"

    build_dir = project_dir / "build"
    if not build_dir.exists():
        return f"STATUS: PASS - Build directory '{_rel_path(build_dir, project_dir)}' does not exist; project is already clean."

    removed_count = 0
    for item in build_dir.iterdir():
        if item.is_dir():
            shutil.rmtree(item, ignore_errors=True)
            removed_count += 1
        else:
            item.unlink(missing_ok=True)
            removed_count += 1

    return (
        f"STATUS: PASS - Reset build run complete. Removed {removed_count} generated item(s) from '{_rel_path(build_dir, project_dir)}'.\n"
        "All RTL (.v/.sv) and XDC source files were preserved. Ready for Step 1 (`xilinx_synth_design`)."
    )


def _render_ila_ascii_waveform(header_cols: list[str], rows: list[list[str]], max_samples: int = 32) -> str:
    """
    Renders captured ILA CSV samples as a compact Unicode digital timing diagram
    (1-bit signals with rising/falling edges, multi-bit buses with value transitions).
    """
    if not header_cols or not rows:
        return ""

    # Skip Vivado metadata columns ("Sample in Buffer", "Sample in Window", "TRIGGER")
    skip_prefixes = ("sample in ", "trigger")
    sig_indices = [
        i for i, name in enumerate(header_cols)
        if not name.lower().startswith(skip_prefixes)
    ]
    if not sig_indices:
        return ""

    trimmed_rows = rows[:max_samples]
    n_samples = len(trimmed_rows)

    # Shorten long hierarchical probe names to the leaf segment (e.g., u_dut/count_reg[3:0] -> count_reg[3:0])
    short_names = [header_cols[i].split("/")[-1] for i in sig_indices]
    label_width = max(max((len(s) for s in short_names), default=6), 6)

    # Sample index axis (every 4 clock cycles)
    tick_line = " " * (label_width + 3)
    for idx in range(n_samples):
        if idx % 4 == 0:
            lbl = str(idx)
            tick_line += lbl.ljust(4)
        elif idx % 4 > 0 and len(tick_line) < label_width + 3 + (idx + 1) * 4:
            pass
    tick_line = tick_line[: label_width + 3 + n_samples * 4]
    sep_line = "-" * label_width + "-+-" + "-" * (n_samples * 4)

    lines = [tick_line, sep_line]

    for col_idx, sig_name in zip(sig_indices, short_names):
        vals = [r[col_idx].strip() if col_idx < len(r) else "x" for r in trimmed_rows]
        # Detect single-bit signals (all values in 0/1/x/z) vs multi-bit buses
        is_single_bit = all(v.lower() in ("0", "1", "x", "z") for v in vals)

        wave_chars = []
        prev = None
        for v in vals:
            if is_single_bit:
                bit = v.lower()
                if bit == "1":
                    wave_chars.append("╱▔▔▔" if prev == "0" else "▔▔▔▔")
                elif bit == "0":
                    wave_chars.append("╲▁▁▁" if prev == "1" else "▁▁▁▁")
                else:
                    wave_chars.append("xxxx")
                prev = bit
            else:
                # Multi-bit bus (e.g., hex/dec)
                disp = v[:3]
                if prev is None:
                    wave_chars.append(f"={disp}".ljust(4, "="))
                elif v != prev:
                    wave_chars.append(f"╳{disp}".ljust(4, "="))
                else:
                    wave_chars.append("====")
                prev = v

        lines.append(f"{sig_name.ljust(label_width)} | " + "".join(wave_chars))

    return "```text\n" + "\n".join(lines) + "\n```"


if __name__ == "__main__":
    url = sys.argv[1] if len(sys.argv) > 1 else "127.0.0.1:3121"
    print(xilinx_get_hw_targets(hw_server_url=url))
