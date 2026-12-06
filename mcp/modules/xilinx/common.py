import sys
from pathlib import Path

CURRENT_DIR = Path(__file__).resolve().parent
MODULES_DIR = CURRENT_DIR.parent
PROJECT_ROOT = MODULES_DIR.parent
for p in (str(PROJECT_ROOT), str(MODULES_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from path_utils import rel_path, resolve_llm_path, sanitize_project_prefix
from process_utils import kill_hung_hw_daemons
from rtl_tools import _run_cmd_pgid, get_vivado_env
from path_utils import rel_path, resolve_llm_path, sanitize_project_prefix



def _extract_vivado_diagnostics(
    raw_output: str, project_dir: Path | None = None, max_lines: int = 12
) -> tuple[list[str], list[str]]:
    """Extracts (errors, critical_warnings) from Vivado batch output with sanitized relative paths."""
    errors: list[str] = []
    crit_warnings: list[str] = []
    lines = raw_output.splitlines()
    idx = 0
    while idx < len(lines):
        raw_line = lines[idx]
        line = (sanitize_project_prefix(raw_line, project_dir) if project_dir else raw_line).strip()
        if line.startswith("ERROR:"):
            errors.append(line)
            detail_count = 0
            suppressed = 0
            idx += 1
            while idx < len(lines) and not lines[idx].strip().startswith(
                ("ERROR:", "CRITICAL WARNING:", "WARNING:", "INFO:", "Synthesis", "Finished", "Command:")
            ):
                d_raw = lines[idx]
                dline = (sanitize_project_prefix(d_raw, project_dir) if project_dir else d_raw).strip()
                if dline:
                    if detail_count < 4:
                        errors.append(f"    {dline}")
                        detail_count += 1
                    else:
                        suppressed += 1
                idx += 1
            if suppressed > 0:
                errors.append(f"    ... ({suppressed} verbose pin/instance lines omitted)")
            continue
        elif line.startswith("CRITICAL WARNING:"):
            crit_warnings.append(line)
        idx += 1
    return errors, crit_warnings




def _detect_hw_clock_or_hub_issue(raw_output: str) -> str:
    """
    Detects Vivado Hardware Manager warnings indicating that `dbg_hub` / ILA cores
    are unreachable over JTAG (e.g., stopped board clock or BSCAN scan chain mismatch)
    and returns an actionable STOP instruction to prevent LLM diagnostic loops.
    """
    if "Labtools 27-3361" in raw_output or "Labtools 27-1434" in raw_output:
        return (
            "\nHARDWARE DIAGNOSTIC (STOP - DO NOT RUN SIMULATION OR SHELL):\n"
            "  - Vivado reported `[Labtools 27-3361] The debug hub core was not detected`.\n"
            "  - Root Cause 1 (Most Likely): The sampling clock pin assigned in the board `.xdc` file is NOT toggling on physical hardware (oscillator disabled, wrong `PACKAGE_PIN`, or unpowered/disabled clock source).\n"
            "  - Root Cause 2: `BSCAN_SWITCH_USER_MASK` on the hardware target does not match `C_USER_SCAN_CHAIN` in `dbg_hub`.\n"
            "  - Action: STOP immediately and ask the user to verify the physical clock pin (`PACKAGE_PIN` / oscillator enable) on the board."
        )
    return ""


def _format_vivado_failure(stage_name: str, raw_output: str, log_path: Path, base_dir: Path | None = None) -> str:
    errors, crit_warnings = _extract_vivado_diagnostics(raw_output, project_dir=base_dir)
    lines = [f"STATUS: FAIL - Vivado `{stage_name}` failed. (Full log: {rel_path(log_path, base_dir)})"]
    if errors:
        lines.append("Errors:\n" + "\n".join(f"  {e}" for e in errors))
    if crit_warnings:
        lines.append("Critical Warnings:\n" + "\n".join(f"  {w}" for w in crit_warnings))
    if not errors and not crit_warnings:
        tail = [l.strip() for l in raw_output.splitlines() if l.strip()][-10:]
        if base_dir is not None:
            tail = [sanitize_project_prefix(t, base_dir) for t in tail]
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
    Resolves XDC constraints into TCL `read_xdc` commands (aligned 1:1 with Vivado `read_xdc <file>`):
    1. Explicit `xdc_filename` if provided.
    2. Single `*.xdc` file in `project_dir` (errors out if > 1 `.xdc` exists to prevent silent conflicts).
    3. Virtual clock `build/virtual_clock.xdc` (created if `create_virtual_if_missing=True` and `clock_port` given).
    Returns (success, tcl_commands_or_error_msg).
    """
    virt_xdc_path = build_dir / "virtual_clock.xdc"

    if xdc_filename and xdc_filename.strip():
        xdc_path = (
            resolve_llm_path(str(project_dir / xdc_filename))
            if not Path(xdc_filename).is_absolute()
            else resolve_llm_path(xdc_filename)
        )
        if not xdc_path.is_file():
            return False, f"STATUS: ERROR - Provided XDC file not found: {xdc_filename}"
        virt_xdc_path.unlink(missing_ok=True)
        return True, f'read_xdc "{xdc_path}"'

    project_xdcs = sorted(project_dir.glob("*.xdc"))
    if len(project_xdcs) > 1:
        names = ", ".join(f.name for f in project_xdcs)
        return (
            False,
            f"STATUS: ERROR - Multiple XDC files found in project ({names}). "
            "Pass explicit `xdc_filename` to avoid silent constraint conflicts.",
        )
    if len(project_xdcs) == 1:
        virt_xdc_path.unlink(missing_ok=True)
        return True, f'read_xdc "{project_xdcs[0].resolve()}"'

    if create_virtual_if_missing and clock_port and clock_port.strip():
        virt_xdc_path.write_text(
            f'create_clock -name sys_clk -period {clock_period_ns} [get_ports "{clock_port.strip()}"]\n',
            encoding="utf-8",
        )
        return True, f'read_xdc "{virt_xdc_path}"'

    if virt_xdc_path.is_file():
        return True, f'read_xdc "{virt_xdc_path}"'

    return True, ""
