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
    resolve_llm_path,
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
        resolved_ltx = resolve_llm_path(ltx_path)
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
                hub_diag = _detect_hw_clock_or_hub_issue(raw_out)
                return _format_vivado_failure("run_hw_ila", raw_out, tcl_path) + hub_diag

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
            hub_diag = _detect_hw_clock_or_hub_issue(err_out)
            return _format_vivado_failure("run_hw_ila", err_out, tcl_path) + hub_diag
