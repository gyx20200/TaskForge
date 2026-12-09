"""SIGKILL-equivalent process termination, used by the crash-recovery demo.

We deliberately do NOT use ``sys.exit`` / ``os._exit``:

* ``sys.exit`` raises SystemExit -> ``finally`` blocks, atexit hooks and
  context managers all still run. Any flush or "graceful shutdown" hides
  exactly the bug class we want to test.
* ``os._exit`` skips Python-level cleanup but still lets the OS flush
  userspace buffers.

``TerminateProcess(GetCurrentProcess())`` is the Windows analogue of SIGKILL:
the kernel tears the process down, no handler runs, no ``finally`` executes,
no buffer is flushed. The SQLite FD closes because the process dies, which is
precisely the crash we want the ledger to survive.
"""

from __future__ import annotations

import os
import signal
import sys
from typing import NoReturn

SIGKILL_EXIT_CODE = 137  # 128 + 9, the conventional shell representation


def hard_kill(exit_code: int = SIGKILL_EXIT_CODE) -> NoReturn:
    print(f"[crash] hard-killing self (exit={exit_code}) — simulating SIGKILL", flush=True)
    if sys.platform == "win32":  # pragma: no cover - platform specific
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        kernel32.TerminateProcess(kernel32.GetCurrentProcess(), exit_code)
        os._exit(exit_code)  # unreachable in practice; keep the type checker happy
    os.kill(os.getpid(), signal.SIGKILL)
    os._exit(exit_code)
