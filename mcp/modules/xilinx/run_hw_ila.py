import re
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


def _render_ila_ascii_waveform(header_cols: list[str], rows: list[list[str]], max_samples: int = 32) -> str:
    """
    Renders captured ILA CSV samples as a clean monospace ASCII digital timing diagram
    (1-bit signals with rising/falling edges, multi-bit buses with value transitions).
    """
    if not header_cols or not rows:
        return ""

    skip_prefixes = ("sample in ", "trigger")
    sig_indices = [
        i for i, name in enumerate(header_cols)
        if not name.lower().startswith(skip_prefixes)
    ]
    if not sig_indices:
        return ""

    trimmed_rows = rows[:max_samples]
    n_samples = len(trimmed_rows)

    short_names = [header_cols[i].split("/")[-1] for i in sig_indices]
    label_width = max(max((len(s) for s in short_names), default=6), 6)

    tick_line = " " * (label_width + 3)
    for idx in range(n_samples):
        if idx % 4 == 0:
            lbl = str(idx)
            tick_line += lbl.ljust(4)
    tick_line = tick_line[: label_width + 3 + n_samples * 4]
    sep_line = "-" * label_width + "-+-" + "-" * (n_samples * 4)

    lines = [tick_line, sep_line]

    for col_idx, sig_name in zip(sig_indices, short_names):
        vals = [r[col_idx].strip() if col_idx < len(r) else "x" for r in trimmed_rows]
        is_single_bit = all(v.lower() in ("0", "1", "x", "z") for v in vals)

        wave_chars = []
        prev = None
        for v in vals:
            if is_single_bit:
                bit = v.lower()
                if bit == "1":
                    wave_chars.append("/---" if prev == "0" else "----")
                elif bit == "0":
                    wave_chars.append("\\___" if prev == "1" else "____")
                else:
                    wave_chars.append("xxxx")
                prev = bit
            else:
                disp = v[:3]
                if prev is None:
                    wave_chars.append(f"={disp}".ljust(4, "="))
                elif v != prev:
                    wave_chars.append(f"X{disp}".ljust(4, "="))
                else:
                    wave_chars.append("====")
                prev = v

        lines.append(f"{sig_name.ljust(label_width)} | " + "".join(wave_chars))
    return "```text\n" + "\n".join(lines) + "\n```"


def xilinx_run_hw_ila(
    ila_name: str,
    ltx_path: str = "",
    trigger_conditions: str = "",
    trigger_immediate: bool = False,
    trigger_position: int = 16,
    target_mask: str = "",
    device_mask: str = "",
    hw_server_url: str = "127.0.0.1:3121",
    wait_timeout_sec: int = 10,
    max_rows: int = 40,
) -> str:
    """
    (Vivado `run_hw_ila` / `wait_on_hw_ila` / `upload_hw_ila_data`): Arms an exact ILA core
    on hardware without silent fallbacks, waits for explicit trigger conditions (or `-trigger_now`),
    uploads the sample buffer, and formats an ASCII waveform table.
    """
    if not ila_name or not ila_name.strip():
        return "STATUS: ERROR - `ila_name` is required (e.g., 'hw_ila_1'). Call `xilinx_get_hw_ilas` first."

    clean_ila_name = ila_name.strip()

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

    trig_tcl_lines = [
        "current_hw_ila $ila",
        "reset_hw_ila [get_hw_ilas $ila]",
        "set_property CONTROL.TRIGGER_CONDITION AND $ila",
    ]

    if trigger_immediate:
        if trigger_conditions and trigger_conditions.strip():
            return "STATUS: ERROR - Ambiguous trigger configuration: do not pass `trigger_conditions` when `trigger_immediate=True`."
        trig_tcl_lines.append("set run_flags {-trigger_now}")
    else:
        if not trigger_conditions or not trigger_conditions.strip():
            return (
                "STATUS: ERROR - Missing trigger specification: provide explicit `trigger_conditions` "
                "(e.g., \"enable_IBUF == 1'b1\") or set `trigger_immediate=True`. "
                "Call `xilinx_get_hw_ilas` first to inspect available trigger probes."
            )
        trig_tcl_lines.append(f"set_property CONTROL.TRIGGER_POSITION {trigger_position} $ila")
        trig_tcl_lines.append('set run_flags ""')
        for cond in trigger_conditions.split(","):
            cond = cond.strip()
            if not cond:
                continue
            m = re.match(r"^([a-zA-Z0-9_./\[\]]+)\s*(==|!=|<|>|<=|>=)\s*(.+)$", cond)
            if not m:
                return (
                    f"STATUS: ERROR - Invalid trigger condition syntax: '{cond}'. "
                    "Use exact probe name and Verilog literal, e.g., \"count_reg[3:0] == 4'h5\"."
                )
            p_name, op, val = m.group(1), m.group(2), m.group(3).strip()
            trig_tcl_lines.append(
                f'set matched_p [get_hw_probes -quiet -of_objects $ila "{p_name}"]\n'
                f'if {{[llength $matched_p] != 1}} {{\n'
                f'    puts "ERROR: Exact trigger probe \'{p_name}\' not found in $ila (matched [llength $matched_p]). Call `xilinx_get_hw_ilas` to list exact probe names."\n'
                f'    exit 1\n'
                f'}}\n'
                f'if {{[catch {{set_property TRIGGER_COMPARE_VALUE "{op}{val}" $matched_p}} trig_err]}} {{\n'
                f'    puts "ERROR: Invalid trigger value \'{op}{val}\' for probe \'{p_name}\': $trig_err"\n'
                f'    exit 1\n'
                f'}}'
            )

    trig_block = "\n".join(trig_tcl_lines)
    target_filter = f"*{target_mask.strip()}*" if target_mask.strip() else "*"
    device_filter = f"*{device_mask.strip()}*" if device_mask.strip() else "*"
    kill_hung_hw_daemons()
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

set ilas [get_hw_ilas -quiet -of_objects $target_dev "{clean_ila_name}"]
if {{[llength $ilas] != 1}} {{
    puts "ERROR: Exact ILA core '{clean_ila_name}' not found on $target_dev (found: [get_hw_ilas -quiet -of_objects $target_dev])."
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

if {{[catch {{wait_on_hw_ila -timeout {wait_timeout_sec} $ila}} wait_err]}} {{
    puts "CAP_TIMEOUT: ILA did not trigger within {wait_timeout_sec}s ($wait_err). Check if clock is toggling or use trigger_immediate=True."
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
                hub_diag = _detect_hw_clock_or_hub_issue(raw_out)
                return _format_vivado_failure("run_hw_ila", raw_out, tcl_path) + hub_diag

            csv_lines = [l.strip() for l in csv_path.read_text(encoding="utf-8", errors="ignore").splitlines() if l.strip()]
            if len(csv_lines) < 2:
                return "STATUS: PASS - ILA triggered, but captured CSV buffer was empty."

            header_cols = [c.strip() for c in csv_lines[0].split(",")]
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
            hub_diag = _detect_hw_clock_or_hub_issue(err_out)
            return _format_vivado_failure("run_hw_ila", err_out, tcl_path) + hub_diag
