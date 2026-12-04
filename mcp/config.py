# config.py - CHUNK 1
import os
from pathlib import Path

# ========================================================================
# ⚙️ HARDWARE TOOLCHAIN CONFIGURATION CONSTANTS
# ========================================================================
DEFAULT_LIB_PATH = "/usr/lib/x86_64-linux-gnu"
DEFAULT_INC_PATH = "/usr/include/x86_64-linux-gnu"
DEFAULT_SIM_TIMEOUT = 60
MCP_SIM_TIMEOUT = 120
DEFAULT_TIMESCALE = "1ns/1ps"
UNISIMS_LIB = "unisims_ver"
IGNORED_TB_ARTIFACT = "tb_generated.v"
PASS_MARKER = "TESTBENCH_STATUS: PASS"
MAX_DELTA_CYCLES = "10000"
MAX_SIM_RUN_TIME = "5ms"

# =====================================================================
# 1. PATH RESOLUTION LAYER (ROBUST & RELATIVE FROM PROJECT ROOT)
# =====================================================================
PROJECT_ROOT = Path(__file__).resolve().parent