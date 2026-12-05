import json
import xml.etree.ElementTree as ET
from pathlib import Path

from .common import rel_path, resolve_llm_path


def _parse_ip_vlnv(component_xml: Path) -> str:
    """Extracts vendor:library:name:version from an IP-XACT component.xml file."""
    try:
        tree = ET.parse(component_xml)
        root = tree.getroot()
        vals = {}
        for elem in root.iter():
            tag = elem.tag.split("}")[-1]
            if tag in ("vendor", "library", "name", "version") and tag not in vals and elem.text:
                vals[tag] = elem.text.strip()
            if len(vals) == 4:
                break
        if len(vals) == 4:
            return f"{vals['vendor']}:{vals['library']}:{vals['name']}:{vals['version']}"
    except Exception:
        pass
    return "unknown_vlnv"


def _parse_board_part(board_xml: Path) -> str:
    """Extracts board_part identifier from a Xilinx board.xml file."""
    try:
        tree = ET.parse(board_xml)
        root = tree.getroot()
        vendor = root.attrib.get("vendor", "")
        name = root.attrib.get("name", "")
        version = ""
        for elem in root.iter():
            if elem.tag.split("}")[-1] == "file_version" and elem.text:
                version = elem.text.strip()
                break
        if vendor and name:
            return f"{vendor}:{name}:part0:{version}" if version else f"{vendor}:{name}"
    except Exception:
        pass
    return board_xml.parent.name


def _inspect_bd_requirements(bd_path: Path) -> dict:
    """Parses a Vivado `.bd` JSON file to extract external IP VLNVs, HDL module refs, and part/board info."""
    info = {"part": "", "board_part": "", "external_ips": [], "hdl_modules": []}
    try:
        data = json.loads(bd_path.read_text(encoding="utf-8", errors="ignore"))
        design = data.get("design", {})
        dinfo = design.get("design_info", {})
        info["part"] = dinfo.get("device", "")
        info["board_part"] = dinfo.get("board_part", "")

        components = design.get("components", {})
        for comp_name, comp in components.items():
            vlnv = comp.get("vlnv", "")
            ref_info = comp.get("reference_info", {})
            if ref_info.get("ref_type") == "hdl":
                ref_name = ref_info.get("ref_name", comp_name)
                info["hdl_modules"].append(f"{comp_name} (module: {ref_name})")
            elif vlnv and not vlnv.startswith("xilinx.com:ip:"):
                info["external_ips"].append(f"{comp_name} ({vlnv})")
    except Exception as e:
        info["parse_error"] = str(e)
    return info


def xilinx_find_libraries(
    search_dir: str = ".",
    bd_file: str = "",
    max_depth: int = 5,
) -> str:
    """
    (Discovery - `.bd` dependency parser + IP-XACT `component.xml` & `board.xml` scanner):
    1. If `bd_file` is provided, parses the `.bd` JSON to list required third-party IP VLNVs
       (e.g., `digilentinc.com:ip:rgb2dvi`), custom HDL module references, and target `part`/`board_part`.
    2. Scans `search_dir` for `component.xml` and `board.xml` files to locate exact `ip_repo_paths`
       and `board_repo_path` directories on disk.
    """
    base_dir = resolve_llm_path(search_dir)
    if not base_dir.is_dir():
        return f"STATUS: ERROR - Search directory does not exist: {search_dir}"

    lines = [f"STATUS: PASS - Library & dependency scan in '{rel_path(base_dir)}':"]

    req_vlnvs: set[str] = set()
    if bd_file and bd_file.strip():
        raw_bd = bd_file.strip()
        bd_path = resolve_llm_path(raw_bd)
        if not bd_path.is_file():
            cand_in_search = resolve_llm_path(str(base_dir / raw_bd))
            if cand_in_search.is_file():
                bd_path = cand_in_search
            else:
                matches = sorted(
                    f for f in base_dir.rglob(Path(raw_bd).name)
                    if f.is_file() and "build" not in f.relative_to(base_dir).parts
                )
                if len(matches) == 1:
                    bd_path = matches[0]
                elif len(matches) > 1:
                    rel_matches = ", ".join(rel_path(m, base_dir) for m in matches)
                    return f"STATUS: ERROR - Multiple `.bd` files matched '{raw_bd}': {rel_matches}. Pass explicit relative path."
                else:
                    return f"STATUS: ERROR - Specified `.bd` file not found: {bd_file}"
  

    ip_repos: dict[Path, list[str]] = {}
    board_repos: dict[Path, list[str]] = {}
    base_parts = len(base_dir.parts)

    for path in sorted(base_dir.rglob("*")):
        if len(path.parts) - base_parts > max_depth:
            continue
        if not path.is_file():
            continue
        fname = path.name.lower()
        if fname == "component.xml":
            vlnv = _parse_ip_vlnv(path)
            ip_dir = path.parent.resolve()
            repo_root = ip_dir.parent if ip_dir.parent != base_dir.parent else ip_dir
            # If IP sits inside `<lib_root>/ip/<core_name>` and `<lib_root>/if` exists (e.g. Digilent vivado-library),
            # register `<lib_root>` so Vivado loads both `ip/` cores and `if/` bus interface definitions (TMDS, etc.).
            if repo_root.name.lower() == "ip" and (repo_root.parent / "if").is_dir():
                repo_root = repo_root.parent
            marker = " [MATCHES BD]" if vlnv in req_vlnvs else ""
            ip_repos.setdefault(repo_root, []).append(f"{vlnv} ({ip_dir.name}/){marker}")
        elif fname == "board.xml":
            bpart = _parse_board_part(path)
            repo_root = path.parent.parent.resolve()
            board_repos.setdefault(repo_root, []).append(f"{bpart} ({path.parent.name}/)")

    if ip_repos:
        lines.append("Detected IP Repositories (`ip_repo_paths`):")
        for repo, cores in ip_repos.items():
            lines.append(f"  - Repo Path: {rel_path(repo, base_dir)}")
            for c in cores[:20]:
                lines.append(f"      * {c}")
    else:
        lines.append("Detected IP Repositories: None found.")

    if board_repos:
        lines.append("Detected Board Repositories (`board_repo_path`):")
        for repo, boards in board_repos.items():
            lines.append(f"  - Board Repo Path: {rel_path(repo, base_dir)}")
            for b in boards:
                lines.append(f"      * {b}")
    else:
        lines.append("Detected Board Repositories: None found.")


    return "\n".join(lines)
