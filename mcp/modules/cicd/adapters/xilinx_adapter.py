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
    xilinx_xsim
)
from ..policy import CIGatePolicy
from .base import EDAToolchainAdapter, GateStageResult


class XilinxToolchainAdapter(EDAToolchainAdapter):
    vendor_name = "xilinx"

    def __init__(self, policy: CIGatePolicy | None = None):
        self.policy = policy or CIGatePolicy()

    def run_stage1_lint_sim(self, work_dir: str, xdc_filename: str = "", run_sim: bool = True) -> GateStageResult:
        t0 = time.monotonic()
        outputs: list[str] = []
        metrics: dict[str, object] = {}

        insp = xilinx_inspect_project(work_dir=work_dir)
        outputs.append(insp)
        if not insp.startswith("STATUS: PASS"):
            return GateStageResult("stage1_lint_sim", False, round(time.monotonic() - t0, 2), "Project inspection failed", metrics, outputs)

        # Check IP status if a Block Design project exists
        if (Path(work_dir) / "build" / "bd_proj").is_dir():
            ip_rep = xilinx_report_ip_status(work_dir=work_dir)
            outputs.append(ip_rep)
            locked_count = ip_rep.count("STATUS=LOCKED") + ip_rep.count("STATUS=UPGRADE_AVAILABLE")
            metrics["locked_or_outdated_ips"] = locked_count
            if self.policy.fail_on_locked_ip and locked_count > 0:
                return GateStageResult(
                    "stage1_lint_sim",
                    False,
                    round(time.monotonic() - t0, 2),
                    f"CI/CD Gate FAIL: {locked_count} locked/out-of-date IP core(s) detected",
                    metrics,
                    outputs,
                )

        if run_sim:
            sim_out = xilinx_xsim(work_dir=work_dir)
            outputs.append(sim_out)
            if "STATUS: FAIL" in sim_out or "STATUS: ERROR" in sim_out:
                return GateStageResult(
                    "stage1_lint_sim",
                    False,
                    round(time.monotonic() - t0, 2),
                    "RTL simulation failed",
                    metrics,
                    outputs,
                )

        return GateStageResult(
            "stage1_lint_sim",
            True,
            round(time.monotonic() - t0, 2),
            "Lint, IP status, and simulation passed",
            metrics,
            outputs,
        )

    def run_stage2_synth_structural(
        self, work_dir: str, top_module: str, part: str, xdc_filename: str = ""
    ) -> GateStageResult:
        t0 = time.monotonic()
        outputs: list[str] = []
        metrics: dict[str, object] = {}

        if (Path(work_dir) / "build" / "bd_proj").is_dir():
            wrap_out = xilinx_generate_bd_wrapper(work_dir=work_dir)
            outputs.append(wrap_out)
            if not wrap_out.startswith("STATUS: PASS"):
                return GateStageResult("stage2_synth_structural", False, round(time.monotonic() - t0, 2), "BD wrapper validation failed", metrics, outputs)

        synth_out = xilinx_synth_design(work_dir=work_dir, top_module=top_module, part=part, xdc_filename=xdc_filename)
        outputs.append(synth_out)
        if not synth_out.startswith("STATUS: PASS"):
            return GateStageResult("stage2_synth_structural", False, round(time.monotonic() - t0, 2), "Synthesis failed", metrics, outputs)

        drc_out = xilinx_report_drc(work_dir=work_dir, dcp_filename="build/post_synth.dcp", check_io=True)
        outputs.append(drc_out)
        m_io = re.search(r"UNCONSTRAINED_PORTS_COUNT:\s*(\d+)", drc_out)
        unconstrained = int(m_io.group(1)) if m_io else 0
        metrics["post_synth_unconstrained_ios"] = unconstrained

        meth_out = xilinx_report_methodology(work_dir=work_dir, dcp_filename="build/post_synth.dcp", check_cdc=True)
        outputs.append(meth_out)
        m_cdc = re.search(r"CDC_VIOLATION_GROUPS:\s*(\d+)", meth_out)
        cdc_groups = int(m_cdc.group(1)) if m_cdc else 0
        metrics["post_synth_cdc_groups"] = cdc_groups

        if unconstrained > self.policy.max_unconstrained_ios:
            return GateStageResult(
                "stage2_synth_structural",
                False,
                round(time.monotonic() - t0, 2),
                f"CI/CD Gate FAIL: {unconstrained} unconstrained I/O port(s) (max allowed: {self.policy.max_unconstrained_ios})",
                metrics,
                outputs,
            )

        if cdc_groups > self.policy.max_cdc_violation_groups:
            return GateStageResult(
                "stage2_synth_structural",
                False,
                round(time.monotonic() - t0, 2),
                f"CI/CD Gate FAIL: {cdc_groups} structural CDC violation group(s)",
                metrics,
                outputs,
            )

        return GateStageResult(
            "stage2_synth_structural",
            True,
            round(time.monotonic() - t0, 2),
            "Synthesis, I/O pinout, and structural CDC checks passed",
            metrics,
            outputs,
        )

    def run_stage3_pnr_signoff(self, work_dir: str, xdc_filename: str = "") -> GateStageResult:
        t0 = time.monotonic()
        outputs: list[str] = []
        metrics: dict[str, object] = {}

        impl_out = xilinx_implement_design(work_dir=work_dir, xdc_filename=xdc_filename, allow_unconstrained_pins=False)
        outputs.append(impl_out)
        if not impl_out.startswith("STATUS: PASS"):
            return GateStageResult("stage3_pnr_signoff", False, round(time.monotonic() - t0, 2), "Place & Route failed", metrics, outputs)

        tim_out = xilinx_report_timing_summary(work_dir=work_dir, dcp_filename="build/post_route.dcp", max_paths=5, check_cdc=True)
        outputs.append(tim_out)
        m_tim = re.search(
            r"WNS\(ns\)\s+TNS\(ns\)[^\n]*\n(?:\s*-+\s+-+[^\n]*\n)?\s*([-\d.]+|inf)\s+([-\d.]+|inf)[^\n]*?\s+([-\d.]+|inf)\s+([-\d.]+|inf)",
            tim_out,
        )
        wns = float(m_tim.group(1)) if (m_tim and m_tim.group(1) != "inf") else 0.0
        whs = float(m_tim.group(3)) if (m_tim and m_tim.group(3) != "inf") else 0.0
        metrics["wns_ns"] = wns
        metrics["whs_ns"] = whs

        drc_out = xilinx_report_drc(work_dir=work_dir, dcp_filename="build/post_route.dcp", check_io=True)
        outputs.append(drc_out)
        m_drc = re.search(r"DRC_VIOLATION_GROUPS:\s*(\d+)", drc_out)
        drc_groups = int(m_drc.group(1)) if m_drc else 0
        metrics["drc_violation_groups"] = drc_groups

        pwr_out = xilinx_report_power(work_dir=work_dir, dcp_filename="build/post_route.dcp")
        outputs.append(pwr_out)
        m_pwr = re.search(r"Total On-Chip Power \(W\):\s*([\d.]+)", pwr_out)
        m_tmp = re.search(r"Junction Temp \(C\):\s*([\d.]+)", pwr_out)
        total_w = float(m_pwr.group(1)) if m_pwr else 0.0
        j_temp = float(m_tmp.group(1)) if m_tmp else 0.0
        metrics["total_power_w"] = total_w
        metrics["junction_temp_c"] = j_temp

        failures: list[str] = []
        if wns < self.policy.min_wns_ns:
            failures.append(f"WNS={wns}ns < {self.policy.min_wns_ns}ns")
        if whs < self.policy.min_whs_ns:
            failures.append(f"WHS={whs}ns < {self.policy.min_whs_ns}ns")
        if drc_groups > self.policy.max_drc_violation_groups:
            failures.append(f"DRC groups={drc_groups} > {self.policy.max_drc_violation_groups}")
        if total_w > self.policy.max_total_power_w:
            failures.append(f"Power={total_w}W > {self.policy.max_total_power_w}W")
        if j_temp > self.policy.max_junction_temp_c:
            failures.append(f"JunctionTemp={j_temp}C > {self.policy.max_junction_temp_c}C")

        if failures:
            return GateStageResult(
                "stage3_pnr_signoff",
                False,
                round(time.monotonic() - t0, 2),
                "CI/CD Sign-Off FAIL: " + "; ".join(failures),
                metrics,
                outputs,
            )

        return GateStageResult(
            "stage3_pnr_signoff",
            True,
            round(time.monotonic() - t0, 2),
            f"Sign-Off PASS (WNS={wns}ns, WHS={whs}ns, Power={total_w}W)",
            metrics,
            outputs,
        )

    def run_stage4_release_artifacts(
        self, work_dir: str, top_module: str, export_xsa: bool = False
    ) -> GateStageResult:
        t0 = time.monotonic()
        outputs: list[str] = []
        bit_out = xilinx_write_bitstream(
            work_dir=work_dir,
            bit_name=top_module,
            generate_bit=True,
            generate_bin=True,
            generate_ltx=True,
            export_xsa=export_xsa,
        )
        outputs.append(bit_out)
        if not bit_out.startswith("STATUS: PASS"):
            return GateStageResult("stage4_release_artifacts", False, round(time.monotonic() - t0, 2), "Bitstream generation failed", {}, outputs)

        if (Path(work_dir) / "build" / "bd_proj").is_dir():
            tcl_out = xilinx_write_project_tcl(work_dir=work_dir, output_tcl="build/recreate_project.tcl")
            outputs.append(tcl_out)
            if not tcl_out.startswith("STATUS: PASS"):
                return GateStageResult("stage4_release_artifacts", False, round(time.monotonic() - t0, 2), "Project TCL export failed", {}, outputs)

        return GateStageResult(
            "stage4_release_artifacts",
            True,
            round(time.monotonic() - t0, 2),
            "Release binaries and portable TCL script exported",
            {},
            outputs,
        )
