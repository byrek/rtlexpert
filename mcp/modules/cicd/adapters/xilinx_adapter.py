from pathlib import Path
import re
import time

from xilinx import (
    xilinx_generate_bd_wrapper,
    xilinx_implement_design,
    xilinx_inspect_project,
    xilinx_report_drc,
    xilinx_report_ip_status,
    xilinx_report_methodology,
    xilinx_report_power,
    xilinx_report_timing_summary,
    xilinx_synth_design,
    xilinx_write_bitstream,
    xilinx_write_project_tcl,
    xilinx_xsim,
)
from ..policy import CIGatePolicy
from .base import EDAToolchainAdapter, GateStageResult


def _find_source_bds(project_dir: Path) -> list[Path]:
    return sorted(f for f in project_dir.rglob("*.bd") if "build" not in f.parts)


def _has_initialized_bd_project(project_dir: Path) -> bool:
    bd_proj = project_dir / "build" / "bd_proj"
    return bd_proj.is_dir() and any(bd_proj.glob("*.xpr"))


def _parse_float_strict(raw_val: str | None) -> float | None:
    if raw_val is None:
        return None
    cleaned = raw_val.strip()
    if not cleaned or cleaned.upper() in ("NA", "N/A", "INF", "-INF") or set(cleaned) == {"-"}:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def _parse_int_strict(match: re.Match[str] | None) -> int | None:
    if not match:
        return None
    try:
        return int(match.group(1).strip())
    except (IndexError, ValueError):
        return None


class XilinxToolchainAdapter(EDAToolchainAdapter):
    vendor_name = "xilinx"

    def __init__(self, policy: CIGatePolicy | None = None):
        self.policy = policy or CIGatePolicy()

    def run_stage1_lint_sim(self, work_dir: str, xdc_filename: str = "", run_sim: bool = True) -> GateStageResult:
        t0 = time.monotonic()
        outputs: list[str] = []
        metrics: dict[str, object] = {}
        project_dir = Path(work_dir)

        insp = xilinx_inspect_project(work_dir=work_dir)
        outputs.append(insp)
        if not insp.startswith("STATUS: PASS"):
            return GateStageResult("stage1_lint_sim", False, round(time.monotonic() - t0, 2), f"CI/CD Stage 1 FAIL: Project inspection failed ({insp.splitlines()[0]})", metrics, outputs)

        source_bds = _find_source_bds(project_dir)
        has_bd_proj = _has_initialized_bd_project(project_dir)
        if source_bds and not has_bd_proj:
            bd_names = ", ".join(b.name for b in source_bds)
            return GateStageResult("stage1_lint_sim", False, round(time.monotonic() - t0, 2), f"CI/CD Stage 1 FAIL: Source Block Design(s) [{bd_names}] found without initialized 'build/bd_proj/*.xpr'.", metrics, outputs)

        if has_bd_proj:
            ip_rep = xilinx_report_ip_status(work_dir=work_dir)
            outputs.append(ip_rep)
            if not ip_rep.startswith("STATUS: PASS"):
                return GateStageResult("stage1_lint_sim", False, round(time.monotonic() - t0, 2), f"CI/CD Stage 1 FAIL: IP status inspection failed ({ip_rep.splitlines()[0]})", metrics, outputs)
            locked_count = ip_rep.count("STATUS=LOCKED") + ip_rep.count("STATUS=UPGRADE_AVAILABLE")
            metrics["locked_or_outdated_ips"] = locked_count
            if self.policy.fail_on_locked_ip and locked_count > 0:
                return GateStageResult("stage1_lint_sim", False, round(time.monotonic() - t0, 2), f"CI/CD Stage 1 FAIL: {locked_count} locked/out-of-date IP core(s) detected; run `xilinx_upgrade_ip` first.", metrics, outputs)

        if run_sim:
            sim_out = xilinx_xsim(work_dir=work_dir)
            outputs.append(sim_out)
            if "STATUS: FAIL" in sim_out or "STATUS: ERROR" in sim_out:
                return GateStageResult("stage1_lint_sim", False, round(time.monotonic() - t0, 2), f"CI/CD Stage 1 FAIL: RTL simulation failed ({sim_out.splitlines()[0]})", metrics, outputs)

        return GateStageResult("stage1_lint_sim", True, round(time.monotonic() - t0, 2), "Lint, IP status, and simulation passed", metrics, outputs)

    def run_stage2_synth_structural(
        self, work_dir: str, top_module: str, part: str, xdc_filename: str = ""
    ) -> GateStageResult:
        t0 = time.monotonic()
        outputs: list[str] = []
        metrics: dict[str, object] = {}
        project_dir = Path(work_dir)

        source_bds = _find_source_bds(project_dir)
        has_bd_proj = _has_initialized_bd_project(project_dir)
        if source_bds and not has_bd_proj:
            return GateStageResult("stage2_synth_structural", False, round(time.monotonic() - t0, 2), "CI/CD Stage 2 FAIL: Source `.bd` exists without `build/bd_proj/*.xpr`.", metrics, outputs)

        if has_bd_proj:
            wrap_out = xilinx_generate_bd_wrapper(work_dir=work_dir)
            outputs.append(wrap_out)
            if not wrap_out.startswith("STATUS: PASS"):
                return GateStageResult("stage2_synth_structural", False, round(time.monotonic() - t0, 2), f"CI/CD Stage 2 FAIL: BD wrapper validation failed ({wrap_out.splitlines()[0]})", metrics, outputs)

        synth_out = xilinx_synth_design(work_dir=work_dir, top_module=top_module, part=part, xdc_filename=xdc_filename)
        outputs.append(synth_out)
        if not synth_out.startswith("STATUS: PASS"):
            return GateStageResult("stage2_synth_structural", False, round(time.monotonic() - t0, 2), f"CI/CD Stage 2 FAIL: Synthesis failed ({synth_out.splitlines()[0]})", metrics, outputs)

        drc_out = xilinx_report_drc(work_dir=work_dir, dcp_filename="build/post_synth.dcp", check_io=True)
        outputs.append(drc_out)
        if not drc_out.startswith("STATUS: PASS"):
            return GateStageResult("stage2_synth_structural", False, round(time.monotonic() - t0, 2), f"CI/CD Stage 2 FAIL: Post-synth DRC check failed ({drc_out.splitlines()[0]})", metrics, outputs)
        unconstrained = _parse_int_strict(re.search(r"UNCONSTRAINED_PORTS_COUNT:\s*(\d+)", drc_out))
        if unconstrained is None:
            return GateStageResult("stage2_synth_structural", False, round(time.monotonic() - t0, 2), "CI/CD Stage 2 FAIL: Could not parse `UNCONSTRAINED_PORTS_COUNT` from `xilinx_report_drc`.", metrics, outputs)
        metrics["post_synth_unconstrained_ios"] = unconstrained

        meth_out = xilinx_report_methodology(work_dir=work_dir, dcp_filename="build/post_synth.dcp", check_cdc=True)
        outputs.append(meth_out)
        if not meth_out.startswith("STATUS: PASS"):
            return GateStageResult("stage2_synth_structural", False, round(time.monotonic() - t0, 2), f"CI/CD Stage 2 FAIL: Post-synth Methodology/CDC check failed ({meth_out.splitlines()[0]})", metrics, outputs)
        cdc_groups = _parse_int_strict(re.search(r"CDC_VIOLATION_GROUPS:\s*(\d+)", meth_out))
        if cdc_groups is None:
            return GateStageResult("stage2_synth_structural", False, round(time.monotonic() - t0, 2), "CI/CD Stage 2 FAIL: Could not parse `CDC_VIOLATION_GROUPS` from `xilinx_report_methodology`.", metrics, outputs)
        metrics["post_synth_cdc_groups"] = cdc_groups

        if unconstrained > self.policy.max_unconstrained_ios:
            return GateStageResult("stage2_synth_structural", False, round(time.monotonic() - t0, 2), f"CI/CD Stage 2 FAIL: {unconstrained} unconstrained I/O port(s) detected (max: {self.policy.max_unconstrained_ios})", metrics, outputs)

        if cdc_groups > self.policy.max_cdc_violation_groups:
            return GateStageResult("stage2_synth_structural", False, round(time.monotonic() - t0, 2), f"CI/CD Stage 2 FAIL: {cdc_groups} structural CDC violation group(s) detected (max: {self.policy.max_cdc_violation_groups})", metrics, outputs)

        return GateStageResult("stage2_synth_structural", True, round(time.monotonic() - t0, 2), "Synthesis, I/O pinout, and structural CDC checks passed", metrics, outputs)
    def run_stage3_pnr_signoff(self, work_dir: str, xdc_filename: str = "") -> GateStageResult:
        t0 = time.monotonic()
        outputs: list[str] = []
        metrics: dict[str, object] = {}

        impl_out = xilinx_implement_design(work_dir=work_dir, xdc_filename=xdc_filename, allow_unconstrained_pins=False)
        outputs.append(impl_out)
        if not impl_out.startswith("STATUS: PASS"):
            return GateStageResult("stage3_pnr_signoff", False, round(time.monotonic() - t0, 2), f"CI/CD Stage 3 FAIL: Place & Route failed ({impl_out.splitlines()[0]})", metrics, outputs)

        tim_out = xilinx_report_timing_summary(work_dir=work_dir, dcp_filename="build/post_route.dcp", max_paths=5, check_cdc=True)
        outputs.append(tim_out)
        if not tim_out.startswith("STATUS: PASS"):
            return GateStageResult("stage3_pnr_signoff", False, round(time.monotonic() - t0, 2), f"CI/CD Stage 3 FAIL: Timing summary failed ({tim_out.splitlines()[0]})", metrics, outputs)

        m_tim = re.search(r"WNS\(ns\)\s+TNS\(ns\)[^\n]*\n(?:\s*-+\s+-+[^\n]*\n)?\s*([^\n]+)", tim_out)
        cols = m_tim.group(1).split() if m_tim else []
        wns = _parse_float_strict(cols[0]) if len(cols) > 0 else None
        whs = _parse_float_strict(cols[4]) if len(cols) > 4 else None
        metrics["wns_ns"] = wns
        metrics["whs_ns"] = whs

        drc_out = xilinx_report_drc(work_dir=work_dir, dcp_filename="build/post_route.dcp", check_io=True)
        outputs.append(drc_out)
        if not drc_out.startswith("STATUS: PASS"):
            return GateStageResult("stage3_pnr_signoff", False, round(time.monotonic() - t0, 2), f"CI/CD Stage 3 FAIL: Post-route DRC failed ({drc_out.splitlines()[0]})", metrics, outputs)
        drc_groups = _parse_int_strict(re.search(r"DRC_VIOLATION_GROUPS:\s*(\d+)", drc_out))
        metrics["drc_violation_groups"] = drc_groups

        pwr_out = xilinx_report_power(work_dir=work_dir, dcp_filename="build/post_route.dcp")
        outputs.append(pwr_out)
        if not pwr_out.startswith("STATUS: PASS"):
            return GateStageResult("stage3_pnr_signoff", False, round(time.monotonic() - t0, 2), f"CI/CD Stage 3 FAIL: Power report failed ({pwr_out.splitlines()[0]})", metrics, outputs)
        m_pwr = re.search(r"Total On-Chip Power \(W\):\s*([^\n]+)", pwr_out)
        m_tmp = re.search(r"Junction Temperature \(C\):\s*([^\n]+)", pwr_out)
        total_w = _parse_float_strict(m_pwr.group(1)) if m_pwr else None
        j_temp = _parse_float_strict(m_tmp.group(1)) if m_tmp else None
        metrics["total_power_w"] = total_w
        metrics["junction_temp_c"] = j_temp

        failures: list[str] = []
        if wns is None:
            failures.append("WNS unparsed/unconstrained (no active clock)")
        elif wns < self.policy.min_wns_ns:
            failures.append(f"WNS={wns}ns < {self.policy.min_wns_ns}ns")

        if whs is None:
            failures.append("WHS unparsed/unconstrained")
        elif whs < self.policy.min_whs_ns:
            failures.append(f"WHS={whs}ns < {self.policy.min_whs_ns}ns")

        if drc_groups is None:
            failures.append("DRC_VIOLATION_GROUPS unparsed")
        elif drc_groups > self.policy.max_drc_violation_groups:
            failures.append(f"DRC groups={drc_groups} > {self.policy.max_drc_violation_groups}")

        if total_w is None:
            failures.append("Total On-Chip Power unparsed")
        elif total_w > self.policy.max_total_power_w:
            failures.append(f"Power={total_w}W > {self.policy.max_total_power_w}W")

        if j_temp is None:
            failures.append("Junction Temperature unparsed")
        elif j_temp > self.policy.max_junction_temp_c:
            failures.append(f"JunctionTemp={j_temp}C > {self.policy.max_junction_temp_c}C")

        if failures:
            return GateStageResult("stage3_pnr_signoff", False, round(time.monotonic() - t0, 2), "CI/CD Sign-Off FAIL: " + "; ".join(failures), metrics, outputs)

        return GateStageResult("stage3_pnr_signoff", True, round(time.monotonic() - t0, 2), f"Sign-Off PASS (WNS={wns}ns, WHS={whs}ns, Power={total_w}W, Temp={j_temp}C)", metrics, outputs)

    def run_stage4_release_artifacts(
        self, work_dir: str, top_module: str, export_xsa: bool = False
    ) -> GateStageResult:
        t0 = time.monotonic()
        outputs: list[str] = []
        project_dir = Path(work_dir)

        bit_out = xilinx_write_bitstream(work_dir=work_dir, bit_name=top_module, generate_bit=True, generate_bin=True, generate_ltx=True, export_xsa=export_xsa)
        outputs.append(bit_out)
        if not bit_out.startswith("STATUS: PASS"):
            return GateStageResult("stage4_release_artifacts", False, round(time.monotonic() - t0, 2), f"CI/CD Stage 4 FAIL: Bitstream/XSA failed ({bit_out.splitlines()[0]})", {}, outputs)

        if export_xsa and "PetaLinux/Vitis Export (.xsa):" not in bit_out:
            return GateStageResult("stage4_release_artifacts", False, round(time.monotonic() - t0, 2), "CI/CD Stage 4 FAIL: `export_xsa=True` requested, but `.xsa` file was not generated.", {}, outputs)

        if _has_initialized_bd_project(project_dir):
            tcl_out = xilinx_write_project_tcl(work_dir=work_dir, output_tcl="build/recreate_project.tcl")
            outputs.append(tcl_out)
            if not tcl_out.startswith("STATUS: PASS"):
                return GateStageResult("stage4_release_artifacts", False, round(time.monotonic() - t0, 2), f"CI/CD Stage 4 FAIL: Project TCL export failed ({tcl_out.splitlines()[0]})", {}, outputs)

        return GateStageResult("stage4_release_artifacts", True, round(time.monotonic() - t0, 2), "Release binaries and portable TCL script exported", {}, outputs)
