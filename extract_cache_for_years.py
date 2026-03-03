import argparse
import csv
import io
import json
import os
import re
import time
import urllib.parse
import urllib.request
import urllib.error
from collections import Counter
from datetime import datetime

import config
from scraper import SAIAScraper, extraer_anio


YEAR_RE = re.compile(r"(\d{4})")


def parse_years(value):
    parts = [p.strip() for p in re.split(r"[,\s;]+", value or "") if p.strip()]
    if not parts:
        raise ValueError("Debe indicar al menos un anio, ej: 2024,2023")
    # Mantener orden de entrada eliminando duplicados.
    return list(dict.fromkeys(parts))


def resolve_output_path(path_value):
    raw = path_value or "radicados_cache_2024_2023.json"
    if os.path.isabs(raw):
        return raw
    return os.path.join(config.BASE_DIR, raw)


def summary_by_year(rows):
    counter = Counter(str((r or {}).get("anio") or "desconocido") for r in rows)
    return sorted(counter.items(), key=lambda kv: kv[0], reverse=True)


def build_auth_headers(scraper):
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


def request_json(url, headers, method="GET", data=None, timeout=35, retries=4):
    payload = None
    if data is not None:
        payload = urllib.parse.urlencode(data).encode("utf-8")
    last_exc = None
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(url, data=payload, method=method)
            for k, v in headers.items():
                req.add_header(k, v)
            if data is not None:
                req.add_header("Content-Type", "application/x-www-form-urlencoded; charset=UTF-8")
            with urllib.request.urlopen(req, timeout=timeout) as r:
                text = r.read().decode("utf-8", errors="ignore")
            return json.loads(text)
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ValueError) as exc:
            last_exc = exc
            if attempt >= retries:
                break
            # Backoff corto para evitar cortar extraccion por latencia temporal.
            time.sleep(min(10, attempt * 2))
    raise RuntimeError(f"request_json fallo tras {retries} intentos: {last_exc}")


def compute_date_range(years):
    parsed = sorted(int(y) for y in years)
    start = f"{parsed[0]}-01-01"
    end = f"{parsed[-1]}-12-31"
    return start, end


def extract_via_api(scraper, years, mailbox_id=772):
    headers = build_auth_headers(scraper)
    base = config.BASE_URL.rstrip("/")

    start_date, end_date = compute_date_range(years)
    form = {
        "idbusqueda_componente": str(mailbox_id),
        "adicionar_consulta": "1",
        "bqCampo_numero": "",
        "bqCondicional_numero": "=",
        "bqCampo_fecha_registro_x": start_date,
        "bqComparador_fecha_registro": "y",
        "bqTipo_fecha_registro_x": "date",
        "fecha_registro_y": end_date,
    }
    process = request_json(f"{base}/api/mailbox/processSearch", headers, method="POST", data=form)
    if not process.get("success"):
        raise RuntimeError(f"processSearch fallo: {process.get('message')}")

    filter_data = process.get("data") or {}
    request_filter = {}
    for k in ["idbusqueda_filtro_temp", "idbusqueda_filtro", "variable_busqueda", "searchFilter"]:
        v = filter_data.get(k)
        if v is not None and str(v).strip():
            request_filter[k] = str(v).strip()

    print(
        f"API_FILTER mailbox={mailbox_id} start={start_date} end={end_date} "
        f"filter={request_filter}",
        flush=True,
    )

    # Usar export recursivo del mailbox para obtener dataset completo y estable.
    export_columns = json.dumps(["numero", "fecha_registro", "iddocumento"])
    temp_url = ""
    page_number = 1
    final_url = ""
    for i in range(1, 5000):
        params = {
            "exportColumns": export_columns,
            "type": "csv",
            "tempUrl": temp_url,
            "pageNumber": str(page_number),
        }
        params.update(request_filter)
        data = request_json(
            f"{base}/api/mailbox/{mailbox_id}/export?{urllib.parse.urlencode(params)}",
            headers,
            method="GET",
        )
        if not data.get("success"):
            raise RuntimeError(f"export fallo en iter {i}: {data.get('message')}")

        payload = data.get("data") or {}
        if payload.get("url"):
            final_url = str(payload["url"]).strip()
            print(f"API_EXPORT_READY iter={i} page={page_number} url={final_url}", flush=True)
            break

        temp_url = payload.get("tempUrl") or temp_url
        page_number = int(payload.get("pageNumber") or (page_number + 1))
        if i % 5 == 0:
            print(f"API_EXPORT_PROGRESS iter={i} next_page={page_number}", flush=True)

    if not final_url:
        raise RuntimeError("No se obtuvo URL final de export")

    # Descargar CSV generado.
    csv_url = base + "/" + final_url.lstrip("/")
    req = urllib.request.Request(csv_url)
    req.add_header("Cookie", scraper.cookie_str)
    req.add_header("User-Agent", scraper.user_agent)
    with urllib.request.urlopen(req, timeout=180) as r:
        raw = r.read()
    text = raw.decode("utf-8", errors="ignore")
    print(f"API_EXPORT_DOWNLOADED bytes={len(raw)}", flush=True)

    target_years = set(years)
    seen = set()
    out = []
    page = 1
    reader = csv.reader(io.StringIO(text))
    for idx, row in enumerate(reader, start=1):
        if len(row) < 3:
            continue
        rad = str(row[0] or "").replace("\ufeff", "").strip()
        fecha = str(row[1] or "").strip()
        doc_id = str(row[2] or "").strip()
        if not rad.isdigit() or not doc_id.isdigit():
            continue
        anio = extraer_anio(fecha) or ""
        if anio not in target_years:
            continue
        if rad in seen:
            continue
        seen.add(rad)
        out.append(
            {
                "radicado": rad,
                "fecha": fecha,
                "anio": anio,
                "enlace": f"views/documento/index_acordeon.php?documentId={doc_id}",
                "pagina": page,
            }
        )
        # pagina aproximada para trazabilidad (20 por pagina logica de grilla).
        page = (len(out) // 20) + 1
        if len(out) % 2000 == 0:
            print(f"API_PARSE_PROGRESS rows={len(out)} csv_line={idx}", flush=True)

    print(f"API_DONE extracted={len(out)} unique_radicados={len(seen)}", flush=True)
    return out


def extract_via_ui(scraper, years, max_pages):
    original_years = list(config.YEARS_TO_PROCESS)
    original_max_pages = getattr(config, "MAX_PAGES_TO_EXTRACT", None)
    try:
        config.YEARS_TO_PROCESS = list(years)
        config.MAX_PAGES_TO_EXTRACT = max_pages
        scraper._navegar_a_pqrsd()
        if not scraper._entrar_grilla():
            print("No se pudo entrar a grilla (intento 1), reintentando...", flush=True)
            scraper._navegar_a_pqrsd()
            if not scraper._entrar_grilla():
                raise RuntimeError("No se pudo entrar a la grilla de PQRSD")
        return scraper.extraer_todos_radicados()
    finally:
        config.YEARS_TO_PROCESS = original_years
        config.MAX_PAGES_TO_EXTRACT = original_max_pages


def main():
    parser = argparse.ArgumentParser(
        description="Extrae cache completo de radicados SAIA para anios especificos."
    )
    parser.add_argument(
        "--years",
        required=True,
        help="Lista de anios separada por coma. Ej: 2024,2023",
    )
    parser.add_argument(
        "--output-cache",
        default="radicados_cache_2024_2023.json",
        help="Ruta de salida del cache JSON.",
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=None,
        help="Limite de paginas para extraccion UI (None = sin limite).",
    )
    parser.add_argument(
        "--mode",
        choices=["api", "ui"],
        default="api",
        help="Modo de extraccion. Recomendado: api.",
    )
    parser.add_argument(
        "--mailbox-id",
        type=int,
        default=772,
        help="ID del componente de busqueda para resolveReport.",
    )
    args = parser.parse_args()

    years = parse_years(args.years)
    out_path = resolve_output_path(args.output_cache)

    print(
        f"EXTRACT_START mode={args.mode} years={years} max_pages={args.max_pages} "
        f"mailbox_id={args.mailbox_id} out={out_path}",
        flush=True,
    )
    start = time.time()

    scraper = SAIAScraper()
    rows = []
    try:
        scraper.iniciar_driver()
        scraper.login()
        if args.mode == "api":
            rows = extract_via_api(scraper, years=years, mailbox_id=args.mailbox_id)
        else:
            rows = extract_via_ui(scraper, years=years, max_pages=args.max_pages)
    finally:
        try:
            if scraper.driver:
                scraper.driver.quit()
        except Exception:
            pass

    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False)

    elapsed = int(time.time() - start)
    print(f"EXTRACT_DONE elapsed={elapsed}s rows={len(rows)} out={out_path}", flush=True)
    for year, count in summary_by_year(rows):
        print(f"  YEAR {year}: {count}", flush=True)


if __name__ == "__main__":
    main()
