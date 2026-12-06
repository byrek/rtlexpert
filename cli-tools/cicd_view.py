#!/usr/bin/env python3
"""Interactive ncurses TUI dashboard for RTLExpert CI/CD history and toolchain manifest."""

import argparse
import curses
import json
from pathlib import Path
import time
from typing import Any


def resolve_build_dir(target_path: Path) -> Path:
    if target_path.is_file():
        return target_path.parent
    if (target_path / "cicd_history.jsonl").is_file() or (target_path / "cicd_manifest.json").is_file():
        return target_path
    return target_path / "build"


def fmt_duration(seconds: float | None) -> str:
    if seconds is None:
        return "-"
    if seconds == 0:
        return "0.0s"
    total_sec = int(seconds)
    frac = seconds - total_sec
    hrs, rem = divmod(total_sec, 3600)
    mins, secs = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs}h{mins:02d}m{secs:02d}s"
    if mins > 0:
        return f"{mins}m{secs:02d}s"
    return f"{secs + frac:.1f}s"


def load_cicd_data(build_dir: Path) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    manifest_file = build_dir / "cicd_manifest.json"
    history_file = build_dir / "cicd_history.jsonl"

    manifest = None
    if manifest_file.is_file():
        try:
            manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
        except Exception:
            manifest = None

    records: list[dict[str, Any]] = []
    if history_file.is_file():
        try:
            for line in history_file.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    records.append(json.loads(line))
        except Exception:
            pass

    return manifest, records


def _safe_addstr(win: Any, y: int, x: int, text: str, attr: int = 0) -> None:
    max_y, max_x = win.getmaxyx()
    if y < 0 or y >= max_y or x >= max_x:
        return
    clipped = text[: max_x - x - 1]
    if clipped:
        try:
            win.addstr(y, x, clipped, attr)
        except curses.error:
            pass
STAGE_SLOTS = [
    ("stage1_lint_sim", "S1:LINT"),
    ("stage2_synth_structural", "S2:SYNTH"),
    ("stage3_pnr_signoff", "S3:PNR"),
    ("stage4_release_artifacts", "S4:REL"),
]


def run_tui(stdscr: Any, build_dir: Path, auto_watch: bool = False) -> None:
    curses.curs_set(0)
    stdscr.nodelay(True)
    stdscr.timeout(500)

    if curses.has_colors():
        curses.start_color()
        curses.use_default_colors()
        curses.init_pair(1, curses.COLOR_GREEN, -1)              # PASS
        curses.init_pair(2, curses.COLOR_RED, -1)                # FAIL
        curses.init_pair(3, curses.COLOR_CYAN, -1)               # CACHED / BORDER
        curses.init_pair(4, curses.COLOR_YELLOW, -1)             # HEADER
        curses.init_pair(5, curses.COLOR_BLACK, curses.COLOR_CYAN)  # SELECTED ROW

    c_pass = curses.color_pair(1) | curses.A_BOLD
    c_fail = curses.color_pair(2) | curses.A_BOLD
    c_cyan = curses.color_pair(3)
    c_warn = curses.color_pair(4) | curses.A_BOLD
    c_sel = curses.color_pair(5) | curses.A_BOLD

    selected_idx = -1
    show_details = True
    last_reload = 0.0
    manifest: dict[str, Any] | None = None
    records: list[dict[str, Any]] = []

    while True:
        now = time.monotonic()
        if manifest is None or (auto_watch and now - last_reload >= 2.0):
            manifest, records = load_cicd_data(build_dir)
            last_reload = now
            if records and (selected_idx < 0 or selected_idx >= len(records)):
                selected_idx = len(records) - 1

        stdscr.erase()
        max_y, max_x = stdscr.getmaxyx()
        proj_root = str(build_dir.parent.resolve())

        # Top Header (rows 0..2)
        _safe_addstr(stdscr, 0, 0, "=" * (max_x - 1), c_cyan)
        _safe_addstr(stdscr, 1, 1, f" RTLExpert CI/CD Dashboard | {proj_root} ", curses.A_BOLD)
        watch_badge = "[WATCH: ON]" if auto_watch else "[WATCH: OFF]"
        _safe_addstr(stdscr, 1, max(2, max_x - len(watch_badge) - 2), watch_badge, c_pass if auto_watch else c_cyan)

        if manifest:
            eda = manifest.get("toolchain", {}).get("primary_eda", {})
            fp = manifest.get("input_fingerprint_sha256", "")[:16]
            _safe_addstr(stdscr, 2, 1, f" Latest: {manifest.get('run_id')} | EDA: {eda.get('version', 'N/A')} | FP: {fp}...", c_cyan)
        else:
            _safe_addstr(stdscr, 2, 1, f" Waiting for {build_dir / 'cicd_manifest.json'} ...", c_warn)

        # Proportional Table Box filling terminal height
        detail_height = 7 if show_details else 0
        table_top = 3
        footer_y = max_y - 1
        bottom_box_y = max(table_top + 4, footer_y - detail_height - 1)
        visible_rows = max(1, bottom_box_y - (table_top + 3))

        _safe_addstr(stdscr, table_top, 0, "+" + "-" * (max_x - 3) + "+", c_cyan)
        hdr = (
            f"| {'#':<3} | {'RUN ID':<24} | {'STAT':<4} | {'TOTAL':<8} | "
            f"{'WNS':<7} | {'WHS':<7} | {'PWR':<6} | {'TEMP':<6} | "
            f"{'S1:LINT':<12} | {'S2:SYNTH':<12} | {'S3:PNR':<12} | {'S4:REL':<12}"
        )
        _safe_addstr(stdscr, table_top + 1, 0, hdr.ljust(max_x - 2) + "|", c_warn)
        _safe_addstr(stdscr, table_top + 2, 0, "+" + "-" * (max_x - 3) + "+", c_cyan)

        if not records:
            for r_off in range(visible_rows):
                y = table_top + 3 + r_off
                msg = "No CI/CD runs recorded yet in build/cicd_history.jsonl." if r_off == 0 else ""
                _safe_addstr(stdscr, y, 0, f"| {msg}".ljust(max_x - 2) + "|", c_warn if r_off == 0 else 0)
        else:
            start_row = max(0, min(selected_idx - visible_rows // 2, len(records) - visible_rows))
            for r_off in range(visible_rows):
                y = table_top + 3 + r_off
                idx = start_row + r_off
                if idx >= len(records):
                    _safe_addstr(stdscr, y, 0, "|".ljust(max_x - 2) + "|", c_cyan)
                    continue

                rec = records[idx]
                is_sel = idx == selected_idx
                passed = bool(rec.get("overall_pass"))

                wns = whs = pwr = temp = "-"
                total_dur = 0.0
                stage_map: dict[str, dict[str, Any]] = {}
                for st in rec.get("stages", []):
                    dur = float(st.get("duration_sec") or 0.0)
                    total_dur += dur
                    stage_map[st["stage"]] = st
                    mtx = st.get("metrics", {})
                    if mtx.get("wns_ns") is not None:
                        wns = f"{mtx['wns_ns']:+.2f}"
                    if mtx.get("whs_ns") is not None:
                        whs = f"{mtx['whs_ns']:+.3f}"
                    if mtx.get("total_power_w") is not None:
                        pwr = f"{mtx['total_power_w']:.2f}W"
                    if mtx.get("junction_temp_c") is not None:
                        temp = f"{mtx['junction_temp_c']:.1f}C"

                status_txt = "PASS" if passed else "FAIL"
                stage_cells: list[tuple[str, int]] = []
                for st_key, _ in STAGE_SLOTS:
                    st_obj = stage_map.get(st_key)
                    if not st_obj:
                        stage_cells.append((f"{'-':<12}", 0))
                    elif st_obj.get("cached"):
                        cell = f"CACH({fmt_duration(st_obj.get('duration_sec'))})"
                        stage_cells.append((f"{cell:<12}", c_cyan | curses.A_BOLD))
                    elif st_obj.get("passed"):
                        cell = f"PASS({fmt_duration(st_obj.get('duration_sec'))})"
                        stage_cells.append((f"{cell:<12}", c_pass))
                    else:
                        cell = f"FAIL({fmt_duration(st_obj.get('duration_sec'))})"
                        stage_cells.append((f"{cell:<12}", c_fail))

                prefix = (
                    f"| {idx:<3} | {rec.get('run_id', ''):<24} | {status_txt:<4} | {fmt_duration(total_dur):<8} | "
                    f"{wns:<7} | {whs:<7} | {pwr:<6} | {temp:<6} | "
                )
                full_line = prefix + " | ".join(c[0] for c in stage_cells)
                padded = full_line.ljust(max_x - 2) + "|"

                if is_sel:
                    _safe_addstr(stdscr, y, 0, padded, c_sel)
                else:
                    _safe_addstr(stdscr, y, 0, padded)
                    stat_x = prefix.find(status_txt)
                    if stat_x != -1:
                        _safe_addstr(stdscr, y, stat_x, status_txt, c_pass if passed else c_fail)
                    cur_x = len(prefix)
                    for cell_txt, cell_attr in stage_cells:
                        if cell_attr:
                            _safe_addstr(stdscr, y, cur_x, cell_txt, cell_attr)
                        cur_x += len(cell_txt) + 3

        _safe_addstr(stdscr, bottom_box_y, 0, "+" + "-" * (max_x - 3) + "+", c_cyan)

        # Compact Bottom Details Panel
        if show_details and records and 0 <= selected_idx < len(records):
            sel_rec = records[selected_idx]
            dy = bottom_box_y + 1
            _safe_addstr(stdscr, dy, 1, f"Run #{selected_idx}: {sel_rec.get('run_id')} | FP: {sel_rec.get('input_fingerprint_sha256', '')}", c_warn)
            for s_i, st in enumerate(sel_rec.get("stages", [])[:4]):
                st_attr = c_cyan if st.get("cached") else (c_pass if st.get("passed") else c_fail)
                st_tag = "CACHED" if st.get("cached") else ("PASS" if st.get("passed") else "FAIL")
                arts = ", ".join(f"{k}:{v[:8]}" for k, v in st.get("artifact_sha256", {}).items())
                art_suffix = f" | SHA256: [{arts}]" if arts else ""
                _safe_addstr(stdscr, dy + 1 + s_i, 3, f"[{st_tag:<6}] {st['stage']:<24} ({fmt_duration(st.get('duration_sec'))}){art_suffix}", st_attr)

        footer = " [Up/Down] Navigate | [PgUp/PgDn] Page | [Enter/d] Details | [w] Watch | [r] Refresh | [q] Quit "
        _safe_addstr(stdscr, footer_y, 0, footer.ljust(max_x - 1), c_sel)
        stdscr.refresh()

        ch = stdscr.getch()
        if ch in (ord("q"), ord("Q"), 27):
            break
        elif ch in (curses.KEY_UP, ord("k")) and records:
            selected_idx = max(0, selected_idx - 1)
        elif ch in (curses.KEY_DOWN, ord("j")) and records:
            selected_idx = min(len(records) - 1, selected_idx + 1)
        elif ch == curses.KEY_PPAGE and records:
            selected_idx = max(0, selected_idx - visible_rows)
        elif ch == curses.KEY_NPAGE and records:
            selected_idx = min(len(records) - 1, selected_idx + visible_rows)
        elif ch in (ord("d"), ord("m"), 10, 13):
            show_details = not show_details
        elif ch in (ord("w"), ord("W")):
            auto_watch = not auto_watch
        elif ch in (ord("r"), ord("R")):
            manifest, records = load_cicd_data(build_dir)
            last_reload = time.monotonic()


def main() -> None:
    parser = argparse.ArgumentParser(description="Interactive ncurses TUI dashboard for RTLExpert CI/CD.")
    parser.add_argument("work_dir", nargs="?", default=".", help="Project or build directory (default: '.')")
    parser.add_argument("-w", "--watch", action="store_true", help="Enable live auto-refresh every 2 seconds")
    args = parser.parse_args()

    build_dir = resolve_build_dir(Path(args.work_dir))
    curses.wrapper(run_tui, build_dir, args.watch)


if __name__ == "__main__":
    main()
