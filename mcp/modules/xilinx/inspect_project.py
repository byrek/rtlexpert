import re
from pathlib import Path

from .common import rel_path, resolve_llm_path


def xilinx_inspect_project(work_dir: str = ".") -> str:
    """
    Step 0 (Discovery & Pipeline State Check): Fast pure-Python inspection of `work_dir`.
    Lists RTL modules (with parsed ports), testbenches, XDC/XPR files, and evaluates
    the exact completion state ([DONE] / [STALE] / [PENDING]) of all build stages in `build/`.
    """
    project_dir = resolve_llm_path(work_dir)
    if not project_dir.is_dir():
        return f"STATUS: ERROR - Directory does not exist: {work_dir}"

    rtl_files = []
    tb_files = []
    for ext in ("*.sv", "*.v"):
        for f in sorted(project_dir.glob(ext)):
            if f.name.startswith("tb_") or f.name == "tb_generated.v":
                tb_files.append(f)
            else:
                rtl_files.append(f)

    xdc_files = sorted(project_dir.glob("*.xdc"))
    xpr_files = sorted(project_dir.glob("*.xpr"))

    bd_files = sorted(
        f for f in project_dir.rglob("*.bd")
        if "build" not in f.relative_to(project_dir).parts or "bd_proj" in f.relative_to(project_dir).parts
    )

    has_local_repos = any(project_dir.glob("**/component.xml")) or any(project_dir.glob("**/board.xml"))


    source_files = rtl_files + xdc_files
    latest_src_mtime = max((f.stat().st_mtime for f in source_files), default=0.0)

    module_summaries = []
    mod_re = re.compile(r"\bmodule\s+([a-zA-Z_][a-zA-Z0-9_$]*)\s*(?:#\s*\([\s\S]*?\))?\s*\(([\s\S]*?)\)\s*;")
    for f in rtl_files:
        text = f.read_text(encoding="utf-8", errors="ignore")
        clean_text = re.sub(r"//.*", "", text)
        matches = mod_re.findall(clean_text)
        if matches:
            for mod_name, port_block in matches:
                ports = [" ".join(p.strip().split()) for p in port_block.split(",") if p.strip()]
                module_summaries.append(f"  - {f.name}: module `{mod_name}` | ports: {', '.join(ports)}")
        else:
            module_summaries.append(f"  - {f.name}: (no module header parsed)")

    build_dir = project_dir / "build"
    synth_dcp = build_dir / "post_synth.dcp"
    ila_dcp = build_dir / "post_ila.dcp"
    route_dcp = build_dir / "post_route.dcp"

    bit_files = sorted(build_dir.glob("*.bit")) if build_dir.is_dir() else []
    bin_files = sorted(build_dir.glob("*.bin")) if build_dir.is_dir() else []
    ltx_files = sorted(build_dir.glob("*.ltx")) if build_dir.is_dir() else []
    xsa_files = sorted(build_dir.glob("*.xsa")) if build_dir.is_dir() else []
    hw_artifacts = bit_files + bin_files + ltx_files + xsa_files

    def _stage_state(path: Path) -> str:
        if not path.is_file():
            return "PENDING"
        if latest_src_mtime > 0 and path.stat().st_mtime < latest_src_mtime:
            return "STALE (sources modified after build)"
        return "DONE"

    s1_state = _stage_state(synth_dcp)
    s2_state = _stage_state(ila_dcp) if ila_dcp.is_file() else "SKIPPED / NOT INSERTED"
    s3_state = _stage_state(route_dcp)

    s4_outputs = bit_files + bin_files + xsa_files
    if s4_outputs:
        newest_art_mtime = max(f.stat().st_mtime for f in s4_outputs)
        if latest_src_mtime > 0 and newest_art_mtime < latest_src_mtime:
            s4_state = "STALE (sources modified after bitstream/XSA generation)"
        else:
            s4_state = "DONE"
    else:
        s4_state = "PENDING"

    if s4_state == "DONE":
        next_action = (
            "PROJECT READY FOR HARDWARE / PETALINUX: Artifacts in `build/` are up-to-date. "
            "Do NOT rebuild unless requested; proceed to `xilinx_program_hw_devices` or `xilinx_run_hw_ila`."
        )
    elif s3_state == "DONE":
        next_action = "Call Step 4 (`xilinx_write_bitstream`) to generate .bit/.bin/.ltx/.xsa files."
    elif s1_state == "DONE":
        if s2_state == "DONE":
            next_action = "Call Step 3 (`xilinx_implement_design`) to run place & route on `build/post_ila.dcp`."
        else:
            next_action = "Call Step 2 (`xilinx_setup_debug`) to add ILA probes, OR Step 3 (`xilinx_implement_design`) directly."
    else:
        next_action = "Call Step 1 (`xilinx_synth_design`) to synthesize the RTL design from scratch."

    pipeline_lines = [
        f"  - Step 1 [xilinx_synth_design]     : {s1_state}",
        f"  - Step 2 [xilinx_setup_debug]      : {s2_state}",
        f"  - Step 3 [xilinx_implement_design] : {s3_state}",
        f"  - Step 4 [xilinx_write_bitstream]  : {s4_state}",
    ]

    report = [
        f"STATUS: PASS - Project inspection for '{rel_path(project_dir)}':",
        f"Recommended Next Action: {next_action}",
        "Pipeline Stage Status:\n" + "\n".join(pipeline_lines),
        "RTL Source Files & Modules:\n" + ("\n".join(module_summaries) if module_summaries else "  - None found"),
        "Testbenches: " + (", ".join(f.name for f in tb_files) if tb_files else "None"),
        "XDC Constraints: " + (", ".join(f.name for f in xdc_files) if xdc_files else "None (native Vivado DRC UCIO-1/NSTD-1 will require pinout XDC at bitstream stage unless design uses internal PS7 clocks)"),
    ]
    if xpr_files:
        report.append("Vivado Project Files (.xpr): " + ", ".join(f.name for f in xpr_files))
    if bd_files:
        report.append(
            "Block Designs (.bd): "
            + ", ".join(rel_path(f, project_dir) for f in bd_files)
            + " (use `xilinx_find_libraries` / `xilinx_create_bd` / `xilinx_inspect_bd` to inspect BD dependencies and cells)"
        )
    elif has_local_repos:
        report.append(
            "Local IP/Board Definitions Detected: call `xilinx_find_libraries` to discover exact `ip_repo_paths` / `board_repo_path`."
        )

    if hw_artifacts:
        rel_artifacts = [rel_path(f, project_dir) for f in hw_artifacts]
        report.append("Hardware & PetaLinux Artifacts (in build/): " + ", ".join(rel_artifacts))

    return "\n".join(report)
