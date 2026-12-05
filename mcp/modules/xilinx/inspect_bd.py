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


def _locate_bd_project(project_dir: Path, bd_name: str = "") -> tuple[bool, Path | str, Path | str]:
    """
    Locates the `.xpr` project and `.bd` file inside `<project_dir>/build/bd_proj/`
    without silent multi-design guessing.
    """
    bd_proj_dir = project_dir / "build" / "bd_proj"
    if not bd_proj_dir.is_dir():
        return False, "STATUS: ERROR - Block Design project directory `build/bd_proj` not found. Call `xilinx_create_bd` first.", ""

    if bd_name and bd_name.strip():
        clean = bd_name.strip()
        xpr = bd_proj_dir / f"{clean}.xpr"
        bds = list(bd_proj_dir.rglob(f"{clean}.bd"))
        if not xpr.is_file() or len(bds) != 1:
            return False, f"STATUS: ERROR - Block Design '{clean}' not found in `build/bd_proj`.", ""
        return True, xpr, bds[0]

    xprs = sorted(bd_proj_dir.glob("*.xpr"))
    if len(xprs) == 0:
        return False, "STATUS: ERROR - No `.xpr` project found in `build/bd_proj`. Call `xilinx_create_bd` first.", ""
    if len(xprs) > 1:
        names = ", ".join(p.stem for p in xprs)
        return False, f"STATUS: ERROR - Multiple BD projects found ({names}). Pass explicit `bd_name`.", ""

    bds = sorted(bd_proj_dir.rglob("*.bd"))
    if len(bds) != 1:
        return False, f"STATUS: ERROR - Expected exactly 1 `.bd` file in `build/bd_proj`, found {len(bds)}.", ""

    return True, xprs[0], bds[0]


def xilinx_inspect_bd(
    work_dir: str = ".",
    bd_name: str = "",
    timeout_seconds: int = 90,
) -> str:
    """
    BD Inspection (Atomic - Vivado `open_bd_design` + `get_bd_cells` / `get_bd_pins` / `get_bd_intf_pins`):
    Inspects the persistent Block Design in `build/bd_proj/` and lists all IP cells (with VLNV),
    external ports/interfaces, exact pin & interface names, connection status, and AXI address segments.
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
    log_path = bd_proj_dir / "inspect_bd.log"

    tcl_script = f"""
open_project "{xpr_path}"
open_bd_design "{bd_file}"

puts "BD_DESIGN: [get_property NAME [current_bd_design]]"

set ext_ports [get_bd_ports -quiet]
puts "BD_EXT_PORTS_COUNT: [llength $ext_ports]"
foreach p $ext_ports {{
    set dir [get_property DIR $p]
    set left [get_property LEFT $p]
    set right [get_property RIGHT $p]
    set width_str [expr {{$left ne "" ? "\\[$left:$right\\]" : ""}}]
    puts "  EXT_PORT: [get_property NAME $p]$width_str (DIR=$dir)"
}}

set ext_intf [get_bd_intf_ports -quiet]
puts "BD_EXT_INTF_COUNT: [llength $ext_intf]"
foreach ip $ext_intf {{
    set mode [get_property MODE $ip]
    set vlnv [get_property VLNV $ip]
    puts "  EXT_INTF: [get_property NAME $ip] (MODE=$mode, VLNV=$vlnv)"
}}

set cells [get_bd_cells -quiet]
puts "BD_CELLS_COUNT: [llength $cells]"
foreach c $cells {{
    set cname [get_property NAME $c]
    set ctype [get_property TYPE $c]
    set vlnv ""
    catch {{set vlnv [get_property VLNV $c]}}
    puts "  CELL: $cname (TYPE=$ctype, VLNV=$vlnv)"

    foreach ip [get_bd_intf_pins -quiet -of_objects $c] {{
        set pname [get_property NAME $ip]
        set mode [get_property MODE $ip]
        set net [get_bd_intf_nets -quiet -of_objects $ip]
        set conn [expr {{[llength $net] > 0 ? "CONNECTED([lindex $net 0])" : "UNCONNECTED"}}]
        puts "    INTF_PIN: $cname/$pname (MODE=$mode) -> $conn"
    }}

    foreach p [get_bd_pins -quiet -of_objects $c] {{
        set pname [get_property NAME $p]
        set dir [get_property DIR $p]
        set ptype [get_property TYPE $p]
        set net [get_bd_nets -quiet -of_objects $p]
        if {{[llength $net] > 0}} {{
            set conn "CONNECTED([lindex $net 0])"
        }} else {{
            set parent_intf [get_bd_intf_pins -quiet -of_objects $p]
            if {{[llength $parent_intf] > 0}} {{
                set p_inet [get_bd_intf_nets -quiet -of_objects [lindex $parent_intf 0]]
                if {{[llength $p_inet] > 0}} {{
                    set conn "CONNECTED_VIA_INTF([lindex $parent_intf 0] -> [lindex $p_inet 0])"
                }} else {{
                    set conn "UNCONNECTED_INTF_MEMBER([lindex $parent_intf 0])"
                }}
            }} else {{
                set conn "UNCONNECTED"
            }}
        }}
        puts "    PIN: $cname/$pname (DIR=$dir, TYPE=$ptype) -> $conn"
    }}

}}

set segs [get_bd_addr_segs -quiet -hierarchical]
if {{[llength $segs] > 0}} {{
    puts "BD_ADDR_SEGS:"
    foreach s $segs {{
        set offset ""
        set range ""
        catch {{set offset [get_property OFFSET $s]}}
        catch {{set range [get_property RANGE $s]}}
        if {{$offset ne ""}} {{
            puts "  ADDR_SEG: $s | OFFSET=$offset | RANGE=$range"
        }}
    }}
}}

close_project
exit 0
"""

    vivado_env = get_vivado_env()
    tcl_path = bd_proj_dir / "run_inspect_bd.tcl"
    tcl_path.write_text(tcl_script.strip() + "\n", encoding="utf-8")

    cmd = [vivado_bin, "-mode", "batch", "-nolog", "-nojournal", "-source", str(tcl_path)]
    try:
        res = _run_cmd_pgid(cmd, bd_proj_dir, vivado_env, timeout_seconds, pattern_hint="run_inspect_bd.tcl")
        raw_out = (res.stdout or "") + "\n" + (res.stderr or "")
        log_path.write_text(raw_out, encoding="utf-8")

        prefixes = (
            "BD_DESIGN:",
            "BD_EXT_PORTS_COUNT:",
            "EXT_PORT:",
            "BD_EXT_INTF_COUNT:",
            "EXT_INTF:",
            "BD_CELLS_COUNT:",
            "CELL:",
            "INTF_PIN:",
            "PIN:",
            "BD_ADDR_SEGS:",
            "ADDR_SEG:",
        )
        parsed = [line.rstrip() for line in raw_out.splitlines() if line.strip().startswith(prefixes)]
        return (
            f"STATUS: PASS - Block Design inspection ({rel_path(xpr_path, project_dir)}):\n"
            + "\n".join(parsed)
        )

    except subprocess.TimeoutExpired:
        return f"STATUS: FAIL - `xilinx_inspect_bd` timed out after {timeout_seconds}s."
    except subprocess.CalledProcessError as e:
        err_out = (e.stdout or "") + "\n" + (e.stderr or "")
        log_path.write_text(err_out, encoding="utf-8")
        return _format_vivado_failure("inspect_bd", err_out, log_path, base_dir=project_dir)
