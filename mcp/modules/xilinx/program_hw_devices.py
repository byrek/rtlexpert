import shutil
import subprocess
import tempfile
from pathlib import Path

from .common import (
    _detect_hw_clock_or_hub_issue,
    _format_vivado_failure,
    _run_cmd_pgid,
    get_vivado_env,
    rel_path,
    resolve_llm_path,
)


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

    resolved_bit = resolve_llm_path(bit_path)
    if not resolved_bit.is_file():
        return f"STATUS: ERROR - Bitstream file not found: {bit_path}"

    # Robust .ltx lookup (supports directory path, filename only, or auto-detection next to .bit)
    resolved_ltx = None
    if ltx_path and ltx_path.strip():
        cand = resolve_llm_path(ltx_path)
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
    set depth ""
    catch {{set depth [get_property CONTROL.DATA_DEPTH $ila]}}
    puts "  HW_ILA: $ila (DEPTH=$depth)"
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
            ltx_note = f" (with probes: {rel_path(resolved_ltx)})" if resolved_ltx else " (no .ltx probes attached)"
            hub_diag = _detect_hw_clock_or_hub_issue(raw_out)
            return (
                f"STATUS: PASS - FPGA programmed successfully with '{rel_path(resolved_bit)}'{ltx_note}.\n"
                + "\n".join(parsed)
                + hub_diag
            )
        except subprocess.TimeoutExpired:
            return f"STATUS: FAIL - `xilinx_program_hw_devices` timed out after {timeout_seconds}s."
        except subprocess.CalledProcessError as e:
            err_out = (e.stdout or "") + "\n" + (e.stderr or "")
            return _format_vivado_failure("program_hw_devices", err_out, tcl_path)
