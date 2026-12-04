import logging
import sys
from pathlib import Path

from mcp.server.mcpserver import MCPServer

# =====================================================================
# SYSTEMATIZATION & ROBUST PATH DISCOVERY (SINGLE SOURCE OF TRUTH)
# =====================================================================
CURRENT_DIR = Path(__file__).resolve().parent
if "config" in sys.modules:
    del sys.modules["config"]

sys.path.insert(0, str(CURRENT_DIR))
import config

sys.path.insert(0, str(CURRENT_DIR / "modules"))
from rtl_tools import run_vivado_simulation

mcp_app = MCPServer(
    "rtl-expert-verification-server",
    title="RTL Expert Verification Server",
    description="Hardware verification engine running static RTL synthesis lint and HDL/Cocotb simulations.",
)




# =====================================================================
# VIVADO & VERILATOR VERIFICATION ENGINE LAYER
# =====================================================================
@mcp_app.tool(name="run_vivado_simulation")
def run_vivado_simulation_tool(
    rtl_filename: str,
    tb_filename: str = "",
    module_mask: str = "",
    toolkit: str = "both",
) -> str:
    """
    Verifies SystemVerilog/Verilog RTL code using Verilator static synthesis lint and AMD Xilinx Vivado.
    - When `tb_filename` is provided: runs Verilator lint + full Vivado XSIM (or Cocotb) testbench simulation (`TESTBENCH_STATUS`).
    - When `tb_filename` is omitted/empty: runs Verilator lint + Vivado `xvlog` compilation & `xelab` elaboration check on the RTL module alone (`STATUS`).

    Args:
        rtl_filename: Name/path of the implemented RTL module file (.v or .sv) to verify.
        tb_filename: Optional testbench file (.v, .sv, or .py) in the working directory. Leave empty to run RTL compilation & lint only.
        module_mask: Optional top module identifier (defaults to RTL filename stem).
        toolkit: Verification backend selector:
                 - "both": PREFERRED for final verification (runs Verilator lint first, then Vivado compilation/XSIM simulation).
                 - "verilator": Fast (~50ms) static syntax & synthesis lint check only.
                 - "vivado": Vivado compilation/simulation only (use if RTL instantiates Xilinx primitives like BUFG/MMCME2).
    """
    try:
        return run_vivado_simulation(
            tb_filename=tb_filename,
            rtl_filename=rtl_filename,
            module_mask=module_mask,
            toolkit=toolkit,
        )
    except TypeError:
        return run_vivado_simulation(
            tb_filename=tb_filename,
            rtl_filename=rtl_filename,
            module_mask=module_mask,
        )
    except Exception as e:
        return f"STATUS: ERROR - Unexpected wrapper failure in verification tool: {str(e)}"


# =====================================================================
# SERVER RUNTIME APPLICATION LAUNCH CONTEXT
# =====================================================================
if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    print("\n[SERVER RUN] RTL Expert MCPServer v2 engine initializing...", file=sys.stderr)
    print(
        f"[SERVER RUN] Master configuration file locked onto: {config.PROJECT_ROOT / 'config.py'}\n",
        file=sys.stderr,
        flush=True,
    )

    mcp_app.run()
