import shutil
import subprocess
from pathlib import Path

from .common import (
    _extract_vivado_diagnostics,
    _format_vivado_failure,
    _run_cmd_pgid,
    get_vivado_env,
    rel_path,
    resolve_llm_path,
)


def xilinx_write_project_tcl(
    work_dir: str = ".",
    output_tcl: str = "recreate_project.tcl",
    xpr_filename: str = "",
    use_bd_tcl: bool = True,
    force: bool = True,
    timeout_seconds: int = 120,
) -> str:
    """
    (Atomic 1:1 - Vivado `write_project_tcl`): Exports an existing Vivado `.xpr` project
    (defaults to `build/bd_proj/*.xpr` if present) into a clean, portable, version-control-friendly
    Tcl script (`output_tcl`) with relative paths so a CI/CD runner can reconstruct the entire
    project from clean RTL/XDC/BD sources without committing binary `.xpr`/`.cache`/`.runs` files.
    """
    vivado_bin = shutil.which("vivado")
    if not vivado_bin:
        return "STATUS: ERROR - 'vivado' was not found in PATH."

    project_dir = resolve_llm_path(work_dir)
    if not project_dir.is_dir():
        return f"STATUS: ERROR - Working directory does not exist: {work_dir}"

    if xpr_filename and xpr_filename.strip():
        xpr_path = (
            resolve_llm_path(str(project_dir / xpr_filename))
            if not Path(xpr_filename).is_absolute()
            else resolve_llm_path(xpr_filename)
        )
        if not xpr_path.is_file():
            return f"STATUS: ERROR - Specified `.xpr` project not found: {xpr_filename}"
    else:
        bd_proj_dir = project_dir / "build" / "bd_proj"
        xprs = sorted(bd_proj_dir.glob("*.xpr")) if bd_proj_dir.is_dir() else []
        if not xprs:
            xprs = sorted(project_dir.glob("*.xpr"))
        if not xprs:
            return "STATUS: ERROR - No `.xpr` project found in `build/bd_proj/` or `work_dir`."
        if len(xprs) > 1:
            names = ", ".join(rel_path(p, project_dir) for p in xprs)
            return f"STATUS: ERROR - Multiple `.xpr` projects found ({names}). Pass `xpr_filename`."
        xpr_path = xprs[0]

    out_tcl_path = (
        resolve_llm_path(str(project_dir / output_tcl))
        if not Path(output_tcl).is_absolute()
        else resolve_llm_path(output_tcl)
    )
    out_tcl_path.parent.mkdir(parents=True, exist_ok=True)

    build_dir = project_dir / "build"
    build_dir.mkdir(parents=True, exist_ok=True)
    log_path = build_dir / "write_project_tcl.log"

    flags = ["-no_copy_sources", "-paths_relative_to", f'"{project_dir.resolve()}"']
    if use_bd_tcl:
        flags.append("-use_bd_files")
    if force:
        flags.append("-force")
    flags_str = " ".join(flags)

    tcl_script = f"""
open_project "{xpr_path.resolve()}"
write_project_tcl {flags_str} "{out_tcl_path.resolve()}"
close_project
exit 0
"""

    vivado_env = get_vivado_env()
    tcl_path = build_dir / "run_write_project_tcl.tcl"
    tcl_path.write_text(tcl_script.strip() + "\n", encoding="utf-8")

    cmd = [vivado_bin, "-mode", "batch", "-nolog", "-nojournal", "-source", str(tcl_path)]
    try:
        res = _run_cmd_pgid(cmd, build_dir, vivado_env, timeout_seconds, pattern_hint="run_write_project_tcl.tcl")
        raw_out = (res.stdout or "") + "\n" + (res.stderr or "")
        log_path.write_text(raw_out, encoding="utf-8")

        if not out_tcl_path.is_file():
            return _format_vivado_failure("write_project_tcl", raw_out, log_path, base_dir=project_dir)

        _, crit_warnings = _extract_vivado_diagnostics(raw_out, project_dir=project_dir)
        size_kb = out_tcl_path.stat().st_size / 1024.0

        report = [
            f"STATUS: PASS - Exported portable project Tcl from '{rel_path(xpr_path, project_dir)}'.",
            f"Exported Script: {rel_path(out_tcl_path, project_dir)} ({size_kb:.1f} KB)",
        ]
        if crit_warnings:
            report.append("Critical Warnings:\n" + "\n".join(f"  {w}" for w in crit_warnings))
        return "\n".join(report)

    except subprocess.TimeoutExpired:
        return f"STATUS: FAIL - `xilinx_write_project_tcl` timed out after {timeout_seconds}s."
    except subprocess.CalledProcessError as e:
        err_out = (e.stdout or "") + "\n" + (e.stderr or "")
        log_path.write_text(err_out, encoding="utf-8")
        return _format_vivado_failure("write_project_tcl", err_out, log_path, base_dir=project_dir)
