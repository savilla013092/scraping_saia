"""
Scraper automatizado para descargar documentos PQRSD desde SAIA.

Estrategia en 2 fases:
  Fase 1: Navegar todas las paginas de la grilla y extraer info de radicados
           (numero, fecha, enlace al visor). Resultados se guardan en cache JSON.
  Fase 2: Recorrer la grilla pagina por pagina. En cada pagina:
           - Clic en radicado > visor iframe > encontrar URL del PDF > descargar via urllib
           - Volver a la grilla para el siguiente radicado

Uso: python scraper.py
"""
import os
import re
import csv
import sys
import time
import json
import urllib.request
from datetime import datetime

if sys.stdout.encoding != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if sys.stderr.encoding != "utf-8":
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import (
    TimeoutException,
    NoSuchElementException,
    StaleElementReferenceException,
    NoSuchFrameException,
)
from webdriver_manager.chrome import ChromeDriverManager
import config


def cargar_descargados():
    ok = set()
    errores_por_radicado = {}
    if os.path.exists(config.LOG_FILE):
        with open(config.LOG_FILE, "r", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                rad = (row.get("radicado") or "").strip()
                if not rad:
                    continue
                if row.get("estado") == "ok":
                    ok.add(rad)
                elif row.get("estado") == "error":
                    errores_por_radicado[rad] = errores_por_radicado.get(rad, 0) + 1

    agotados = {
        rad for rad, cnt in errores_por_radicado.items()
        if cnt >= config.RETRY_COUNT and rad not in ok
    }
    return ok, agotados


def registrar_log(radicado, fecha, archivo, estado, error=""):
    existe = os.path.exists(config.LOG_FILE)
    with open(config.LOG_FILE, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["radicado", "fecha", "archivo", "estado", "error", "timestamp"])
        if not existe:
            w.writeheader()
        w.writerow({"radicado": radicado, "fecha": fecha, "archivo": archivo,
                     "estado": estado, "error": error, "timestamp": datetime.now().isoformat()})


def extraer_anio(texto):
    m = re.search(r"(\d{4})-\d{2}-\d{2}", texto)
    return m.group(1) if m else None


class SAIAScraper:
    def __init__(self):
        self.driver = None
        self.wait = None
        self.descargados = set()
        self.stats = {"ok": 0, "error": 0, "omitidos": 0}
        self.cookie_str = ""
        self.user_agent = ""

    def iniciar_driver(self):
        opts = Options()
        if config.HEADLESS:
            opts.add_argument("--headless=new")
        opts.add_argument("--start-maximized")
        opts.add_argument("--no-sandbox")
        opts.add_argument("--disable-dev-shm-usage")
        opts.add_argument("--disable-popup-blocking")
        opts.add_experimental_option("prefs", {
            "download.default_directory": config.DOWNLOAD_DIR,
            "download.prompt_for_download": False,
            "download.directory_upgrade": True,
            "plugins.always_open_pdf_externally": True,
        })
        service = Service(ChromeDriverManager().install())
        self.driver = webdriver.Chrome(service=service, options=opts)
        self.wait = WebDriverWait(self.driver, config.TIMEOUT)
        self.driver.execute_cdp_cmd("Page.setDownloadBehavior", {
            "behavior": "allow", "downloadPath": config.DOWNLOAD_DIR,
        })
        print("Chrome iniciado.")

    def login(self):
        config.ensure_credentials()
        self.driver.get(config.BASE_URL)
        time.sleep(3)
        self.wait.until(EC.presence_of_element_located((By.ID, "username"))).send_keys(config.USERNAME)
        self.driver.find_element(By.ID, "password").send_keys(config.PASSWORD)
        self.driver.find_element(By.ID, "access").click()
        time.sleep(5)
        self.driver.execute_script("""
            var cb=document.querySelector('#dinamic_modal .btn-danger'); if(cb) cb.click();
            var m=document.getElementById('dinamic_modal');
            if(m){m.style.display='none';m.classList.remove('show');}
            document.body.classList.remove('modal-open');
            document.body.style.paddingRight='';
            document.querySelectorAll('.modal-backdrop').forEach(function(b){b.remove();});
            var t=document.querySelector('.iziToast-close'); if(t) t.click();
        """)
        time.sleep(1)
        cookies = self.driver.get_cookies()
        self.cookie_str = "; ".join(f"{c['name']}={c['value']}" for c in cookies)
        self.user_agent = self.driver.execute_script("return navigator.userAgent")
        print("Login exitoso.")

    def _navegar_a_pqrsd(self):
        """Menu > Reportes > PQRSD."""
        self.driver.switch_to.default_content()
        rep = self.wait.until(EC.presence_of_element_located(
            (By.CSS_SELECTOR, "li[data-name='reportes'] > a")))
        self.driver.execute_script("arguments[0].click();", rep)
        time.sleep(3)
        pq = self.wait.until(EC.presence_of_element_located(
            (By.CSS_SELECTOR, "a[data-name='reporte_vregistro_pqrsd']")))
        self.driver.execute_script("arguments[0].click();", pq)
        time.sleep(5)

    def _hay_radicados_visibles(self):
        """Detecta si la grilla ya cargo filas con radicados."""
        return bool(
            self.driver.find_elements(By.CSS_SELECTOR, "div.kenlace_saia")
            or self.driver.find_elements(By.CSS_SELECTOR, "#table tbody tr")
        )

    def _esperar_radicados(self, timeout=20):
        try:
            WebDriverWait(self.driver, timeout).until(lambda d: self._hay_radicados_visibles())
            return True
        except TimeoutException:
            return False

    def _entrar_iframe_grilla_directo(self):
        """Entra directo al iframe de grilla cuando el src lo permite."""
        candidatos = []
        for ifr in self.driver.find_elements(By.TAG_NAME, "iframe"):
            src = (ifr.get_attribute("src") or "").lower()
            if "grilla.php" in src and "kaiten_dashboard" not in src:
                candidatos.append(ifr)
        if not candidatos:
            return False
        self.driver.switch_to.frame(candidatos[-1])
        return True

    def _entrar_grilla(self):
        """default > workspace > iframe de grilla, con reintentos por carga lenta."""
        limite = time.time() + max(config.TIMEOUT, 30)
        while time.time() < limite:
            try:
                self.driver.switch_to.default_content()
                ws = self.wait.until(EC.presence_of_element_located(
                    (By.CSS_SELECTOR, "iframe[name='workspace']")))
                self.driver.switch_to.frame(ws)

                # Estrategia 1: iframe grilla por src (mas estable con UI actual).
                if self._entrar_iframe_grilla_directo():
                    if self._esperar_radicados(timeout=8):
                        return True
                    self.driver.switch_to.parent_frame()

                # Estrategia 2: busqueda recursiva de iframes.
                if self._buscar_iframe_radicados():
                    if self._esperar_radicados(timeout=8):
                        return True
            except Exception:
                pass
            time.sleep(2)
        return False

    def _buscar_iframe_radicados(self, prof=0):
        if prof > 3:
            return False
        if self._hay_radicados_visibles():
            return True
        for ifr in self.driver.find_elements(By.TAG_NAME, "iframe"):
            try:
                self.driver.switch_to.frame(ifr)
                time.sleep(1)
                if self._buscar_iframe_radicados(prof + 1):
                    return True
                self.driver.switch_to.parent_frame()
            except Exception:
                try:
                    self.driver.switch_to.parent_frame()
                except Exception:
                    pass
        return False

    # ------------------------------------------------------------------
    # FASE 1: Extraer todos los radicados de todas las paginas
    # ------------------------------------------------------------------

    def extraer_todos_radicados(self):
        """Recorre todas las paginas y extrae radicados con enlace."""
        print("\n=== FASE 1: Extrayendo radicados ===")
        todos = []
        pagina = 1
        vacias_consecutivas = 0
        max_paginas = getattr(config, "MAX_PAGES_TO_EXTRACT", None)

        while True:
            if max_paginas and pagina > int(max_paginas):
                print(f"  Limite rapido alcanzado: {max_paginas} paginas.")
                break

            print(f"  Pagina {pagina}...", end=" ", flush=True)
            time.sleep(0.5)
            self._esperar_radicados(timeout=5)

            filas = self.driver.find_elements(By.CSS_SELECTOR, "#table tbody tr")
            if not filas:
                print("0 radicados.")
                vacias_consecutivas += 1
                if vacias_consecutivas >= 3:
                    print("  Fin por paginas vacias consecutivas.")
                    break
                if not self._avanzar_pagina():
                    break
                pagina += 1
                continue

            vacias_consecutivas = 0
            count = 0
            fin_rango = False

            for fila in filas:
                try:
                    celdas = fila.find_elements(By.TAG_NAME, "td")
                    if len(celdas) < 2:
                        continue
                    div_rad = celdas[0].find_elements(By.CSS_SELECTOR, "div.kenlace_saia")
                    if not div_rad:
                        continue
                    rad = div_rad[0].text.strip()
                    enlace = div_rad[0].get_attribute("enlace") or ""
                    fecha = celdas[1].text.strip()
                    anio = extraer_anio(fecha)
                    if not rad:
                        continue

                    # Filtrar por anos
                    if anio and anio not in config.YEARS_TO_PROCESS:
                        if anio and int(anio) < min(int(y) for y in config.YEARS_TO_PROCESS):
                            fin_rango = True
                        continue

                    todos.append({"radicado": rad, "fecha": fecha, "anio": anio or "desconocido",
                                  "enlace": enlace, "pagina": pagina})
                    count += 1
                except Exception:
                    continue

            print(f"{count} radicados.")

            if fin_rango:
                print("  Llegamos al limite del rango de anos.")
                break

            # Siguiente pagina
            if not self._avanzar_pagina():
                break

            pagina += 1

        print(f"\nTotal radicados: {len(todos)}")
        return todos

    # ------------------------------------------------------------------
    # FASE 2: Descargar recorriendo la grilla pagina por pagina
    # ------------------------------------------------------------------

    def descargar_todos(self, radicados):
        """Descarga cada radicado ubicandolo en la grilla actual."""
        pendientes = [r for r in radicados if r["radicado"] not in self.descargados]
        self.stats["omitidos"] = len(radicados) - len(pendientes)
        print(f"\n=== FASE 2: Descargando documentos ===")
        print(f"  Total: {len(radicados)}, Pendientes: {len(pendientes)}, Ya descargados: {self.stats['omitidos']}")

        en_grilla = False
        pagina_actual = 1

        for i, info in enumerate(pendientes, 1):
            rad = info["radicado"]
            num_pagina = info.get("pagina", "?")
            print(f"  [{i}/{len(pendientes)}] Radicado {rad} (cache p.{num_pagina})...", end=" ", flush=True)

            # Asegurar que estamos en la grilla
            if not en_grilla:
                en_grilla = self._volver_a_grilla()
                if not en_grilla:
                    # Re-navegar completo
                    self._navegar_a_pqrsd()
                    en_grilla = self._entrar_grilla()
                    pagina_actual = 1
                    if not en_grilla:
                        print("grilla no disponible")
                        registrar_log(info["radicado"], info["fecha"], "", "error", "Grilla no disponible")
                        self.stats["error"] += 1
                        continue

            # Reposicionar por pagina cacheada (cache recien extraido en esta corrida).
            try:
                pagina_destino = int(num_pagina)
            except Exception:
                pagina_destino = 1
            if pagina_destino < 1:
                pagina_destino = 1

            if pagina_destino < pagina_actual:
                self._navegar_a_pqrsd()
                en_grilla = self._entrar_grilla()
                pagina_actual = 1
                if not en_grilla:
                    print("grilla no disponible")
                    registrar_log(info["radicado"], info["fecha"], "", "error", "Grilla no disponible")
                    self.stats["error"] += 1
                    continue

            while pagina_actual < pagina_destino:
                if not self._avanzar_pagina():
                    en_grilla = False
                    break
                pagina_actual += 1
            if not en_grilla:
                print("no se pudo posicionar en pagina")
                registrar_log(info["radicado"], info["fecha"], "", "error", f"Pagina {pagina_destino} no alcanzada")
                self.stats["error"] += 1
                continue

            # Verificar presencia del radicado en la pagina actual.
            doc_id = self._extraer_document_id(info)
            if not self._buscar_radicado_visible(rad, doc_id):
                print("no localizado en grilla")
                registrar_log(info["radicado"], info["fecha"], "", "error", "Radicado no localizado en grilla")
                self.stats["error"] += 1
                en_grilla = True
                continue

            ok = self._descargar_radicado_en_grilla(info)
            if ok:
                self.descargados.add(rad)

            # Intentar volver a la grilla para el siguiente radicado en la misma pagina
            en_grilla = self._volver_a_grilla()

            # Verificar sesion cada 50 descargas
            if i % 50 == 0:
                self._verificar_sesion()

            time.sleep(0.2)

    def _extraer_document_id(self, info):
        enlace = (info or {}).get("enlace", "") or ""
        m = re.search(r"documentid=(\d+)", enlace, re.IGNORECASE)
        return m.group(1) if m else None

    def _buscar_radicado_visible(self, radicado=None, document_id=None):
        try:
            if radicado:
                elems = self.driver.find_elements(
                    By.XPATH,
                    f"//div[contains(@class,'kenlace_saia') and normalize-space(text())='{radicado}']"
                )
                if elems:
                    return elems
            if document_id:
                elems = self.driver.find_elements(
                    By.CSS_SELECTOR,
                    f"div.kenlace_saia[enlace*='documentId={document_id}']"
                )
                if elems:
                    return elems
            return []
        except Exception:
            return []

    def _avanzar_pagina(self):
        try:
            next_li = self.driver.find_element(By.CSS_SELECTOR, "li.page-item.page-next")
            if "disabled" in (next_li.get_attribute("class") or ""):
                return False
            link = next_li.find_element(By.CSS_SELECTOR, "a.page-link")
            self.driver.execute_script("arguments[0].click();", link)
            time.sleep(0.35)
            self._esperar_radicados(timeout=1)
            return True
        except Exception:
            return False

    def _retroceder_pagina(self):
        try:
            prev_li = self.driver.find_element(By.CSS_SELECTOR, "li.page-item.page-pre")
            if "disabled" in (prev_li.get_attribute("class") or ""):
                return False
            link = prev_li.find_element(By.CSS_SELECTOR, "a.page-link")
            self.driver.execute_script("arguments[0].click();", link)
            time.sleep(1)
            self._esperar_radicados(timeout=2)
            return True
        except Exception:
            return False

    def _ir_a_primera_pagina(self, max_pasos=400):
        """Retrocede hasta la primera pagina del paginador."""
        for _ in range(max_pasos):
            try:
                prev_li = self.driver.find_element(By.CSS_SELECTOR, "li.page-item.page-pre")
                if "disabled" in (prev_li.get_attribute("class") or ""):
                    return True
            except Exception:
                return False
            if not self._retroceder_pagina():
                return False
        return False

    def _ir_a_pagina_por_click(self, num_pagina):
        """Va a una pagina absoluta usando prev/next."""
        try:
            objetivo = int(num_pagina)
        except Exception:
            objetivo = 1
        if objetivo < 1:
            objetivo = 1
        if not self._ir_a_primera_pagina():
            return False
        for _ in range(objetivo - 1):
            if not self._avanzar_pagina():
                return False
        return True

    def _ubicar_radicado_hacia_adelante(self, radicado, document_id=None, saltos_max=8):
        """Busca radicado en la pagina actual y en paginas siguientes."""
        if self._buscar_radicado_visible(radicado, document_id):
            return True
        for _ in range(saltos_max):
            if not self._avanzar_pagina():
                break
            if self._buscar_radicado_visible(radicado, document_id):
                return True
        return False

    def _ubicar_radicado_en_grilla(self, radicado, pagina_hint=None, document_id=None):
        """Busqueda rapida hacia adelante para evitar bloqueos largos."""
        return self._ubicar_radicado_hacia_adelante(radicado, document_id=document_id, saltos_max=8)

    def _volver_a_grilla(self):
        """Intenta volver a la grilla removiendo el visor. Retorna True si tiene exito."""
        try:
            # Ir a default > workspace
            self.driver.switch_to.default_content()
            ws = self.wait.until(EC.presence_of_element_located(
                (By.CSS_SELECTOR, "iframe[name='workspace']")))
            self.driver.switch_to.frame(ws)

            # Remover iframes del visor (acordeon/documento)
            self.driver.execute_script("""
                var iframes = document.querySelectorAll('iframe');
                for (var i = iframes.length - 1; i >= 0; i--) {
                    var src = (iframes[i].src || '').toLowerCase();
                    if (src.indexOf('acordeon') !== -1 || src.indexOf('documento/index') !== -1) {
                        iframes[i].parentNode.removeChild(iframes[i]);
                    }
                }
                // Remover paneles kaiten extras
                var panels = document.querySelectorAll('.k-panel');
                for (var i = panels.length - 1; i > 0; i--) {
                    panels[i].parentNode.removeChild(panels[i]);
                }
            """)
            time.sleep(1)

            # Buscar la grilla
            if self._buscar_iframe_radicados():
                try:
                    return self._esperar_radicados(timeout=5)
                except Exception:
                    return False

            return False
        except Exception:
            return False

    def _ir_a_pagina(self, num_pagina):
        """Navega a una pagina absoluta usando prev/next."""
        return self._ir_a_pagina_por_click(num_pagina)

    def _resumen_error(self, exc, max_len=180):
        texto = str(exc).replace("\r", "")
        lineas = [ln.strip() for ln in texto.split("\n") if ln.strip()]
        detalle = ""
        for ln in lineas:
            if ln.lower() not in {"message:", "stacktrace:"}:
                detalle = ln
                break
        if not detalle:
            detalle = lineas[0] if lineas else repr(exc)
        return f"{type(exc).__name__}: {detalle}"[:max_len]

    def _descargar_radicado_en_grilla(self, info):
        """Click radicado en grilla > visor > PDF > descarga > volver."""
        radicado = info["radicado"]
        fecha = info["fecha"]
        anio = info["anio"]
        document_id = self._extraer_document_id(info)

        try:
            # 1. Click en radicado
            elem = None
            try:
                elem = WebDriverWait(self.driver, 6).until(EC.presence_of_element_located((
                    By.XPATH,
                    f"//div[contains(@class,'kenlace_saia') and normalize-space(text())='{radicado}']"
                )))
            except TimeoutException:
                if document_id:
                    elem = WebDriverWait(self.driver, 4).until(EC.presence_of_element_located((
                        By.CSS_SELECTOR,
                        f"div.kenlace_saia[enlace*='documentId={document_id}']"
                    )))
            if elem is None:
                raise TimeoutException(f"No se encontro elemento para radicado {radicado}")
            self.driver.execute_script("arguments[0].click();", elem)
            time.sleep(5)

            # 2. Navegar al visor: default > workspace > iframe acordeon
            self.driver.switch_to.default_content()
            ws = self.wait.until(EC.presence_of_element_located(
                (By.CSS_SELECTOR, "iframe[name='workspace']")))
            self.driver.switch_to.frame(ws)
            time.sleep(2)

            # Buscar iframe del visor (acordeon/documento)
            visor_found = False
            for ifr in self.driver.find_elements(By.TAG_NAME, "iframe"):
                src = (ifr.get_attribute("src") or "").lower()
                if "acordeon" in src or "documento/index" in src:
                    self.driver.switch_to.frame(ifr)
                    visor_found = True
                    break

            if not visor_found:
                # Buscar en sub-iframes (kaiten panels)
                for ifr in self.driver.find_elements(By.TAG_NAME, "iframe"):
                    src_outer = (ifr.get_attribute("src") or "").lower()
                    if "grilla" in src_outer:
                        continue
                    try:
                        self.driver.switch_to.frame(ifr)
                        for sifr in self.driver.find_elements(By.TAG_NAME, "iframe"):
                            src_inner = (sifr.get_attribute("src") or "").lower()
                            if "acordeon" in src_inner or "documento" in src_inner:
                                self.driver.switch_to.frame(sifr)
                                visor_found = True
                                break
                        if visor_found:
                            break
                        self.driver.switch_to.parent_frame()
                    except Exception:
                        try:
                            self.driver.switch_to.parent_frame()
                        except Exception:
                            pass

            if not visor_found:
                print("visor no encontrado")
                registrar_log(radicado, fecha, "", "error", "Visor no encontrado")
                self.stats["error"] += 1
                return False

            time.sleep(3)

            # 3. Buscar URL PDF en sub-iframes
            pdf_url = self._buscar_pdf_recursivo()

            if not pdf_url:
                print("PDF no encontrado")
                registrar_log(radicado, fecha, "", "error", "PDF URL no encontrada")
                self.stats["error"] += 1
                return False

            # 4. Descargar via urllib
            nombre = self._descargar_pdf(pdf_url, radicado, anio)
            if nombre:
                print(f"OK: {nombre}")
                registrar_log(radicado, fecha, nombre, "ok")
                self.stats["ok"] += 1
                return True
            else:
                print("descarga fallida")
                registrar_log(radicado, fecha, "", "error", "Descarga fallida")
                self.stats["error"] += 1
                return False

        except Exception as e:
            err_msg = self._resumen_error(e)
            print(f"ERROR: {err_msg}")
            registrar_log(radicado, fecha, "", "error", err_msg)
            self.stats["error"] += 1
            return False

    def _buscar_pdf_recursivo(self, prof=0):
        """Busca URL de PDF recursivamente en iframes."""
        if prof > 4:
            return None

        for ifr in self.driver.find_elements(By.TAG_NAME, "iframe"):
            src = ifr.get_attribute("src") or ""
            if ".pdf" in src.lower():
                return src

        for el in self.driver.find_elements(By.XPATH, "//*[contains(@src,'.pdf') or contains(@href,'.pdf')]"):
            url = el.get_attribute("src") or el.get_attribute("href") or ""
            if ".pdf" in url.lower():
                return url

        for ifr in self.driver.find_elements(By.TAG_NAME, "iframe"):
            try:
                self.driver.switch_to.frame(ifr)
                time.sleep(1)
                result = self._buscar_pdf_recursivo(prof + 1)
                if result:
                    return result
                self.driver.switch_to.parent_frame()
            except Exception:
                try:
                    self.driver.switch_to.parent_frame()
                except Exception:
                    pass

        return None

    def _descargar_pdf(self, url, radicado, anio):
        if anio in config.YEARS_TO_PROCESS:
            d = os.path.join(config.DOWNLOAD_DIR, anio)
        else:
            d = os.path.join(config.DOWNLOAD_DIR, "otros")
            os.makedirs(d, exist_ok=True)
        nombre = f"PQRSD_{radicado}.pdf"
        dest = os.path.join(d, nombre)
        if os.path.exists(dest):
            return nombre  # Ya existe
        try:
            req = urllib.request.Request(url)
            req.add_header("Cookie", self.cookie_str)
            req.add_header("User-Agent", self.user_agent)
            with urllib.request.urlopen(req, timeout=30) as r:
                with open(dest, "wb") as f:
                    f.write(r.read())
            if os.path.getsize(dest) < 100:
                os.remove(dest)
                return None
            return nombre
        except Exception as e:
            if os.path.exists(dest):
                os.remove(dest)
            return None

    def _verificar_sesion(self):
        try:
            self.driver.switch_to.default_content()
            if "login" in self.driver.current_url.lower():
                print("\n  Sesion expirada. Re-login...")
                self.login()
        except Exception:
            pass

    def run(self):
        inicio = time.time()
        print("=" * 60)
        print("SCRAPER DE PQRSD - SAIA")
        print("=" * 60)

        try:
            ok_previos, agotados = cargar_descargados()
            self.descargados = set(ok_previos) | set(agotados)
            print(f"Previamente descargados: {len(ok_previos)}")
            if agotados:
                print(f"Omitidos por reintentos agotados (>= {config.RETRY_COUNT}): {len(agotados)}")

            self.iniciar_driver()
            self.login()

            # FASE 1: Extraer radicados (o cargar del cache)
            cache_file = os.path.join(config.BASE_DIR, "radicados_cache.json")
            if os.path.exists(cache_file):
                with open(cache_file, "r", encoding="utf-8") as f:
                    radicados = json.load(f)
                print(f"\nRadicados cargados del cache: {len(radicados)}")
                # Asignar pagina si no tiene (compatibilidad)
                for i, r in enumerate(radicados):
                    if "pagina" not in r:
                        r["pagina"] = (i // 20) + 1
            else:
                self._navegar_a_pqrsd()
                if not self._entrar_grilla():
                    print("No se pudo entrar a la grilla (intento 1). Reintentando...")
                    self._navegar_a_pqrsd()
                    if not self._entrar_grilla():
                        raise RuntimeError("No se pudo entrar a la grilla de PQRSD")
                radicados = self.extraer_todos_radicados()
                if radicados:
                    with open(cache_file, "w", encoding="utf-8") as f:
                        json.dump(radicados, f, ensure_ascii=False)
                    print(f"Cache guardado en {cache_file}")

            if not radicados:
                print("No se encontraron radicados.")
                return

            # FASE 2: Descargar recorriendo la grilla
            self.descargar_todos(radicados)

        except KeyboardInterrupt:
            print("\nInterrumpido.")
        except Exception as e:
            print(f"\nError fatal: {e}")
            import traceback
            traceback.print_exc()
        finally:
            dur = time.time() - inicio
            print("\n" + "=" * 60)
            print("RESUMEN")
            print(f"  OK:       {self.stats['ok']}")
            print(f"  Errores:  {self.stats['error']}")
            print(f"  Omitidos: {self.stats['omitidos']}")
            print(f"  Tiempo:   {dur:.0f}s ({dur/60:.1f} min)")
            print("=" * 60)
            if self.driver:
                self.driver.quit()
                print("Navegador cerrado.")


if __name__ == "__main__":
    SAIAScraper().run()
