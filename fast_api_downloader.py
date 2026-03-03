import csv
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

import config
from scraper import SAIAScraper, cargar_descargados, extraer_anio, registrar_log


RETRIES_PER_DOC = 2
PAUSE_BETWEEN_DOCS_SEC = 0.05
RELOGIN_INTERVAL = 200
REQUEST_TIMEOUT = 30
MIN_PDF_BYTES = 100

DOC_ID_RE = re.compile(r"documentid=(\d+)", re.IGNORECASE)
PDF_SRC_RE = re.compile(r"src=['\"]([^'\"]+\.pdf[^'\"]*)['\"]", re.IGNORECASE)


class AuthExpired(Exception):
    pass


def parse_years(value):
    if value is None:
        return list(config.YEARS_TO_PROCESS)
    if isinstance(value, str):
        parts = [p.strip() for p in re.split(r"[,\s;]+", value) if p.strip()]
    else:
        parts = [str(p).strip() for p in value if str(p).strip()]
    # Mantener orden de entrada eliminando duplicados.
    return list(dict.fromkeys(parts))


def resolve_cache_path(cache_path=None):
    raw = cache_path or os.environ.get("CACHE_FILE_OVERRIDE") or "radicados_cache.json"
    if os.path.isabs(raw):
        return raw
    return os.path.join(config.BASE_DIR, raw)


def apply_log_override(log_file=None):
    raw = log_file or os.environ.get("LOG_FILE_OVERRIDE")
    if not raw:
        return config.LOG_FILE
    if not os.path.isabs(raw):
        raw = os.path.join(config.BASE_DIR, raw)
    parent = os.path.dirname(raw)
    if parent:
        os.makedirs(parent, exist_ok=True)
    config.LOG_FILE = raw
    return config.LOG_FILE


def load_error_counts():
    counts = {}
    if os.path.exists(config.LOG_FILE):
        with open(config.LOG_FILE, "r", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                if row.get("estado") != "error":
                    continue
                rad = (row.get("radicado") or "").strip()
                if not rad:
                    continue
                counts[rad] = counts.get(rad, 0) + 1
    return counts


def existing_pdfs():
    out = set()
    if not os.path.isdir(config.DOWNLOAD_DIR):
        return out
    for root, _, files in os.walk(config.DOWNLOAD_DIR):
        for fn in files:
            if fn.lower().endswith(".pdf") and fn.startswith("PQRSD_"):
                out.add(fn)
    return out


def load_cache(cache_path=None):
    cache_path = resolve_cache_path(cache_path)
    if not os.path.exists(cache_path):
        return []
    with open(cache_path, "r", encoding="utf-8") as f:
        return json.load(f)


def extract_document_id(info):
    enlace = (info or {}).get("enlace") or ""
    m = DOC_ID_RE.search(enlace)
    return m.group(1) if m else ""


def auth_headers(scraper):
    token = scraper.driver.execute_script("return localStorage.getItem('token') || '';")
    key = scraper.driver.execute_script("return localStorage.getItem('key') || '';")
    return {
        "Cookie": scraper.cookie_str,
        "User-Agent": scraper.user_agent,
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "X-Requested-With": "XMLHttpRequest",
        "X-Bearer-Key": key,
        "X-Bearer-Token": token,
    }


def api_get_json(url, headers):
    req = urllib.request.Request(url)
    for k, v in headers.items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as r:
            text = r.read().decode("utf-8", errors="ignore")
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", errors="ignore")
        except Exception:
            pass
        if e.code == 401:
            raise AuthExpired("401 Unauthorized")
        raise RuntimeError(f"HTTP {e.code}: {body[:180]}")
    try:
        data = json.loads(text)
    except Exception:
        raise RuntimeError(f"JSON invalido: {text[:180]}")
    msg = str((data or {}).get("message") or "").lower()
    if "authentication required" in msg:
        raise AuthExpired("Authentication Required")
    return data


def fetch_pdf_url(base_url, document_id, headers):
    api_url = (
        base_url.rstrip("/")
        + f"/api/documentViewer/{document_id}/generateShow?showPdf=1&refreshPdf=0"
    )
    payload = api_get_json(api_url, headers)
    if payload.get("success") not in (1, True):
        raise RuntimeError(f"generateShow sin exito: {payload.get('message')}")
    template = ((payload.get("data") or {}).get("template") or "").strip()
    m = PDF_SRC_RE.search(template)
    if not m:
        raise RuntimeError("No se encontro src PDF en template")
    return urllib.parse.urljoin(base_url, m.group(1))


def download_pdf(pdf_url, dest_path, headers):
    req = urllib.request.Request(pdf_url)
    for k, v in headers.items():
        if k in {"Cookie", "User-Agent", "X-Bearer-Key", "X-Bearer-Token"}:
            req.add_header(k, v)
    with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as r:
        content = r.read()
    if len(content) < MIN_PDF_BYTES:
        raise RuntimeError("PDF demasiado pequeno")
    os.makedirs(os.path.dirname(dest_path), exist_ok=True)
    with open(dest_path, "wb") as f:
        f.write(content)


def compact_error(exc, max_len=170):
    text = str(exc).replace("\r", " ").replace("\n", " ").strip()
    return text[:max_len] if text else type(exc).__name__


def build_targets(cache_path=None, years=None, log_missing_docid=True, verbose=True):
    resolved_cache = resolve_cache_path(cache_path)
    resolved_years = parse_years(years if years is not None else os.environ.get("YEARS_TO_PROCESS_OVERRIDE"))
    cache = load_cache(resolved_cache)
    if not cache:
        return []

    ok_prev, _ = cargar_descargados()
    err_counts = load_error_counts()
    disk = existing_pdfs()
    seen = set()
    targets = []
    omitted_ok = 0
    omitted_year = 0
    omitted_noid = 0

    for info in cache:
        rad = str((info or {}).get("radicado") or "").strip()
        if not rad or rad in seen:
            continue
        seen.add(rad)

        fecha = str((info or {}).get("fecha") or "").strip()
        anio = str((info or {}).get("anio") or "").strip() or (extraer_anio(fecha) or "desconocido")
        if anio not in resolved_years:
            omitted_year += 1
            continue

        nombre = f"PQRSD_{rad}.pdf"
        if rad in ok_prev or nombre in disk:
            omitted_ok += 1
            continue

        document_id = extract_document_id(info)
        if not document_id:
            omitted_noid += 1
            if log_missing_docid:
                registrar_log(rad, fecha, "", "error", "Sin documentId en cache")
            continue

        targets.append(
            {
                "radicado": rad,
                "fecha": fecha,
                "anio": anio,
                "document_id": document_id,
                "prev_errors": err_counts.get(rad, 0),
            }
        )

    if verbose:
        print(f"Cache usado: {resolved_cache}")
        print(f"Anios objetivo: {resolved_years}")
        print(f"Log usado: {config.LOG_FILE}")
        print(f"Cache cargado: {len(cache)}")
        print(f"Omitidos (ya ok/en disco): {omitted_ok}")
        print(f"Omitidos (anio fuera de rango): {omitted_year}")
        print(f"Omitidos (sin documentId): {omitted_noid}")
        print(f"Pendientes por API: {len(targets)}")
    return targets


def main():
    apply_log_override()
    runtime_cache = resolve_cache_path()
    runtime_years = parse_years(os.environ.get("YEARS_TO_PROCESS_OVERRIDE"))

    start = time.time()
    targets = build_targets(
        cache_path=runtime_cache,
        years=runtime_years,
        log_missing_docid=True,
        verbose=True,
    )
    if not targets:
        print("No hay pendientes por procesar.")
        return

    s = SAIAScraper()
    headers = None
    ok = 0
    err = 0
    auth_refreshes = 0

    try:
        s.iniciar_driver()
        s.login()
        headers = auth_headers(s)

        for i, item in enumerate(targets, start=1):
            rad = item["radicado"]
            fecha = item["fecha"]
            anio = item["anio"]
            doc_id = item["document_id"]
            nombre = f"PQRSD_{rad}.pdf"
            dest = os.path.join(config.DOWNLOAD_DIR, anio, nombre)

            if os.path.exists(dest):
                continue

            if i % RELOGIN_INTERVAL == 0:
                s.login()
                headers = auth_headers(s)
                auth_refreshes += 1

            done = False
            last_err = ""
            for _ in range(RETRIES_PER_DOC):
                try:
                    pdf_url = fetch_pdf_url(config.BASE_URL, doc_id, headers)
                    download_pdf(pdf_url, dest, headers)
                    registrar_log(rad, fecha, nombre, "ok")
                    ok += 1
                    done = True
                    print(
                        f"[{i}/{len(targets)}] OK {nombre} (docId={doc_id}, prev_err={item['prev_errors']})",
                        flush=True,
                    )
                    break
                except AuthExpired:
                    s.login()
                    headers = auth_headers(s)
                    auth_refreshes += 1
                    last_err = "Auth renovada"
                except Exception as exc:
                    last_err = compact_error(exc)

            if not done:
                err += 1
                registrar_log(rad, fecha, "", "error", last_err or "Error desconocido")
                print(
                    f"[{i}/{len(targets)}] ERR radicado={rad} docId={doc_id} -> {last_err}",
                    flush=True,
                )

            if PAUSE_BETWEEN_DOCS_SEC > 0:
                time.sleep(PAUSE_BETWEEN_DOCS_SEC)

    finally:
        try:
            if s.driver:
                s.driver.quit()
        except Exception:
            pass

    elapsed = int(time.time() - start)
    print(
        f"FIN elapsed={elapsed}s ok={ok} err={err} auth_refreshes={auth_refreshes} total={len(targets)}",
        flush=True,
    )


if __name__ == "__main__":
    main()
