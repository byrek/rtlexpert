import shutil
import subprocess
from pathlib import Path

from .common import (
    _format_vivado_failure,
    _run_cmd_pgid,
    get_vivado_env,
    rel_path,
    resolve_llm_path,
)
from .inspect_bd import _locate_bd_project


def _check_repo_timestamps(xpr_path: Path, bd_proj_dir: Path) -> list[str]:
    """
    Compares mtime of IP repository sources (`component.xml` and HDL inside `ip_repo_paths`)
    against generated `.xci` files in `build/bd_proj/` to catch unbumped CI/CD IP edits.
    """
    import re

    stale_notes = []
    if not xpr_path.is_file():
        return stale_notes

    xpr_text = xpr_path.read_text(encoding="utf-8", errors="ignore")
    m_repo = re.search(r'<Option Name="IPRepoPath" Val="([^"]+)"', xpr_text)
    if not m_repo or not m_repo.group(1).strip():
        return stale_notes

    repo_dirs = [
        Path(p.strip().replace("$PPRDIR", str(xpr_path.parent))).resolve()
        for p in m_repo.group(1).split(";")
        if p.strip()
    ]
    xci_files = sorted(bd_proj_dir.rglob("*.xci"))
    if not xci_files:
        return stale_notes

    oldest_xci_mtime = min(f.stat().st_mtime for f in xci_files)

    for rdir in repo_dirs:
        if not rdir.is_dir():
            stale_notes.append(f"  - MISSING_REPO: IP repository path no longer exists: {rel_path(rdir, xpr_path.parent.parent.parent)}")
            continue
        for comp_xml in sorted(rdir.rglob("component.xml")):
            ip_root = comp_xml.parent
            newest_src = max(
                (f.stat().st_mtime for f in ip_root.rglob("*") if f.is_file()),
                default=0.0,
            )
            if newest_src > oldest_xci_mtime:
                stale_notes.append(
                    f"  - REPO_MODIFIED: IP package '{ip_root.name}' (`component.xml` / sources) was modified AFTER project `.xci` generation."
                )
    


def xilinx_report_ip_status(
    work_dir: str = ".",
    bd_name: str = "",
    timeout_seconds: int = 120,
) -> str:
    """
    (Atomic - Vivado `update_ip_catalog` + `report_ip_status`): Checks whether all IP cores
    in the Block Design (`build/bd_proj/`) are up-to-date against `ip_repo_paths` and Xilinx
    catalog revisions. Never performs silent `upgrade_ip`—emits an explicit prompt asking
    the user whether to upgrade stale/modified IP cores for CI/CD safety.
    """
    vivado_bin = shutil.which("vivado")
    if not vivado_bin:
        return "STATUS: ERROR - 'vivado' was not found in PATH."

    project_dir = resolve_llm_path(work_dir)
    if not project_dir.is_dir():
        return f"STATUS: ERROR - Working directory does not exist: {work_dir}"

    ok, xpr_or_err, bd_path = _locate_bd_project(project_dir, bd_name)
    if not ok:
        return str(xpr_or_err)

    xpr_path = Path(xpr_or_err)
    bd_file = Path(bd_path)
    bd_proj_dir = xpr_path.parent
    rpt_path = bd_proj_dir / "ip_status.rpt"
    log_path = bd_proj_dir / "report_ip_status.log"

    repo_stale_notes = _check_repo_timestamps(xpr_path, bd_proj_dir)

    tcl_script = f"""
open_project "{xpr_path}"
update_ip_catalog -rebuild -quiet
open_bd_design "{bd_file}"

report_ip_status -file "{rpt_path}"

set ips [get_ips -quiet]
puts "IP_TOTAL_COUNT: [llength $ips]"
foreach ip $ips {{
    set vlnv [get_property IPDEF $ip]
    set locked [get_property IS_LOCKED $ip]
    set upg [get_property UPGRADE_VERSIONS $ip]
    set rev ""
    catch {{set rev [get_property CORE_REVISION $ip]}}
    set status "UP_TO_DATE"
    if {{$locked}} {{
        set status "LOCKED"
    }} elseif {{$upg ne ""}} {{
        set status "UPGRADE_AVAILABLE ($upg)"
    }}
    puts "  IP_ITEM: $ip | VLNV=$vlnv | REV=$rev | STATUS=$status"
}}

close_project
exit 0
"""

    vivado_env = get_vivado_env()
    tcl_path = bd_proj_dir / "run_report_ip_status.tcl"
    tcl_path.write_text(tcl_script.strip() + "\n", encoding="utf-8")

    cmd = [vivado_bin, "-mode", "batch", "-nolog", "-nojournal", "-source", str(tcl_path)]
    try:
        res = _run_cmd_pgid(cmd, bd_proj_dir, vivado_env, timeout_seconds, pattern_hint="run_report_ip_status.tcl")
        raw_out = (res.stdout or "") + "\n" + (res.stderr or "")
        log_path.write_text(raw_out, encoding="utf-8")

        ip_lines = [
            line.rstrip()
            for line in raw_out.splitlines()
            if line.strip().startswith(("IP_TOTAL_COUNT:", "IP_ITEM:"))
        ]

        needs_attention = bool(repo_stale_notes) or any(
            ("UPGRADE_AVAILABLE" in l or "LOCKED" in l) for l in ip_lines
        )

        report = [
            f"STATUS: PASS - IP status check completed for '{bd_file.stem}'. (Report: {rel_path(rpt_path, project_dir)})",
        ]
        if ip_lines:
            report.append("Vivado IP Catalog Status:\n" + "\n".join(ip_lines))
        if repo_stale_notes:
            report.append("Repository Timestamp Check (CI/CD):\n" + "\n".join(repo_stale_notes))

        if needs_attention:
            report.append(
                "\nACTION REQUIRED (ASK USER BEFORE UPGRADING):\n"
                "  - One or more IP cores in the Block Design are out-of-date, locked, or modified in the IP repository.\n"
                "  - Do NOT silently overwrite or ignore IP revisions—inform the user which IP core changed and ask whether to upgrade/regenerate the IP."
            )
        else:
            report.append("Summary: All IP cores are UP_TO_DATE with repository definitions.")

        return "\n".join(report)

    except subprocess.TimeoutExpired:
        return f"STATUS: FAIL - `xilinx_report_ip_status` timed out after {timeout_seconds}s."
    except subprocess.CalledProcessError as e:
        err_out = (e.stdout or "") + "\n" + (e.stderr or "")
        log_path.write_text(err_out, encoding="utf-8")
        return _format_vivado_failure("report_ip_status", err_out, log_path, base_dir=project_dir)
