"""
================================================================================
MODULE: modules/process_utils.py
DESC:   Process lifecycle and tree-termination for `xilinx_tools.py`.
================================================================================
"""
import asyncio
import os
import signal
import subprocess


def kill_pid_tree(pid: int | None, pattern_hint: str = "") -> None:
    """Force-kills an entire POSIX process group (PGID) and any orphaned matching child processes."""
    if pid is not None:
        try:
            pgid = os.getpgid(pid)
            os.killpg(pgid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except Exception:
            try:
                os.kill(pid, signal.SIGKILL)
            except Exception:
                pass

    if pattern_hint:
        try:
            subprocess.run(["pkill", "-9", "-f", pattern_hint], stderr=subprocess.DEVNULL)
        except Exception:
            pass


def kill_async_process(process: asyncio.subprocess.Process, pattern_hint: str = "") -> None:
    """Terminates an asyncio subprocess group safely."""
    if process.returncode is None:
        kill_pid_tree(process.pid, pattern_hint=pattern_hint)


def kill_all_hung_simulators() -> None:
    """Sweeps any orphaned Xilinx XSIM/XELAB/XVLOG/Verilator processes left from aborted runs."""
    for proc_name in ("xsimk", "xsim", "xelab", "xvlog"):
        try:
            subprocess.run(["killall", "-9", proc_name], stderr=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        except Exception:
            pass
def kill_hung_hw_daemons(kill_hw_server: bool = False) -> None:
    """
    Sweeps orphaned Xilinx `cs_server` and `xsdb` background daemons that hold
    stale JTAG/ILA debug core locks between batch Vivado runs.
    By default preserves `hw_server` unless `kill_hw_server=True`.
    """
    daemons = ["cs_server", "xsdb"]
    if kill_hw_server:
        daemons.append("hw_server")

    for proc_name in daemons:
        try:
            subprocess.run(["killall", "-9", proc_name], stderr=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        except Exception:
            pass
