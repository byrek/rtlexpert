from pathlib import Path

from path_utils import rel_path, resolve_llm_path
from .adapters import get_toolchain_adapter
from .manifest import build_cicd_manifest, save_cicd_manifest
from .policy import CIGatePolicy


def cicd_run_pipeline(
    work_dir: str = ".",
    vendor: str = "xilinx",
    top_module: str = "",
    part: str = "",
    xdc_filename: str = "",
    max_stage: int = 3,
    run_sim: bool = False,
    export_xsa: bool = False,
    ip_repo_paths: str = "",
    stop_on_fail: bool = True,
) -> str:
    """
    (Layer-2 Vendor-Agnostic CI/CD Orchestrator): Executes staged FPGA/SoC CI/CD gates
    (Stage 1: Lint/IP/Sim -> Stage 2: Synth/DRC/CDC -> Stage 3: P&R/Timing/Power -> Stage 4: Release),
    records exact EDA tool versions, script hashes, and IP library revisions in `build/cicd_manifest.json`,
    and evaluates declarative pass/fail thresholds from `ci_policy.json` (or defaults).
    """
    if max_stage < 1 or max_stage > 4:
        return f"STATUS: ERROR - `max_stage` must be between 1 and 4, got {max_stage}."

    if max_stage >= 2 and (not top_module.strip() or not part.strip()):
        return "STATUS: ERROR - `top_module` and `part` are required when `max_stage >= 2`."

    project_dir = resolve_llm_path(work_dir)
    if not project_dir.is_dir():
        return f"STATUS: ERROR - Working directory does not exist: {work_dir}"

    policy = CIGatePolicy.from_file_or_defaults(project_dir)
    try:
        adapter = get_toolchain_adapter(vendor)
    except ValueError as e:
        return f"STATUS: ERROR - {e}"

    if hasattr(adapter, "policy"):
        adapter.policy = policy

    manifest = build_cicd_manifest(
        project_dir=project_dir,
        vendor=vendor,
        part=part.strip(),
        top_module=top_module.strip(),
        policy=policy,
        ip_repo_paths=ip_repo_paths,
    )

    stage_results = []
    overall_pass = True

    stage_plan = [
        (1, lambda: adapter.run_stage1_lint_sim(work_dir=work_dir, xdc_filename=xdc_filename, run_sim=run_sim)),
        (2, lambda: adapter.run_stage2_synth_structural(work_dir=work_dir, top_module=top_module.strip(), part=part.strip(), xdc_filename=xdc_filename)),
        (3, lambda: adapter.run_stage3_pnr_signoff(work_dir=work_dir, xdc_filename=xdc_filename)),
        (4, lambda: adapter.run_stage4_release_artifacts(work_dir=work_dir, top_module=top_module.strip(), export_xsa=export_xsa)),
    ]

    for stage_num, stage_fn in stage_plan:
        if stage_num > max_stage:
            break
        res = stage_fn()
        stage_results.append(res)
        manifest["stages"].append(
            {
                "stage": res.stage_name,
                "passed": res.passed,
                "duration_sec": res.duration_sec,
                "summary": res.summary,
                "metrics": res.metrics,
            }
        )
        if not res.passed:
            overall_pass = False
            if stop_on_fail:
                break

    manifest_path = save_cicd_manifest(project_dir, manifest)
    primary_eda = manifest["toolchain"]["primary_eda"]

    lines = [
        f"STATUS: {'PASS' if overall_pass else 'FAIL'} - CI/CD Pipeline ({vendor.upper()}, stages 1..{max_stage}) finished.",
        f"Run ID: {manifest['run_id']} | Manifest: {rel_path(manifest_path, project_dir)}",
        f"Toolchain: {primary_eda.get('version', 'UNKNOWN')} ({primary_eda.get('path', '')})",
        f"Scripts SHA-256: {manifest['toolchain']['mcp_pipeline_scripts_sha256'][:16]}...",
        "Stage Results:",
    ]
    for r in stage_results:
        badge = "PASS" if r.passed else "FAIL"
        lines.append(f"  - [{badge}] {r.stage_name} ({r.duration_sec}s): {r.summary}")

    return "\n".join(lines)
