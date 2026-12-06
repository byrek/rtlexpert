import shutil
import subprocess
from pathlib import Path

from .common import (
    _extract_vivado_diagnostics,
    _format_vivado_failure,
    _resolve_xdc_tcl,
    _run_cmd_pgid,
    get_vivado_env,
    rel_path,
    resolve_llm_path,
)


def xilinx_write_bitstream(
    work_dir: str,
    bit_name: str,
    dcp_filename: str = "build/post_route.dcp",
    generate_bit: bool = True,
    generate_bin: bool = True,
    generate_ltx: bool = True,
    export_xsa: bool = False,
    allow_unconstrained_pins: bool = False,
    timeout_seconds: int = 300,
) -> str:

    """
    Step 4 (Atomic - Vivado `write_bitstream` / `write_debug_probes` / `write_hw_platform`):
    Opens `build/post_route.dcp` and generates `.bit`, `.bin`, `.ltx`, and `.xsa` artifacts
    using the explicitly provided `bit_name` (aligned 1:1 with Vivado `write_bitstream <file>`).
    """
    if not bit_name or not bit_name.strip():
        return "STATUS: ERROR - `bit_name` is required (e.g., 'led_blinker_top'). Never guess output artifact names."

    stem = Path(bit_name.strip()).stem
    if not stem:
        return f"STATUS: ERROR - Invalid `bit_name`: '{bit_name}'."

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
        return f"STATUS: ERROR - Routed checkpoint not found: {dcp_filename}. Run `xilinx_implement_design` first."

    build_dir = project_dir / "build"
    build_dir.mkdir(parents=True, exist_ok=True)
    log_path = build_dir / "bitstream.log"

    bit_path = build_dir / f"{stem}.bit"
    bin_path = build_dir / f"{stem}.bin"
    ltx_path = build_dir / f"{stem}.ltx"
    xsa_path = build_dir / f"{stem}.xsa"

    ok_xdc, xdc_cmd = _resolve_xdc_tcl(
        project_dir=project_dir,
        build_dir=build_dir,
    )
    if not ok_xdc:
        return xdc_cmd

    drc_override = ""
    if allow_unconstrained_pins:
        drc_override = (
            "set_property SEVERITY {Warning} [get_drc_checks NSTD-1]\n"
            "set_property SEVERITY {Warning} [get_drc_checks UCIO-1]"
        )

    need_bit = generate_bit or generate_bin or export_xsa
    bin_flag = "-bin_file " if generate_bin else ""

    bit_tcl = f'write_bitstream -force {bin_flag}"{bit_path}"' if need_bit else ""
    cleanup_bit_tcl = f'file delete -force "{bit_path}"' if (need_bit and not generate_bit) else ""

    ltx_tcl = ""
    if generate_ltx:
        ltx_tcl = f"""
set dbg_cores [get_debug_cores -quiet]
if {{[llength $dbg_cores] > 0}} {{
    write_debug_probes -force "{ltx_path}"
    puts "ART_LTX_OK: {ltx_path}"
}} else {{
    puts "ART_LTX_SKIP: No debug cores in design."
}}
"""
    xsa_tcl = ""
    if export_xsa:
        bd_proj_dir = project_dir / "build" / "bd_proj"
        bd_xprs = sorted(bd_proj_dir.glob("*.xpr")) if bd_proj_dir.is_dir() else []
        if bd_xprs:
            xsa_tcl = f"""
close_project
open_project "{bd_xprs[0].resolve()}"
set_property platform.design_intent.embedded true [current_project]
set_property platform.design_intent.server_managed false [current_project]
set_property platform.design_intent.external_host false [current_project]
set_property platform.design_intent.datacenter false [current_project]
write_hw_platform -fixed -force -file "{xsa_path.resolve()}"
puts "ART_XSA_OK: {rel_path(xsa_path, project_dir)} (paired with {rel_path(bit_path, project_dir)})"
"""
        else:
            xsa_tcl = f"""
if {{[catch {{write_hw_platform -fixed -include_bit -force -file "{xsa_path.resolve()}"}} xsa_err]}} {{
    puts "ART_XSA_SKIP: $xsa_err"
}} else {{
    puts "ART_XSA_OK: {rel_path(xsa_path, project_dir)}"
}}
"""

    tcl_script = f"""
open_checkpoint "{in_dcp}"
{drc_override}
{bit_tcl}
{ltx_tcl}
{xsa_tcl}
{cleanup_bit_tcl}
exit 0
"""



    vivado_env = get_vivado_env()
    tcl_path = build_dir / "run_bitstream.tcl"
    tcl_path.write_text(tcl_script.strip() + "\n", encoding="utf-8")

    cmd = [vivado_bin, "-mode", "batch", "-nolog", "-nojournal", "-source", str(tcl_path)]
    try:
        res = _run_cmd_pgid(cmd, build_dir, vivado_env, timeout_seconds, pattern_hint="run_bitstream.tcl")
        raw_out = (res.stdout or "") + "\n" + (res.stderr or "")
        log_path.write_text(raw_out, encoding="utf-8")

        generated_items = []
        for label, path in (
            ("Bitstream (.bit)", bit_path),
            ("Linux Binary (.bin)", bin_path),
            ("Debug Probes (.ltx)", ltx_path),
            ("PetaLinux/Vitis Export (.xsa)", xsa_path),
        ):
            if path.is_file():
                size_kb = path.stat().st_size / 1024.0
                generated_items.append(f"  - {label}: {rel_path(path, project_dir)} ({size_kb:.1f} KB)")

        if not generated_items:
            return _format_vivado_failure("write_bitstream", raw_out, log_path, base_dir=project_dir)

        _, crit_warnings = _extract_vivado_diagnostics(raw_out, project_dir=project_dir)
        report = [
            f"STATUS: PASS - Hardware & PetaLinux artifact generation completed. (Full log: {rel_path(log_path, project_dir)})",
            "Generated Artifacts:\n" + "\n".join(generated_items),
        ]
        if crit_warnings:
            report.append("Critical Warnings:\n" + "\n".join(f"  {w}" for w in crit_warnings))
        return "\n".join(report)

    except subprocess.TimeoutExpired:
        return f"STATUS: FAIL - `xilinx_write_bitstream` timed out after {timeout_seconds}s."
    except subprocess.CalledProcessError as e:
        err_out = (e.stdout or "") + "\n" + (e.stderr or "")
        log_path.write_text(err_out, encoding="utf-8")
        return _format_vivado_failure("write_bitstream", err_out, log_path, base_dir=project_dir)
