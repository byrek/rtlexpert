import shutil
import subprocess
import tempfile
from pathlib import Path

from .common import (
    _format_vivado_failure,
    _run_cmd_pgid,
    get_vivado_env,
    rel_path,
    resolve_llm_path,
)


def xilinx_get_debug_cores(
    work_dir: str = ".",
    dcp_filename: str = "build/post_route.dcp",
    timeout_seconds: int = 60,
) -> str:
    """
    (Vivado `get_debug_cores` / `get_debug_ports`): Inspects a synthesized or routed `.dcp` checkpoint
    to verify `dbg_hub` and `u_ila_*` instances, their connected clock nets, and `C_USER_SCAN_CHAIN`.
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
        return f"STATUS: ERROR - Checkpoint not found: {dcp_filename}"

    tcl_script = f"""
open_checkpoint "{in_dcp}"
set cores [get_debug_cores -quiet]
puts "DEBUG_CORES: [join $cores {{, }}]"
foreach c $cores {{
    set clk_pins [get_pins -hierarchical -quiet -filter "NAME =~ *${{c}}*/clk"]
    set clk_nets [lsort -unique [get_nets -quiet -of_objects $clk_pins]]
    set scan_chain ""
    catch {{set scan_chain [get_property C_USER_SCAN_CHAIN $c]}}
    puts "  CORE_INFO: $c | CLK_NETS=[join $clk_nets {{, }}] | C_USER_SCAN_CHAIN=$scan_chain"
}}
close_project
exit 0
"""

    vivado_env = get_vivado_env()
    with tempfile.TemporaryDirectory(prefix="rtl_dbg_cores_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        tcl_path = tmp_path / "inspect_debug_cores.tcl"
        tcl_path.write_text(tcl_script.strip() + "\n", encoding="utf-8")

        cmd = [vivado_bin, "-mode", "batch", "-nolog", "-nojournal", "-source", str(tcl_path)]
        try:
            res = _run_cmd_pgid(cmd, tmp_path, vivado_env, timeout_seconds, pattern_hint="inspect_debug_cores.tcl")
            raw_out = (res.stdout or "") + "\n" + (res.stderr or "")
            parsed = [
                line.strip()
                for line in raw_out.splitlines()
                if line.strip().startswith(("DEBUG_CORES:", "CORE_INFO:"))
            ]
            if not parsed:
                return f"STATUS: PASS - No debug cores found in {rel_path(in_dcp, project_dir)}."
            return f"STATUS: PASS - Debug cores in '{rel_path(in_dcp, project_dir)}':\n" + "\n".join(parsed)
        except subprocess.TimeoutExpired:
            return f"STATUS: FAIL - `xilinx_get_debug_cores` timed out after {timeout_seconds}s."
        except subprocess.CalledProcessError as e:
            err_out = (e.stdout or "") + "\n" + (e.stderr or "")
            return _format_vivado_failure("get_debug_cores", err_out, tcl_path, base_dir=project_dir)
