import re
from pathlib import Path

from .common import rel_path, resolve_llm_path
from path_utils import sanitize_project_prefix


def xilinx_read_log(
    work_dir: str = ".",
    log_file: str = "build/synth.log",
    filter_pattern: str = "ERROR|CRITICAL WARNING|WARNING",
    tail_lines: int = 40,
) -> str:
    """
    (Log & Report Reader): Safely reads and filters Vivado `.log` or `.rpt` files inside
    `<work_dir>/build/` using regex filtering and strict line caps so large Vivado logs
    never overflow the LLM context window.
    """
    if tail_lines < 1 or tail_lines > 150:
        return f"STATUS: ERROR - `tail_lines` must be between 1 and 150, got {tail_lines}."

    project_dir = resolve_llm_path(work_dir)
    if not project_dir.is_dir():
        return f"STATUS: ERROR - Working directory does not exist: {work_dir}"

    target = (
        resolve_llm_path(str(project_dir / log_file))
        if not Path(log_file).is_absolute()
        else resolve_llm_path(log_file)
    )
    if not target.is_file():
        build_dir = project_dir / "build"
        avail = sorted(rel_path(f, project_dir) for f in build_dir.rglob("*") if f.is_file() and f.suffix in (".log", ".rpt")) if build_dir.is_dir() else []
        hint = f" Available logs/reports: {', '.join(avail[:20])}" if avail else ""
        return f"STATUS: ERROR - Log/report file not found: {log_file}.{hint}"

    raw_text = target.read_text(encoding="utf-8", errors="ignore")
    clean_text = sanitize_project_prefix(raw_text, project_dir)
    all_lines = clean_text.splitlines()

    if filter_pattern and filter_pattern.strip():
        try:
            rx = re.compile(filter_pattern.strip(), re.IGNORECASE)
        except re.error as e:
            return f"STATUS: ERROR - Invalid regex `filter_pattern`: {e}"
        matched = [l.rstrip() for l in all_lines if rx.search(l)]
        selected = matched[-tail_lines:]
        header = (
            f"STATUS: PASS - Filtered '{rel_path(target, project_dir)}' "
            f"(matched {len(matched)}/{len(all_lines)} lines for '{filter_pattern.strip()}', showing last {len(selected)}):"
        )
    else:
        selected = [l.rstrip() for l in all_lines[-tail_lines:]]
        header = f"STATUS: PASS - Tail of '{rel_path(target, project_dir)}' (last {len(selected)}/{len(all_lines)} lines):"

    if not selected:
        return header + "\n(No matching lines found.)"

    return header + "\n" + "\n".join(selected)
