import os


def yield_cpu() -> None:
    """Run below the apps in use, so a parse does not make typing lag: niceness VRP_NICE (default 10, 0 keeps the
    normal priority). OCR workers, speech and the agents started from here inherit it."""
    n = int(os.environ.get("VRP_NICE", "10"))
    if n <= 0:
        return
    if hasattr(os, "setpriority"):
        os.setpriority(os.PRIO_PROCESS, 0, max(n, os.getpriority(os.PRIO_PROCESS, 0)))
    elif os.name == "nt":
        import ctypes

        k = ctypes.windll.kernel32
        k.SetPriorityClass(k.GetCurrentProcess(), 0x4000)  # BELOW_NORMAL_PRIORITY_CLASS, inherited by child processes
