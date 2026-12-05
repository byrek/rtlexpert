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


def xilinx_create_bd(
    work_dir: str,
    part: str,
    bd_name: str = "gpu",
    source_bd_file: str = "",
    ip_repo_paths: str = "",
    board_part: str = "",
    board_repo_path: str = "",
    force: bool = True,
    timeout_seconds: int = 180,
) -> str:
    """
    BD Step 1 (Atomic - Vivado `create_project` + `create_bd_design` / `import_files`):
    Creates a persistent Vivado project in `build/bd_proj/` (openable in Vivado GUI),
    optionally configures `board.repoPaths` / `board_part` and `ip_repo_paths` (for custom IP
    such as `rgb2dvi`), adds local `.v`/`.sv` RTL modules from `work_dir`, and either creates
    a new Block Design or imports an existing `.bd` / `.tcl` design.
    """
    if not part or not part.strip():
        return "STATUS: ERROR - `part` is required (e.g., 'xc7z020clg484-1'). Never guess target FPGA part."

    if not bd_name or not bd_name.strip():
        return "STATUS: ERROR - `bd_name` is required (e.g., 'gpu')."

    clean_part = part.strip()
    clean_bd = bd_name.strip()

    vivado_bin = shutil.which("vivado")
    if not vivado_bin:
        return "STATUS: ERROR - 'vivado' was not found in PATH."

    project_dir = resolve_llm_path(work_dir)
    if not project_dir.is_dir():
        return f"STATUS: ERROR - Working directory does not exist: {work_dir}"

    bd_proj_dir = project_dir / "build" / "bd_proj"
    if bd_proj_dir.exists() and not force:
        return (
            f"STATUS: ERROR - Block Design project directory '{rel_path(bd_proj_dir, project_dir)}' already exists. "
            "Pass `force=True` to overwrite or use `xilinx_inspect_bd` to inspect the existing design."
        )

    if bd_proj_dir.exists():
        shutil.rmtree(bd_proj_dir, ignore_errors=True)
    bd_proj_dir.mkdir(parents=True, exist_ok=True)

    xpr_path = bd_proj_dir / f"{clean_bd}.xpr"
    log_path = bd_proj_dir / "create_bd.log"

    board_tcl_lines = []
    if board_repo_path and board_repo_path.strip():
        resolved_repo = resolve_llm_path(board_repo_path)
        if not resolved_repo.is_dir():
            return f"STATUS: ERROR - Provided `board_repo_path` does not exist: {board_repo_path}"
        board_tcl_lines.append(f'set_param board.repoPaths [list "{resolved_repo}"]')

    if board_part and board_part.strip():
        board_tcl_lines.append(f'set_property board_part "{board_part.strip()}" [current_project]')

    ip_repo_tcl = ""
    if ip_repo_paths and ip_repo_paths.strip():
        repo_list = []
        for r in ip_repo_paths.split(","):
            r = r.strip()
            if not r:
                continue
            resolved_ip = (
                resolve_llm_path(str(project_dir / r))
                if not Path(r).is_absolute()
                else resolve_llm_path(r)
            )
            if not resolved_ip.is_dir():
                return f"STATUS: ERROR - Provided `ip_repo_paths` directory not found: {r}"
            repo_list.append(f'"{resolved_ip}"')
        if repo_list:
            ip_repo_tcl = (
                f'set_property ip_repo_paths [list {" ".join(repo_list)}] [current_project]\n'
                f'update_ip_catalog -rebuild'
            )

    local_hdl_lines = []
    for ext in ("*.sv", "*.v"):
        for f in sorted(project_dir.glob(ext)):
            if not f.name.startswith("tb_") and not f.name.endswith("_wrapper.v"):
                local_hdl_lines.append(f'add_files -norecurse "{f.resolve()}"')
    if local_hdl_lines:
        local_hdl_lines.append("update_compile_order -fileset sources_1")
    hdl_setup_tcl = "\n".join(local_hdl_lines)

    if source_bd_file and source_bd_file.strip():
        raw_src = source_bd_file.strip()
        src_path = (
            resolve_llm_path(str(project_dir / raw_src))
            if not Path(raw_src).is_absolute()
            else resolve_llm_path(raw_src)
        )
        if not src_path.is_file():
            matches = sorted(
                f for f in project_dir.rglob(Path(raw_src).name)
                if f.is_file() and "build" not in f.relative_to(project_dir).parts
            )
            if len(matches) == 1:
                src_path = matches[0]
            elif len(matches) > 1:
                rel_matches = ", ".join(rel_path(m, project_dir) for m in matches)
                return f"STATUS: ERROR - Multiple files matched '{raw_src}': {rel_matches}. Pass explicit relative path."
            else:
                return f"STATUS: ERROR - Provided `source_bd_file` not found: {source_bd_file}"

        if src_path.suffix.lower() == ".tcl":
            bd_init_tcl = (
                f'source "{src_path}"\n'
                f'set loaded_bds [get_bd_designs -quiet]\n'
                f'if {{[llength $loaded_bds] == 0}} {{ puts "ERROR: No BD design created by {src_path.name}"; exit 1 }}\n'
                f'current_bd_design [lindex $loaded_bds 0]'
            )
        elif src_path.suffix.lower() == ".bd":
            bd_init_tcl = (
                f'import_files -norecurse "{src_path}"\n'
                f'open_bd_design [get_files "{src_path.name}"]'
            )
        else:
            return f"STATUS: ERROR - Unsupported `source_bd_file` extension '{src_path.suffix}'. Use '.tcl' or '.bd'."
    else:
        bd_init_tcl = f'create_bd_design "{clean_bd}"'

    tcl_script = f"""
create_project -force "{clean_bd}" "{bd_proj_dir}" -part "{clean_part}"
{chr(10).join(board_tcl_lines)}
{ip_repo_tcl}
{hdl_setup_tcl}
{bd_init_tcl}
set active_bd_name [get_property NAME [current_bd_design]]
save_bd_design
write_bd_tcl -force "{bd_proj_dir}/${{active_bd_name}}.tcl"
puts "BD_READY_NAME: $active_bd_name"
close_project
exit 0
"""

    vivado_env = get_vivado_env()
    tcl_path = bd_proj_dir / "run_create_bd.tcl"
    tcl_path.write_text(tcl_script.strip() + "\n", encoding="utf-8")

    cmd = [vivado_bin, "-mode", "batch", "-nolog", "-nojournal", "-source", str(tcl_path)]
    try:
        res = _run_cmd_pgid(cmd, bd_proj_dir, vivado_env, timeout_seconds, pattern_hint="run_create_bd.tcl")
        raw_out = (res.stdout or "") + "\n" + (res.stderr or "")
        log_path.write_text(raw_out, encoding="utf-8")

        active_name = clean_bd
        for line in raw_out.splitlines():
            if line.strip().startswith("BD_READY_NAME:"):
                active_name = line.split(":", 1)[1].strip()

        tcl_export_path = bd_proj_dir / f"{active_name}.tcl"
        _, crit_warnings = _extract_vivado_diagnostics(raw_out, project_dir=project_dir)
        report = [
            f"STATUS: PASS - Block Design '{active_name}' ready for part '{clean_part}'.",
            f"Vivado GUI Project: {rel_path(xpr_path, project_dir)} (open in Vivado GUI anytime to view schematic)",
            f"Exported BD TCL: {rel_path(tcl_export_path, project_dir)} (Full log: {rel_path(log_path, project_dir)})",
        ]
        if crit_warnings:
            report.append("Critical Warnings:\n" + "\n".join(f"  {w}" for w in crit_warnings))
        report.append("Next Action: Call `xilinx_report_ip_status` or `xilinx_inspect_bd` to inspect IP cores, pins, interfaces, and address segments.")
        return "\n".join(report)

    except subprocess.TimeoutExpired:
        return f"STATUS: FAIL - `xilinx_create_bd` timed out after {timeout_seconds}s."
    except subprocess.CalledProcessError as e:
        err_out = (e.stdout or "") + "\n" + (e.stderr or "")
        log_path.write_text(err_out, encoding="utf-8")
        return _format_vivado_failure("create_bd", err_out, log_path, base_dir=project_dir)
