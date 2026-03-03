import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime

from fast_api_downloader import build_targets


BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def parse_years(value):
    parts = [p.strip() for p in re.split(r"[,\s;]+", value or "") if p.strip()]
    if not parts:
        raise ValueError("Debe indicar al menos un anio")
    return list(dict.fromkeys(parts))


def resolve_path(path_value, default_name):
    raw = path_value or default_name
    if os.path.isabs(raw):
        return raw
    return os.path.join(BASE_DIR, raw)


def count_pending(cache_path, years):
    targets = build_targets(
        cache_path=cache_path,
        years=years,
        log_missing_docid=False,
        verbose=False,
    )
    return len(targets)


def wait_until_done(cache_path, years, poll_seconds, zero_confirmations):
    print(
        f"WAIT_START {datetime.now().isoformat()} cache={cache_path} years={years}",
        flush=True,
    )
    last_reported = None
    zero_streak = 0

    while True:
        pending = count_pending(cache_path, years)
        if pending != last_reported:
            print(f"WAIT_PENDING pending={pending} at {datetime.now().isoformat()}", flush=True)
            last_reported = pending

        if pending <= 0:
            zero_streak += 1
            print(
                f"WAIT_ZERO_CONFIRM {zero_streak}/{zero_confirmations} at {datetime.now().isoformat()}",
                flush=True,
            )
            if zero_streak >= zero_confirmations:
                print(f"WAIT_DONE {datetime.now().isoformat()}", flush=True)
                return
        else:
            zero_streak = 0

        time.sleep(max(5, poll_seconds))


def run_extract(years, output_cache, max_pages=None):
    cmd = [
        sys.executable,
        os.path.join(BASE_DIR, "extract_cache_for_years.py"),
        "--years",
        ",".join(years),
        "--output-cache",
        output_cache,
    ]
    if max_pages is not None:
        cmd.extend(["--max-pages", str(max_pages)])

    print(f"EXTRACT_RUN cmd={' '.join(cmd)}", flush=True)
    rc = subprocess.call(cmd, cwd=BASE_DIR)
    print(f"EXTRACT_EXIT rc={rc} at {datetime.now().isoformat()}", flush=True)
    if rc != 0:
        raise RuntimeError(f"Fallo extraccion de cache 2024/2023. rc={rc}")


def read_cache_stats(cache_path, years):
    if not os.path.exists(cache_path):
        return {"rows": 0, "year_rows": 0, "years": {}}

    with open(cache_path, "r", encoding="utf-8") as f:
        arr = json.load(f)

    by_year = {}
    for item in arr:
        y = str((item or {}).get("anio") or "").strip()
        by_year[y] = by_year.get(y, 0) + 1

    year_rows = sum(by_year.get(y, 0) for y in years)
    return {"rows": len(arr), "year_rows": year_rows, "years": by_year}


def extract_with_retries(years, cache_path, max_pages, retry_seconds, max_attempts):
    attempt = 0
    while True:
        attempt += 1
        print(
            f"EXTRACT_ATTEMPT {attempt} at {datetime.now().isoformat()} years={years}",
            flush=True,
        )
        run_extract(years=years, output_cache=cache_path, max_pages=max_pages)
        stats = read_cache_stats(cache_path, years)
        print(
            f"EXTRACT_CACHE_STATS rows={stats['rows']} year_rows={stats['year_rows']} years={stats['years']}",
            flush=True,
        )
        if stats["year_rows"] > 0:
            print("EXTRACT_ACCEPTED non-empty target cache", flush=True)
            return

        if max_attempts and attempt >= max_attempts:
            raise RuntimeError(
                f"Extraccion vacia tras {attempt} intentos para anios {years}"
            )

        print(
            f"EXTRACT_EMPTY_RETRY waiting {retry_seconds}s before next attempt",
            flush=True,
        )
        time.sleep(max(60, retry_seconds))


def run_supervisor(cache_path, years, log_override=None):
    env = os.environ.copy()
    env["CACHE_FILE_OVERRIDE"] = cache_path
    env["YEARS_TO_PROCESS_OVERRIDE"] = ",".join(years)
    if log_override:
        env["LOG_FILE_OVERRIDE"] = log_override

    cmd = [sys.executable, os.path.join(BASE_DIR, "full_download_supervisor.py")]
    print(
        f"SUPERVISOR_RUN cache={cache_path} years={years} "
        f"log_override={log_override or 'default'}",
        flush=True,
    )
    rc = subprocess.call(cmd, cwd=BASE_DIR, env=env)
    print(f"SUPERVISOR_EXIT rc={rc} at {datetime.now().isoformat()}", flush=True)
    if rc != 0:
        raise RuntimeError(f"Fallo supervisor 2024/2023. rc={rc}")


def main():
    parser = argparse.ArgumentParser(
        description=(
            "Encadena automaticamente la fase 2024/2023 cuando finalice "
            "la fase actual (por defecto 2025/2026)."
        )
    )
    parser.add_argument(
        "--wait-years",
        default="2025,2026",
        help="Anios de la fase actual a esperar.",
    )
    parser.add_argument(
        "--wait-cache",
        default="radicados_cache.json",
        help="Cache usado por la fase actual.",
    )
    parser.add_argument(
        "--next-years",
        default="2024,2023",
        help="Anios de la fase siguiente.",
    )
    parser.add_argument(
        "--next-cache",
        default="radicados_cache_2024_2023.json",
        help="Cache de salida para la siguiente fase.",
    )
    parser.add_argument(
        "--poll-seconds",
        type=int,
        default=60,
        help="Intervalo de chequeo del pendiente de la fase actual.",
    )
    parser.add_argument(
        "--zero-confirmations",
        type=int,
        default=2,
        help="Confirmaciones consecutivas de pending=0 antes de arrancar la siguiente fase.",
    )
    parser.add_argument(
        "--extract-max-pages",
        type=int,
        default=None,
        help="Limite de paginas para extraccion 2024/2023 (None=sin limite).",
    )
    parser.add_argument(
        "--log-file-override",
        default=None,
        help="Log CSV alternativo para la fase siguiente.",
    )
    parser.add_argument(
        "--extract-retry-seconds",
        type=int,
        default=1800,
        help="Segundos entre reintentos de extraccion si el cache objetivo queda vacio.",
    )
    parser.add_argument(
        "--extract-max-attempts",
        type=int,
        default=0,
        help="Maximo de intentos de extraccion vacia (0 = infinito).",
    )
    args = parser.parse_args()

    wait_years = parse_years(args.wait_years)
    next_years = parse_years(args.next_years)
    wait_cache = resolve_path(args.wait_cache, "radicados_cache.json")
    next_cache = resolve_path(args.next_cache, "radicados_cache_2024_2023.json")
    log_override = args.log_file_override
    if log_override and not os.path.isabs(log_override):
        log_override = resolve_path(log_override, "log_descargas.csv")

    print(f"CHAIN_START {datetime.now().isoformat()}", flush=True)
    print(
        f"CHAIN_CONFIG wait_years={wait_years} wait_cache={wait_cache} "
        f"next_years={next_years} next_cache={next_cache}",
        flush=True,
    )

    wait_until_done(
        cache_path=wait_cache,
        years=wait_years,
        poll_seconds=args.poll_seconds,
        zero_confirmations=max(1, args.zero_confirmations),
    )
    extract_with_retries(
        years=next_years,
        cache_path=next_cache,
        max_pages=args.extract_max_pages,
        retry_seconds=args.extract_retry_seconds,
        max_attempts=max(0, args.extract_max_attempts),
    )
    run_supervisor(
        cache_path=next_cache,
        years=next_years,
        log_override=log_override,
    )

    print(f"CHAIN_DONE {datetime.now().isoformat()}", flush=True)


if __name__ == "__main__":
    main()
