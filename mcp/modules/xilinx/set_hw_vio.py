import shutil
import subprocess
import tempfile
from pathlib import Path

from .common import (
    _detect_hw_clock_or_hub_issue,
    _format_vivado_failure,
    _run_cmd_pgid,
    get_vivado_env,
    kill_hung_hw_daemons,
    resolve_llm_path,
)


def xilinx_set_hw_vio(
    vio_name: str,
    probe_values: str,
    ltx_path: str = "",
    radix: str = "HEX",
    target_mask: str = "",
    device_mask: str = "",
    hw_server_url: str = "127.0.0.1:3121",
    timeout_seconds: int = 30,
) -> str:
    """
    (Vivado `set_property OUTPUT_VALUE` + `commit_hw_vio` + `refresh_hw_vio`): Drives virtual
    output probes (`probe_out`) on a hardware VIO core over JTAG, commits the new values to the
    FPGA fabric, and reads back updated live VIO probe states.
    """
    if not vio_name or not vio_name.strip():
        return "STATUS: ERROR - `vio_name` is required (e.g., 'hw_vio_1'). Call `xilinx_get_hw_vios` first."

    if not probe_values or not probe_values.strip():
        return "STATUS: ERROR - `probe_values` is required (e.g., 'rst_n=1, mode_sel=3')."

    clean_radix = radix.strip().upper()
    if clean_radix not in ("HEX", "BINARY", "UNSIGNED"):
        return f"STATUS: ERROR - Invalid `radix` '{radix}'. Allowed values: 'HEX', 'BINARY', 'UNSIGNED'."

    assignments = []
    for item in probe_values.split(","):
        item = item.strip()
        if not item:
            continue
        if "=" not in item:
            return f"STATUS: ERROR - Invalid `probe_values` entry '{item}'. Expected 'probe_name=value'."
        pname, pval = item.split("=", 1)
        assignments.append((pname.strip(), pval.strip()))

    if not assignments:
        return "STATUS: ERROR - `probe_values` contained no valid 'probe_name=value' assignments."

    vivado_bin = shutil.which("vivado_lab") or shutil.which("vivado")
    if not vivado_bin:
        return "STATUS: ERROR - Neither 'vivado' nor 'vivado_lab' was found in PATH."

    ltx_cmd = ""
    if ltx_path and ltx_path.strip():
        resolved_ltx = resolve_llm_path(ltx_path)
        if not resolved_ltx.is_file():
            return f"STATUS: ERROR - Debug probes (.ltx) file not found: {ltx_path}"
        ltx_cmd = (
            f'set_property PROBES.FILE "{resolved_ltx}" $target_dev\n'
            f'set_property FULL_PROBES.FILE "{resolved_ltx}" $target_dev'
        )

    set_lines = []
    for pname, pval in assignments:
        set_lines.append(
            f'set matched_p [get_hw_probes -quiet -of_objects $vio "{pname}"]\n'
            f'if {{[llength $matched_p] != 1}} {{\n'
            f'    puts "ERROR: Exact VIO output probe \'{pname}\' not found in $vio (matched [llength $matched_p]). Call `xilinx_get_hw_vios` first."\n'
            f'    exit 1\n'
            f'}}\n'
            f'set_property OUTPUT_VALUE_RADIX {clean_radix} $matched_p\n'
            f'if {{[catch {{set_property OUTPUT_VALUE "{pval}" $matched_p}} set_err]}} {{\n'
            f'    puts "ERROR: Failed to set OUTPUT_VALUE=\'{pval}\' on probe \'{pname}\': $set_err"\n'
            f'    exit 1\n'
            f'}}\n'
            f'lappend modified_probes $matched_p'
        )

    clean_vio_name = vio_name.strip()
    target_filter = f"*{target_mask.strip()}*" if target_mask.strip() else "*"
    device_filter = f"*{device_mask.strip()}*" if device_mask.strip() else "*"
    kill_hung_hw_daemons()

    with tempfile.TemporaryDirectory(prefix="rtl_vio_set_") as tmp_dir:
        work_dir = Path(tmp_dir)
        tcl_path = work_dir / "set_vio.tcl"

        tcl_script = f"""
open_hw_manager
if {{[catch {{connect_hw_server -url {hw_server_url} -allow_non_jtag}} err]}} {{
    puts "VIO_SET_ERROR: $err"
    exit 1
}}

set targets [get_hw_targets {target_filter}]
if {{[llength $targets] == 0}} {{
    puts "ERROR: No JTAG target matched '{target_filter}'."
    disconnect_hw_server
    close_hw_manager
    exit 1
}}
if {{[llength $targets] > 1}} {{
    puts "ERROR: More than 1 JTAG target matched '{target_filter}': [join $targets {{, }}]. Pass explicit `target_mask`."
    disconnect_hw_server
    close_hw_manager
    exit 1
}}

set target [lindex $targets 0]
open_hw_target $target

set fpga_devs [list]
foreach d [get_hw_devices {device_filter}] {{
    if {{[get_property PART $d] ne "arm_dap"}} {{
        lappend fpga_devs $d
    }}
}}
if {{[llength $fpga_devs] == 0}} {{
    puts "ERROR: No programmable FPGA device matched '{device_filter}'."
    close_hw_target $target
    disconnect_hw_server
    close_hw_manager
    exit 1
}}
if {{[llength $fpga_devs] > 1}} {{
    puts "ERROR: More than 1 programmable FPGA device matched '{device_filter}': [join $fpga_devs {{, }}]. Pass explicit `device_mask`."
    close_hw_target $target
    disconnect_hw_server
    close_hw_manager
    exit 1
}}

set target_dev [lindex $fpga_devs 0]
current_hw_device $target_dev
{ltx_cmd}
refresh_hw_device $target_dev

set vios [get_hw_vios -quiet -of_objects $target_dev "{clean_vio_name}"]
if {{[llength $vios] != 1}} {{
    puts "ERROR: Exact VIO core '{clean_vio_name}' not found on $target_dev (found: [get_hw_vios -quiet -of_objects $target_dev])."
    close_hw_target $target
    disconnect_hw_server
    close_hw_manager
    exit 1
}}

set vio [lindex $vios 0]
set modified_probes [list]
{chr(10).join(set_lines)}

commit_hw_vio $modified_probes
refresh_hw_vio $vio

puts "VIO_COMMITTED: $vio"
foreach p [get_hw_probes -of_objects $vio] {{
    set width [get_property WIDTH $p]
    set pdir ""
    set in_val ""
    set out_val ""
    catch {{set pdir [get_property DIRECTION $p]}}
    catch {{set in_val [get_property INPUT_VALUE $p]}}
    catch {{set out_val [get_property OUTPUT_VALUE $p]}}
    puts "  VIO_PROBE: $p (DIR=$pdir, WIDTH=$width, INPUT_VALUE=$in_val, OUTPUT_VALUE=$out_val)"
}}

close_hw_target $target
disconnect_hw_server
close_hw_manager
exit 0
"""

        tcl_path.write_text(tcl_script.strip() + "\n", encoding="utf-8")
        vivado_env = get_vivado_env()
        cmd = [vivado_bin, "-mode", "batch", "-nolog", "-nojournal", "-source", str(tcl_path)]

        try:
            res = _run_cmd_pgid(cmd, work_dir, vivado_env, timeout_seconds, pattern_hint="set_vio.tcl")
            raw_out = (res.stdout or "") + "\n" + (res.stderr or "")
            parsed = [
                line.strip()
                for line in raw_out.splitlines()
                if line.strip().startswith(("VIO_COMMITTED:", "VIO_PROBE:"))
            ]
            hub_diag = _detect_hw_clock_or_hub_issue(raw_out)
            if not parsed:
                return _format_vivado_failure("set_hw_vio", raw_out, tcl_path) + hub_diag
            return "STATUS: PASS - VIO probes committed and refreshed:\n" + "\n".join(parsed) + hub_diag

        except subprocess.TimeoutExpired:
            return f"STATUS: FAIL - `xilinx_set_hw_vio` timed out after {timeout_seconds}s."
        except subprocess.CalledProcessError as e:
            err_out = (e.stdout or "") + "\n" + (e.stderr or "")
            hub_diag = _detect_hw_clock_or_hub_issue(err_out)
            return _format_vivado_failure("set_hw_vio", err_out, tcl_path) + hub_diag
