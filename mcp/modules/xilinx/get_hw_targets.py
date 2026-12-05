import shutil
import subprocess
import tempfile
from pathlib import Path

from .common import _run_cmd_pgid, get_vivado_env, kill_hung_hw_daemons


def xilinx_get_hw_targets(hw_server_url: str = "127.0.0.1:3121", timeout_seconds: int = 30) -> str:
    """
    (Vivado `get_hw_targets` / `get_hw_devices`): Scans connected JTAG hardware targets
    and AMD/Xilinx FPGA/SoC devices via Vivado Hardware Manager.
    """
    vivado_bin = shutil.which("vivado_lab") or shutil.which("vivado")
    if not vivado_bin:
        return "STATUS: ERROR - Neither 'vivado' nor 'vivado_lab' was found in PATH."

    kill_hung_hw_daemons()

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
