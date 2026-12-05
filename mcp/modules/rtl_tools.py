"""
================================================================================
DESC:   Single-Source-of-Truth (SSoT) hardware verification engine shared across
        the MCP server and the tuning/auditing pipeline.
        Supports selectable `toolkit`:
          - "verilator" : Fast (~50ms) static RTL synthesis lint check
          - "vivado"    : Full Xilinx Vivado XSIM / Cocotb simulation (PGID safe)
          - "both"      : Verilator lint gate followed by Vivado XSIM (default)
================================================================================
"""

import os
import re as regex
import shutil
import subprocess
import sys
from pathlib import Path

import process_utils
from path_utils import resolve_llm_path
from config import (
    DEFAULT_INC_PATH,
    DEFAULT_LIB_PATH,
    DEFAULT_SIM_TIMEOUT,
    DEFAULT_TIMESCALE,
    IGNORED_TB_ARTIFACT,
    MAX_SIM_RUN_TIME,
    MCP_SIM_TIMEOUT,
    UNISIMS_LIB,
)



XILINX_PRIMITIVES_RE = regex.compile(
    r"\b(BUFG|BUFGCE|IBUF|OBUF|IOBUF|MMCME2_BASE|MMCME2_ADV|PLLE2_BASE|"
    r"DSP48E1|DSP48E2|RAMB18E1|RAMB36E1|IDDR|ODDR|ISERDESE2|OSERDESE2)\b"
)


def get_vivado_env(lib_path: str = DEFAULT_LIB_PATH, inc_path: str = DEFAULT_INC_PATH) -> dict:
    """Prepares Linux C/GLIBC library environment variables required by Xilinx Vivado."""
    vivado_env = os.environ.copy()
    vivado_env["LIBRARY_PATH"] = f"{lib_path}:{vivado_env.get('LIBRARY_PATH', '')}".strip(":")
    vivado_env["C_INCLUDE_PATH"] = f"{inc_path}:{vivado_env.get('C_INCLUDE_PATH', '')}".strip(":")
    return vivado_env


def _run_cmd_pgid(
    cmd: list[str],
    work_dir: Path,
    env: dict,
    timeout_sec: int,
    pattern_hint: str = ""
) -> subprocess.CompletedProcess:
    """Runs a subprocess in an isolated process group (PGID) and kills the entire tree on timeout."""
    proc = subprocess.Popen(
        cmd,
        cwd=str(work_dir),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout_sec)
        if proc.returncode != 0:
            raise subprocess.CalledProcessError(proc.returncode, cmd, output=stdout, stderr=stderr)
        return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)
    except subprocess.TimeoutExpired:
        process_utils.kill_pid_tree(proc.pid, pattern_hint=pattern_hint)
        try:
            proc.communicate(timeout=2)
        except Exception:
            pass
        raise


def _write_xsim_tcl_batch(work_dir: Path, snapshot_name: str) -> Path:
    """Creates a bounded TCL batch script so xsimk cannot spin indefinitely on hung testbenches."""
    tcl_path = work_dir / f"{snapshot_name}_run.tcl"
    tcl_path.write_text(f"run {MAX_SIM_RUN_TIME}\nquit\n", encoding="utf-8")
    return tcl_path


def _get_tb_top_module(tb_path: Path) -> str:
    """Parses the testbench file to extract its TOP module name."""
    module_regex = regex.compile(r"^\s*module\s+([a-zA-Z_][a-zA-Z0-9_]*)")
    try:
        with open(tb_path, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                clean_line = line.split("//")[0].strip()
                match = module_regex.match(clean_line)
                if match:
                    return match.group(1)
    except Exception:
        pass
    return tb_path.stem


def _cleanup_vivado_artifacts(work_dir: Path, snapshot_name: str) -> None:
    """Removes temporary Vivado simulation snapshots, waveforms, TCL batch files, and log clutter."""
    xsim_dir = work_dir / "xsim.dir"
    if xsim_dir.exists():
        shutil.rmtree(xsim_dir, ignore_errors=True)

    for artifact in (work_dir / f"{snapshot_name}.wdb", work_dir / f"{snapshot_name}_run.tcl"):
        if artifact.exists():
            artifact.unlink(missing_ok=True)

    for junk_ext in ("*.vcd", "*.jou", "*.log", "*.pb"):
        for junk_file in work_dir.glob(junk_ext):
            try:
                junk_file.unlink()
            except Exception:
                pass
# modules/xilinx_tools.py - PART 2 OF 4 (Paste directly below Part 1)

def run_verilator_lint(
    rtl_file: Path,
    sandbox_dir: Path,
    top_module: str = "",
    timeout_seconds: int = 15
) -> tuple[bool, str]:
    """
    Runs a fast (~50ms) static synthesis lint check on `rtl_file` using Verilator.
    Enforces critical FPGA synthesis rules (LATCH, WIDTHTRUNC, BLKSEQ, MULTIDRIVEN, COMBDLY).
    """
    if shutil.which("verilator") is None:
        return True, ""

    if not rtl_file.is_file():
        return False, f"RTL file not found for Verilator lint: {rtl_file.name}"

    rtl_text = rtl_file.read_text(encoding="utf-8", errors="ignore")
    if XILINX_PRIMITIVES_RE.search(rtl_text):
        return True, ""

    resolved_top = top_module.strip() or rtl_file.stem
    cmd = [
        "verilator",
        "--lint-only",
        "-sv",
        "-Wno-fatal",
        "-Werror-LATCH",
        "-Werror-WIDTHTRUNC",
        "-Werror-BLKSEQ",
        "-Werror-MULTIDRIVEN",
        "-Werror-COMBDLY",
        f"-I{sandbox_dir.resolve()}",
        "--top-module",
        resolved_top,
        str(rtl_file.resolve()),
    ]

    try:
        res = subprocess.run(
            cmd,
            cwd=str(sandbox_dir.resolve()),
            capture_output=True,
            text=True,
            timeout=timeout_seconds
        )
    except subprocess.TimeoutExpired:
        return False, f"Verilator lint timed out after {timeout_seconds}s"
    except Exception as e:
        return False, f"Verilator execution error: {e}"

    if res.returncode == 0:
        return True, ""

    raw_diag = (res.stdout or "") + "\n" + (res.stderr or "")
    err_lines = [
        line.strip()
        for line in raw_diag.splitlines()
        if line.strip().startswith("%Error") or "%Warning-" in line
    ]
    summary = "\n".join(err_lines[:5]) if err_lines else raw_diag.strip()[:500]
    return False, f"[Verilator Lint]\n{summary}"


def _run_cocotb_suite(
    tb_file: Path,
    sandbox_dir: Path,
    all_verilog_sources: list[str],
    default_toplevel: str,
    timeout_seconds: int,
    sim: str = "icarus"
) -> tuple[bool, str]:
    """
    Executes a native CVDP Cocotb/pytest harness (parsing `src/.env` if present).
    Returns `(passed: bool, diagnostic_log: str)`.
    """
    vivado_env = get_vivado_env()
    src_dir = tb_file.parent.resolve()
    rundir = sandbox_dir / "cocotb_rundir"
    rundir.mkdir(parents=True, exist_ok=True)

    env_file = src_dir / ".env"
    dotenv_vars: dict[str, str] = {}
    if env_file.is_file():
        for line in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                dotenv_vars[k.strip()] = v.strip()

    mapped_sources: list[str] = []
    if "VERILOG_SOURCES" in dotenv_vars:
        for raw_src in dotenv_vars["VERILOG_SOURCES"].split():
            rel = raw_src.removeprefix("/code/")
            candidate_rel = sandbox_dir / rel
            candidate_flat = sandbox_dir / Path(rel).name
            if candidate_rel.is_file():
                mapped_sources.append(str(candidate_rel.resolve()))
            elif candidate_flat.is_file():
                mapped_sources.append(str(candidate_flat.resolve()))
    if not mapped_sources:
        mapped_sources = all_verilog_sources

    env_vars = vivado_env.copy()
    env_vars.update(dotenv_vars)
    env_vars["VERILOG_SOURCES"] = " ".join(mapped_sources)
    env_vars.setdefault("TOPLEVEL_LANG", "verilog")
    env_vars.setdefault("TOPLEVEL", default_toplevel)
    env_vars.setdefault("MODULE", f"test_{default_toplevel}")
    env_vars["SIM"] = sim
    env_vars["PYTHONPATH"] = f"{src_dir}:{env_vars.get('PYTHONPATH', '')}".strip(":")

    cmd = [sys.executable, "-m", "pytest", "-v", "-s", "-o", f"cache_dir={rundir}/.cache", str(tb_file.resolve())]
    try:
        res = _run_cmd_pgid(cmd, rundir, env_vars, timeout_seconds, pattern_hint=tb_file.stem)
        combined = (res.stdout or "") + "\n" + (res.stderr or "")
        if "[ERROR]" in combined or "TEST FAIL" in combined or "AssertionError" in combined:
            tail = "\n".join(combined.splitlines()[-35:])
            return False, tail
        return True, combined
    except subprocess.TimeoutExpired:
        return False, f"Cocotb simulation timed out after {timeout_seconds}s"
    except subprocess.CalledProcessError as e:
        raw_err = (e.stdout or "") + "\n" + (e.stderr or "")
        tail = "\n".join(raw_err.splitlines()[-35:])
        return False, tail or "Cocotb/pytest execution failed"
# modules/xilinx_tools.py - PART 3 OF 4 (Paste directly below Part 2)

# ========================================================================
# 1. MCP SERVER ENTRYPOINT (Returns full diagnostic string for Goose LLM)
# ========================================================================
def run_vivado_simulation(
    tb_filename: str = "",
    rtl_filename: str = "",
    module_mask: str = "",
    toolkit: str = "both"
) -> str:
    """
    Unified MCP tool entrypoint supporting `toolkit` = 'verilator' | 'vivado' | 'both'.
    If `tb_filename` is omitted or empty, runs static synthesis lint (Verilator)
    and full RTL compilation + elaboration (`xvlog` + `xelab`) without testbench simulation.
    """
    selected_toolkit = str(toolkit or "both").strip().lower()
    if selected_toolkit not in ("vivado", "verilator", "both"):
        return f"STATUS: ERROR - Invalid toolkit '{toolkit}'. Allowed values: 'both', 'verilator', 'vivado'."

    rtl_file = resolve_llm_path(rtl_filename) if rtl_filename and str(rtl_filename).strip() else Path("")
    if not rtl_filename or not rtl_file.is_file():
        return f"STATUS: ERROR - Provided RTL file does not exist: {rtl_filename}"

    work_dir = rtl_file.parent.resolve()
    has_tb = bool(tb_filename and str(tb_filename).strip())
    tb_file = (
        resolve_llm_path(str(work_dir / tb_filename))
        if has_tb and not Path(tb_filename).is_absolute()
        else (resolve_llm_path(tb_filename) if has_tb else Path(""))
    )

    if has_tb and not tb_file.is_file():
        return f"STATUS: ERROR - Provided testbench file does not exist: {tb_filename}"


    if has_tb and tb_file.suffix == ".py":
        all_hdl = [
            str(f.resolve())
            for ext in ("*.sv", "*.v")
            for f in work_dir.rglob(ext)
            if f.name != IGNORED_TB_ARTIFACT
        ]
        ok, sim_log = _run_cocotb_suite(
            tb_file=tb_file,
            sandbox_dir=work_dir,
            all_verilog_sources=all_hdl,
            default_toplevel=rtl_file.stem,
            timeout_seconds=MCP_SIM_TIMEOUT
        )
        if ok:
            return (
                "TESTBENCH_STATUS: PASS - All Cocotb testbench assertions passed! "
                "Do NOT call run_vivado_simulation again. Output the final code block immediately.\n"
                f"Simulation Log:\n{sim_log[-1500:]}"
            )
        return f"TESTBENCH_STATUS: FAIL - Cocotb simulation assertions failed.\nSimulation Log:\n{sim_log}"

    if selected_toolkit in ("verilator", "both"):
        lint_ok, lint_err = run_verilator_lint(
            rtl_file=rtl_file,
            sandbox_dir=work_dir,
            top_module=rtl_file.stem,
            timeout_seconds=15
        )
        if not lint_ok:
            return f"STATUS: FAIL - Static synthesis lint failed.\n{lint_err}"
        if selected_toolkit == "verilator":
            return "STATUS: PASS - Verilator static synthesis lint passed (0 errors)."

    all_hdl_files = [
        str(f.resolve())
        for ext in ("*.sv", "*.v")
        for f in work_dir.rglob(ext)
        if f.name != IGNORED_TB_ARTIFACT
    ]

    resolved_mask = module_mask.strip() or rtl_file.stem
    snapshot_name = f"{resolved_mask}_snapshot"
    vivado_env = get_vivado_env()
    _cleanup_vivado_artifacts(work_dir, snapshot_name)

    # Compile-only + elaboration mode when no testbench is provided
    if not has_tb:
        rtl_top = _get_tb_top_module(rtl_file)
        try:
            _run_cmd_pgid(["xvlog", "-sv", "-log", "/dev/null"] + all_hdl_files, work_dir, vivado_env, MCP_SIM_TIMEOUT)
            _run_cmd_pgid(
                [
                    "xelab", "-log", "/dev/null", "-top", rtl_top,
                    "-snapshot", snapshot_name, "-L", UNISIMS_LIB
                ],
                work_dir, vivado_env, MCP_SIM_TIMEOUT, pattern_hint=snapshot_name
            )
            return (
                f"STATUS: PASS - RTL compilation (xvlog) and elaboration (xelab) for top module '{rtl_top}' "
                "succeeded with 0 errors (no testbench provided)."
            )
        except subprocess.TimeoutExpired:
            return f"STATUS: FAIL - Vivado compilation timed out after {MCP_SIM_TIMEOUT}s."
        except subprocess.CalledProcessError as e:
            error_log = (e.stdout or "") + "\n" + (e.stderr or "")
            return f"STATUS: FAIL - Vivado RTL compilation/elaboration failed.\nCompiler Trace:\n{error_log.strip()}"
        finally:
            process_utils.kill_pid_tree(None, pattern_hint=snapshot_name)
            _cleanup_vivado_artifacts(work_dir, snapshot_name)

    top_module = _get_tb_top_module(tb_file)
    tcl_batch = _write_xsim_tcl_batch(work_dir, snapshot_name)
    try:
        _run_cmd_pgid(["xvlog", "-sv", "-log", "/dev/null"] + all_hdl_files, work_dir, vivado_env, MCP_SIM_TIMEOUT)
        _run_cmd_pgid(
            [
                "xelab", "-log", "/dev/null", "-top", top_module,
                "-snapshot", snapshot_name, "-L", UNISIMS_LIB
            ],
            work_dir, vivado_env, MCP_SIM_TIMEOUT, pattern_hint=snapshot_name
        )
        sim_res = _run_cmd_pgid(
            ["xsim", "-log", "/dev/null", snapshot_name, "-tclbatch", str(tcl_batch)],
            work_dir, vivado_env, MCP_SIM_TIMEOUT, pattern_hint=snapshot_name
        )

        combined_output = sim_res.stdout + sim_res.stderr
        if "FAIL" in combined_output or "ERROR" in combined_output:
            vcd_trace = _extract_vcd_waveform_summary(work_dir, max_cycles=35)
            return (
                f"TESTBENCH_STATUS: FAIL - Simulation completed but assertions failed.\n"
                f"Simulation Log:\n{sim_res.stdout.strip()}{vcd_trace}"
            )

        if "PASS" not in combined_output:
            vcd_trace = _extract_vcd_waveform_summary(work_dir, max_cycles=35)
            return (
                f"TESTBENCH_STATUS: FAIL - Simulation reached {MAX_SIM_RUN_TIME} limit without printing PASS or calling $finish. "
                f"Note: XSIM runs for a fixed {MAX_SIM_RUN_TIME} window—if simulating a slow clock divider, override its parameter "
                f"(e.g., `#(.DIV_MAX(10))`) on the DUT instance in the testbench instead of increasing `#delay`.\n"
                f"Simulation Log:\n{sim_res.stdout.strip()}{vcd_trace}"
            )

        return (
            "TESTBENCH_STATUS: PASS - All testbench assertions passed! "
            "Do NOT call run_vivado_simulation again. Output the final code block immediately.\n"
            f"Simulation Log:\n{sim_res.stdout}"
        )

    except subprocess.TimeoutExpired:
        return (
            f"TESTBENCH_STATUS: FAIL - Vivado simulation timed out after {MCP_SIM_TIMEOUT}s (killed hung xsimk process). "
            "Your RTL likely entered an infinite loop or failed to assert completion/handshake signals."
        )
    except subprocess.CalledProcessError as e:
        error_log = (e.stdout or "") + "\n" + (e.stderr or "")
        return f"TESTBENCH_STATUS: FAIL - Vivado pipeline crashed during execution.\nCompiler Trace:\n{error_log.strip()}"
    finally:
        process_utils.kill_pid_tree(None, pattern_hint=snapshot_name)
        _cleanup_vivado_artifacts(work_dir, snapshot_name)
# modules/xilinx_tools.py - PART 4 OF 4 (Paste directly below Part 3)

# ========================================================================
# 2. TUNING / AUDITOR ENTRYPOINT (Returns `(status, fail_reason)` tuple)
# ========================================================================
def _prepare_and_collect_sources(
    sandbox_dir: Path,
    target_filename: str,
    tb_filename: str,
    clean_rtl_code: str
) -> tuple[Path, list[str]]:
    rtl_stem = Path(target_filename).stem
    existing_rtl = list(sandbox_dir.rglob(f"{rtl_stem}.v")) + list(sandbox_dir.rglob(f"{rtl_stem}.sv"))
    existing_rtl = [f for f in existing_rtl if f.name != tb_filename]

    if existing_rtl:
        actual_rtl_file = next(iter(existing_rtl))
        if actual_rtl_file.parent != sandbox_dir:
            dest_path = sandbox_dir / actual_rtl_file.name
            shutil.move(str(actual_rtl_file), str(dest_path))
            actual_rtl_file = dest_path
    else:
        actual_rtl_file = sandbox_dir / target_filename
        actual_rtl_file.write_text(clean_rtl_code, encoding="utf-8")

    seen_sources = set()
    all_verilog_sources = []
    for ext in ["**/*.v", "**/*.sv"]:
        for f_path in sandbox_dir.rglob(ext):
            abs_path = str(f_path.resolve())
            if f_path.name != IGNORED_TB_ARTIFACT and abs_path not in seen_sources:
                all_verilog_sources.append(abs_path)
                seen_sources.add(abs_path)

    return actual_rtl_file, all_verilog_sources


def run_hardware_verification(
    sandbox_dir: Path,
    module_name: str,
    target_filename: str,
    tb_filename: str,
    clean_rtl_code: str,
    raw_agent_output: str = "",
    timeout_seconds: int = DEFAULT_SIM_TIMEOUT,
    toolkit: str = "both"
) -> tuple[str, str]:
    """
    Auditor & sample verifier entrypoint returning `(status: "PASS" | "FAIL", fail_reason: str)`.
    """
    selected_toolkit = str(toolkit or "both").strip().lower()
    if selected_toolkit not in ("vivado", "verilator", "both"):
        selected_toolkit = "both"

    actual_rtl_file, all_verilog_sources = _prepare_and_collect_sources(
        sandbox_dir, target_filename, tb_filename, clean_rtl_code
    )
    vivado_env = get_vivado_env()

    if selected_toolkit in ("verilator", "both"):
        lint_ok, lint_err = run_verilator_lint(
            rtl_file=actual_rtl_file,
            sandbox_dir=sandbox_dir,
            top_module=actual_rtl_file.stem,
            timeout_seconds=min(15, timeout_seconds)
        )
        if not lint_ok:
            return "FAIL", lint_err.replace("\n", " ")
        if selected_toolkit == "verilator":
            return "PASS", ""

    if tb_filename.endswith(".py"):
        tb_path = (sandbox_dir / tb_filename).resolve()
        if not tb_path.is_file():
            return "FAIL", f"Cocotb runner not found: {tb_filename}"
        ok, diag = _run_cocotb_suite(
            tb_file=tb_path,
            sandbox_dir=sandbox_dir.resolve(),
            all_verilog_sources=all_verilog_sources,
            default_toplevel=actual_rtl_file.stem,
            timeout_seconds=timeout_seconds
        )
        if ok:
            return "PASS", ""
        first_err = next(
            (l.strip() for l in diag.splitlines() if "AssertionError" in l or "[ERROR]" in l or "FAILED" in l),
            "Cocotb assertion error"
        )
        return "FAIL", first_err

    tb_path = sandbox_dir / tb_filename
    if not tb_path.is_file():
        return "FAIL", f"Testbench file not found: {tb_filename}"

    top_tb_name = _get_tb_top_module(tb_path)
    snapshot_name = f"{module_name}_snap"
    tcl_batch = _write_xsim_tcl_batch(sandbox_dir.resolve(), snapshot_name)

    try:
        _run_cmd_pgid(["xvlog", "-sv", "-log", "/dev/null"] + all_verilog_sources, sandbox_dir.resolve(), vivado_env, timeout_seconds)
        _run_cmd_pgid(
            [
                "xelab",
                "-log", "/dev/null",
                "-top", top_tb_name,
                "-snapshot", snapshot_name,
                "-L", UNISIMS_LIB,
                "-timescale", DEFAULT_TIMESCALE
            ],
            sandbox_dir.resolve(), vivado_env, timeout_seconds, pattern_hint=snapshot_name
        )
        sim_res = _run_cmd_pgid(
            ["xsim", "-log", "/dev/null", snapshot_name, "-tclbatch", str(tcl_batch)],
            sandbox_dir.resolve(), vivado_env, timeout_seconds, pattern_hint=snapshot_name
        )

        if "FAIL" not in sim_res.stdout and "FAIL" not in sim_res.stderr:
            return "PASS", ""

        fail_lines = [
            l.strip()
            for l in (sim_res.stdout + "\n" + sim_res.stderr).splitlines()
            if "FAIL" in l or "Expected" in l or "Observed" in l
        ]
        reason = " | ".join(fail_lines[:3]) if fail_lines else "Testbench reported FAIL flag"
        return "FAIL", reason

    except subprocess.CalledProcessError as e:
        cmd_name = next(iter(e.cmd)) if isinstance(e.cmd, list) and e.cmd else "Vivado"
        raw_err = (e.stdout or "") + "\n" + (e.stderr or "")
        err_lines = [
            l.strip() for l in raw_err.splitlines()
            if not l.strip().startswith("WARNING:")
            and ("ERROR:" in l or "%Error" in l)
        ]
        detail = next(iter(err_lines)) if err_lines else "Compilation/elaboration error"
        return "FAIL", f"Error in {cmd_name}: {detail}"

    except subprocess.TimeoutExpired:
        return "FAIL", f"Vivado timed out after {timeout_seconds}s - possible infinite loop in RTL"
    finally:
        process_utils.kill_pid_tree(None, pattern_hint=snapshot_name)
        _cleanup_vivado_artifacts(sandbox_dir.resolve(), snapshot_name)


def _extract_vcd_waveform_summary(work_dir: Path, max_cycles: int = 35) -> str:
    """
    Parses the first generated .vcd file in `work_dir` using `vcdvcd` and returns
    a compact cycle-by-cycle ASCII waveform table sampled on rising clock edges.
    """
    vcd_files = sorted(work_dir.glob("*.vcd"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not vcd_files:
        return ""

    try:
        from vcdvcd import VCDVCD
    except ImportError:
        return "\n[VCD Trace]: `vcdvcd` package not installed in environment."

    try:
        vcd = VCDVCD(str(vcd_files[0]), store_tvs=True)
    except Exception as e:
        return f"\n[VCD Trace]: Failed to parse {vcd_files[0].name}: {e}"

    if not vcd.references_to_ids:
        return ""

    all_refs = list(vcd.references_to_ids.keys())
    dut_refs = [r for r in all_refs if ".uut." in r or ".dut." in r]
    target_refs = dut_refs if dut_refs else all_refs

    clk_ref = next(
        (r for r in target_refs if r.split(".")[-1].lower() in ("clk", "aclk", "clock", "pclk")),
        next((r for r in all_refs if r.split(".")[-1].lower() in ("clk", "aclk", "clock", "pclk")), None)
    )
    if not clk_ref:
        return ""

    clk_tv = vcd[clk_ref].tv
    posedge_times = []
    prev_val = "0"
    for t, val in clk_tv:
        if prev_val in ("0", "x", "z") and val == "1":
            posedge_times.append(t)
        prev_val = val

    if not posedge_times:
        return ""

    selected_refs = [r for r in target_refs if r != clk_ref][:14]
    if not selected_refs:
        return ""

    col_names = [r.split(".")[-1] for r in selected_refs]
    headers = ["Time", "Cycle"] + col_names

    sampled_times = posedge_times[:max_cycles]
    rows = []
    for idx, t in enumerate(sampled_times):
        row = [str(t), str(idx)]
        for ref in selected_refs:
            raw_val = vcd[ref][t]
            if raw_val is None:
                row.append("-")
            elif len(raw_val) > 1 and all(c in "01" for c in raw_val):
                row.append(f"0x{int(raw_val, 2):X}")
            else:
                row.append(str(raw_val))
        rows.append(row)

    header_line = "| " + " | ".join(headers) + " |"
    sep_line = "| " + " | ".join(["---"] * len(headers)) + " |"
    body_lines = ["| " + " | ".join(r) + " |" for r in rows]

    return (
        f"\n\n[VCD Waveform Trace - First {len(rows)} Clock Cycles ({vcd_files[0].name})]:\n"
        + "\n".join([header_line, sep_line] + body_lines)
    )
