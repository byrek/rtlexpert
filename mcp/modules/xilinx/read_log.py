import re
from pathlib import Path

from .common import rel_path, resolve_llm_path
from path_utils import sanitize_project_prefix

_MSG_ID_RE = re.compile(r"^(ERROR|CRITICAL WARNING|WARNING|INFO):\s*\[([^\]]+)\]")
_SEV_ORDER = {"ERROR": 0, "CRITICAL WARNING": 1, "WARNING": 2, "INFO": 3}


def xilinx_read_log(
    work_dir: str = ".",
    log_file: str = "build/synth.log",
    filter_pattern: str = "ERROR|CRITICAL WARNING|WARNING",
    expand_id: str = "",
    tail_lines: int = 40,
) -> str:
    """
    (Vivado Messages-style Log & Report Reader): Safely inspects Vivado `.log` or `.rpt`
    files inside `<work_dir>/build/`. By default, folds repeated Vivado message IDs
    (e.g. `[Board 49-26]`, `[Place 30-68]`) just like the Vivado GUI Messages window—showing
    the first occurrence plus `(+N more [ID])`—and lets the agent expand any specific ID via `expand_id`.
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
        avail = (
            sorted(
                rel_path(f, project_dir)
                for f in build_dir.rglob("*")
                if f.is_file() and f.suffix in (".log", ".rpt")
            )
            if build_dir.is_dir()
            else []
        )
        hint = f" Available logs/reports: {', '.join(avail[:20])}" if avail else ""
        return f"STATUS: ERROR - Log/report file not found: {log_file}.{hint}"

    raw_text = target.read_text(encoding="utf-8", errors="ignore")
    clean_text = sanitize_project_prefix(raw_text, project_dir)
    all_lines = clean_text.splitlines()

    # Mode 1: Expand a specific Vivado Message ID (e.g. expand_id="Place 30-68")
    if expand_id and expand_id.strip():
        clean_id = expand_id.strip().strip("[]")
        id_rx = re.compile(rf"\[{re.escape(clean_id)}\]", re.IGNORECASE)
        matched = [l.rstrip() for l in all_lines if id_rx.search(l)]
        selected = matched[:tail_lines]
        header = (
            f"STATUS: PASS - Expanded [{clean_id}] in '{rel_path(target, project_dir)}' "
            f"(showing {len(selected)}/{len(matched)} occurrences):"
        )
        out_txt = header + ("\n" + "\n".join(selected) if selected else "\n(No occurrences found.)")
        return out_txt[:6000]

    # Mode 2: Regex filter with Vivado-style Message ID folding
    if filter_pattern and filter_pattern.strip():
        try:
            rx = re.compile(filter_pattern.strip(), re.IGNORECASE)
        except re.error as e:
            return f"STATUS: ERROR - Invalid regex `filter_pattern`: {e}"
        matched = [l.rstrip() for l in all_lines if rx.search(l)]
    else:
        matched = [l.rstrip() for l in all_lines[-tail_lines:]]

    if not matched:
        return (
            f"STATUS: PASS - Inspected '{rel_path(target, project_dir)}' "
            f"(0 lines matched '{filter_pattern.strip()}')."
        )

    # Fold repeated Vivado [Category Code-Num] messages just like Vivado GUI Messages tab
    grouped: dict[tuple[int, str], list[str]] = {}
    ungrouped: list[str] = []
    for line in matched:
        m = _MSG_ID_RE.match(line.strip())
        if m:
            sev = m.group(1)
            msg_id = m.group(2)
            key = (_SEV_ORDER.get(sev, 9), msg_id)
            grouped.setdefault(key, []).append(line.strip())
        else:
            ungrouped.append(line.strip())

    folded_output: list[str] = []
    for (_, msg_id), occurrences in sorted(grouped.items(), key=lambda kv: kv[0]):
        first_line = occurrences[0]
        extra = len(occurrences) - 1
        if extra > 0:
            folded_output.append(f"{first_line}  (+{extra} more [{msg_id}]; pass expand_id=\"{msg_id}\" to inspect all)")
        else:
            folded_output.append(first_line)

    for uline in ungrouped:
        folded_output.append(uline)

    selected_out = folded_output[:tail_lines]
    header = (
        f"STATUS: PASS - Vivado Messages summary for '{rel_path(target, project_dir)}' "
        f"({len(matched)} matching lines folded into {len(grouped)} unique IDs + {len(ungrouped)} lines, showing {len(selected_out)}):"
    )
    out_txt = header + "\n" + "\n".join(selected_out)
    if len(out_txt) > 6000:
        out_txt = out_txt[:6000] + "\n... (output truncated at 6000 chars to protect context window)."
    return out_txt
