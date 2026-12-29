"""Isolated analysis of one DOCX snapshot: child process with wall-clock timeout and (POSIX) memory cap.

Config (finite positive numbers only; NaN/inf refused; empty/unset -> PROVISIONAL default, 0/negative/garbage -> refused):
  KD_ANALYZE_TIMEOUT     seconds per document analysis   (provisional default 300)
  KD_ANALYZE_MAX_MEMORY  bytes of address space per child (provisional default 2 GiB, POSIX RLIMIT_AS only;
                         on Windows the cap cannot be enforced and is reported as None)
  KD_DOWNLOAD_TIMEOUT    seconds per slot download transaction (metadata + fetch + metadata), hard wall-clock:
                         the worker process is killed at the deadline (provisional default 600)
Defaults are conservative staging values, to be confirmed by the owner from the real 64-DOCX timings.
"""
import json
import math
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULTS = {'analyze_timeout': 300.0, 'analyze_memory': 2 * 1024 ** 3, 'download_timeout': 600.0}
ENV = {'analyze_timeout': 'KD_ANALYZE_TIMEOUT', 'analyze_memory': 'KD_ANALYZE_MAX_MEMORY', 'download_timeout': 'KD_DOWNLOAD_TIMEOUT'}
WORKER = ("import sys, json; sys.path.insert(0, sys.argv[1]); import kd; "
          "data = sys.stdin.buffer.read(); sys.stdout.write(json.dumps(kd.analyze(data), ensure_ascii=False))")


class RunnerError(RuntimeError):
    pass


def resource_limits(env=None):
    env = os.environ if env is None else env
    out = {}
    for key, var in ENV.items():
        raw = (env.get(var) or '').strip()
        if not raw:
            out[key] = DEFAULTS[key]; continue
        try:
            val = float(raw) if 'timeout' in key else int(raw)
        except ValueError:
            raise RunnerError(f'{var}={raw!r}: phải là số dương') from None
        if not (math.isfinite(val) and val > 0):
            raise RunnerError(f'{var}={raw!r}: phải là số hữu hạn > 0 (từ chối NaN/inf/0/âm)')
        out[key] = val
    return out


def _limit_memory(nbytes):
    def apply():
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (nbytes, nbytes))
    return apply


def analyze_isolated(data, timeout=None, memory='default', _cmd=None):
    """Analyse snapshot bytes in a fresh interpreter (-I). Any timeout/crash/memory error fails closed."""
    lim = resource_limits()
    timeout = lim['analyze_timeout'] if timeout is None else timeout
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not (math.isfinite(timeout) and timeout > 0):
        raise RunnerError(f'timeout phân tích {timeout!r}: phải là số hữu hạn > 0')
    memory = lim['analyze_memory'] if memory == 'default' else memory
    cmd = _cmd or [sys.executable, '-I', '-c', WORKER, HERE]
    pre = _limit_memory(memory) if (memory and os.name == 'posix') else None
    try:
        p = subprocess.run(cmd, input=bytes(data), capture_output=True, timeout=timeout, preexec_fn=pre)
    except subprocess.TimeoutExpired:
        raise RunnerError(f'phân tích quá thời gian (timeout {timeout}s)') from None
    if p.returncode != 0:
        tail = p.stderr.decode('utf-8', 'replace').strip().splitlines()[-1:] or ['']
        raise RunnerError(f'phân tích lỗi (exit {p.returncode}): {tail[0][:300]}')
    try:
        return json.loads(p.stdout.decode('utf-8'))
    except ValueError:
        raise RunnerError('kết quả phân tích không phải JSON hợp lệ') from None
