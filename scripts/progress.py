"""Preparation feedback belongs on stderr, including in machine-output mode."""
from contextlib import contextmanager
import sys
import time


@contextmanager
def stage(label):
    print(f"pennix: {label}…", file=sys.stderr, flush=True)
    started = time.monotonic()
    try:
        yield
    except BaseException:
        print(f"pennix: {label} 未完成（{time.monotonic() - started:.3f}s）",
              file=sys.stderr, flush=True)
        raise
    else:
        print(f"pennix: {label} 完成（{time.monotonic() - started:.3f}s）",
              file=sys.stderr, flush=True)
