import shutil
import subprocess
import tempfile
from pathlib import Path

from .common import _detect_hw_clock_or_hub_issue, _run_cmd_pgid, get_vivado_env, kill_hung_hw_daemons, resolve_llm_path


def xilinx_get_hw_ilas(
    target_mask: str = "",
    device_mask: str = "",
    ltx_path: str = "",
    hw_server_url: str = "127.0.0.1:3121",
    timeout_seconds: int = 30,
) -> str:
    """
    (Vivado `get_hw_ilas`): Scans a selected Xilinx JTAG target/device for Integrated Logic Analyzer (ILA) cores
    and lists their status, trigger configuration, and probes without silent multi-target guessing.
    """
    vivado_bin = shutil.which("vivado_lab") or shutil.which("vivado")
    if not vivado_bin:
        return "STATUS: ERROR - Neither 'vivado' nor 'vivado_lab' was found in PATH."

    ltx_setup = ""
    if ltx_path and ltx_path.strip():
        resolved_ltx = resolve_llm_path(ltx_path)
        if not resolved_ltx.is_file():
            return f"STATUS: ERROR - Provided .ltx probes file does not exist: {ltx_path}"
        ltx_setup = (
            f'set_property PROBES.FILE "{resolved_ltx}" $dev\n'
            f'set_property FULL_PROBES.FILE "{resolved_ltx}" $dev'
        )

    target_filter = f"*{target_mask.strip()}*" if target_mask.strip() else "*"
    device_filter = f"*{device_mask.strip()}*" if device_mask.strip() else "*"
    kill_hung_hw_daemons()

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
if {{[llength $targets] > 1}} {{
    puts "ILA_SCAN_ERROR: More than 1 JTAG target matched '{target_filter}': [join $targets {{, }}]. Pass explicit `target_mask`."
    disconnect_hw_server
    close_hw_manager
    exit 1
}}

set target [lindex $targets 0]
puts "HW_TARGET: $target"
if {{[catch {{open_hw_target $target}} open_err]}} {{
    puts "ILA_SCAN_ERROR: Failed to open target: $open_err"
    disconnect_hw_server
    close_hw_manager
    exit 1
}}

set fpga_devs [list]
foreach d [get_hw_devices {device_filter}] {{
    if {{[get_property PART $d] ne "arm_dap"}} {{
        lappend fpga_devs $d
    }}
}}
if {{[llength $fpga_devs] == 0}} {{
    puts "ILA_SCAN_EMPTY: No programmable FPGA device matched '{device_filter}' on target."
    close_hw_target $target
    disconnect_hw_server
    close_hw_manager
    exit 0
}}
if {{[llength $fpga_devs] > 1}} {{
    puts "ILA_SCAN_ERROR: More than 1 programmable FPGA device matched '{device_filter}': [join $fpga_devs {{, }}]. Pass explicit `device_mask`."
    close_hw_target $target
    disconnect_hw_server
    close_hw_manager
    exit 1
}}

set dev [lindex $fpga_devs 0]
set part [get_property PART $dev]
current_hw_device $dev
{ltx_setup}
refresh_hw_device $dev
puts "HW_DEVICE: $dev (PART=$part)"

set ilas [get_hw_ilas -of_objects $dev]
if {{[llength $ilas] == 0}} {{
    puts "  ILA_NONE: No active ILA cores detected on $dev."
}} else {{
    foreach ila $ilas {{
        set depth ""
        set max_depth ""
        set trig_mode ""
        set trig_cond ""
        set cap_mode ""
        catch {{set depth [get_property CONTROL.DATA_DEPTH $ila]}}
        catch {{set max_depth [get_property STATIC.MAX_DATA_DEPTH $ila]}}
        catch {{set trig_mode [get_property CONTROL.TRIGGER_MODE $ila]}}
        catch {{set trig_cond [get_property CONTROL.TRIGGER_CONDITION $ila]}}
        catch {{set cap_mode [get_property CONTROL.CAPTURE_MODE $ila]}}
        set probes [get_hw_probes -of_objects $ila]
        puts "  HW_ILA: $ila (DEPTH=$depth/$max_depth, TRIGGER_MODE=$trig_mode, TRIGGER_CONDITION=$trig_cond, CAPTURE_MODE=$cap_mode, PROBES=[llength $probes])"
        foreach p $probes {{
            set width [get_property WIDTH $p]
            set is_trig ""
            catch {{set is_trig [get_property IS_TRIGGER $p]}}
            puts "    ILA_PROBE: $p (WIDTH=$width, CAN_TRIGGER=$is_trig)"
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
