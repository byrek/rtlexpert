import shutil
import subprocess
import tempfile
from pathlib import Path

from .common import _detect_hw_clock_or_hub_issue, _run_cmd_pgid, get_vivado_env, resolve_llm_path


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
        resolved_ltx = resolve_llm_path(ltx_path)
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
        puts "  ILA_NONE: No active ILA cores detected on $dev."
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
            hub_diag = _detect_hw_clock_or_hub_issue(raw_out)
            if not parsed_lines:
                return f"STATUS: PASS - Scan completed, no ILA output parsed.\nRaw output:\n{raw_out.strip()[-800:]}{hub_diag}"
            return "STATUS: PASS - ILA scan results:\n" + "\n".join(parsed_lines) + hub_diag

        except subprocess.TimeoutExpired:
            return f"STATUS: FAIL - ILA scan timed out after {timeout_seconds}s."
        except subprocess.CalledProcessError as e:
            err_out = (e.stdout or "") + "\n" + (e.stderr or "")
            return f"STATUS: FAIL - ILA scan failed.\nTrace:\n{err_out.strip()[-1000:]}"
