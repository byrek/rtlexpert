import shutil

from .common import rel_path, resolve_llm_path


def xilinx_reset_run(work_dir: str = ".", include_bd: bool = False) -> str:
    """
    (Vivado `reset_run` equivalent): Safely removes generated build checkpoints, reports,
    logs, and bitstream/XSA artifacts inside `<work_dir>/build/` while preserving all RTL (.v/.sv),
    constraint (.xdc), and (by default) Block Design project files (`build/bd_proj/`).
    """
    project_dir = resolve_llm_path(work_dir)
    if not project_dir.is_dir():
        return f"STATUS: ERROR - Directory does not exist: {work_dir}"

    build_dir = project_dir / "build"
    if not build_dir.exists():
        return f"STATUS: PASS - Build directory '{rel_path(build_dir, project_dir)}' does not exist; project is already clean."

    removed_count = 0
    preserved_bd = False
    for item in build_dir.iterdir():
        if item.name == "bd_proj" and not include_bd:
            preserved_bd = True
            continue
        if item.is_dir():
            shutil.rmtree(item, ignore_errors=True)
            removed_count += 1
        else:
            item.unlink(missing_ok=True)
            removed_count += 1

    bd_note = " (`build/bd_proj/` preserved; pass `include_bd=True` to wipe BD)" if preserved_bd else ""
    return (
        f"STATUS: PASS - Reset build run complete. Removed {removed_count} generated item(s) from '{rel_path(build_dir, project_dir)}'{bd_note}.\n"
        "All RTL (.v/.sv) and XDC source files were preserved. Ready for Step 1 (`xilinx_synth_design`)."
    )
