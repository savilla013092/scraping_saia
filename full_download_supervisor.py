import io
import os
import subprocess
import sys
import time
from contextlib import redirect_stdout
from datetime import datetime

from fast_api_downloader import build_targets


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOGS_DIR = os.path.join(BASE_DIR, "logs")
CHECK_BACKOFF_SEC = 20


def count_pending():
    cache_override = os.environ.get("CACHE_FILE_OVERRIDE")
    years_override = os.environ.get("YEARS_TO_PROCESS_OVERRIDE")
    sink = io.StringIO()
    with redirect_stdout(sink):
        targets = build_targets(
            cache_path=cache_override,
            years=years_override,
            log_missing_docid=False,
            verbose=False,
        )
    return len(targets)


def run_downloader_once(cycle):
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    os.makedirs(LOGS_DIR, exist_ok=True)
    out_log = os.path.join(LOGS_DIR, f"fast_api_supervised_run_{ts}.out.log")
    err_log = os.path.join(LOGS_DIR, f"fast_api_supervised_run_{ts}.err.log")
    cmd = [sys.executable, os.path.join(BASE_DIR, "fast_api_downloader.py")]

    print(f"[cycle {cycle}] start: {datetime.now().isoformat()}", flush=True)
    print(f"[cycle {cycle}] out_log={os.path.basename(out_log)}", flush=True)
    print(f"[cycle {cycle}] err_log={os.path.basename(err_log)}", flush=True)

    with open(out_log, "w", encoding="utf-8") as out, open(err_log, "w", encoding="utf-8") as err:
        proc = subprocess.Popen(cmd, cwd=BASE_DIR, stdout=out, stderr=err)
        rc = proc.wait()

    print(f"[cycle {cycle}] end rc={rc} at {datetime.now().isoformat()}", flush=True)
    return rc


def main():
    print(f"SUPERVISOR_START {datetime.now().isoformat()}", flush=True)
    print(
        "SUPERVISOR_CONFIG "
        f"cache={os.environ.get('CACHE_FILE_OVERRIDE', 'radicados_cache.json')} "
        f"years={os.environ.get('YEARS_TO_PROCESS_OVERRIDE', 'config.YEARS_TO_PROCESS')}",
        flush=True,
    )
    cycle = 0

    while True:
        try:
            pending = count_pending()
        except Exception as exc:
            print(f"[cycle {cycle}] pending_check_error={type(exc).__name__}: {exc}", flush=True)
            time.sleep(CHECK_BACKOFF_SEC)
            continue

        print(f"[cycle {cycle}] pending={pending}", flush=True)
        if pending <= 0:
            print(f"SUPERVISOR_DONE {datetime.now().isoformat()}", flush=True)
            break

        cycle += 1
        rc = run_downloader_once(cycle)
        if rc != 0:
            print(f"[cycle {cycle}] non_zero_exit, retrying in {CHECK_BACKOFF_SEC}s", flush=True)
            time.sleep(CHECK_BACKOFF_SEC)


if __name__ == "__main__":
    main()
