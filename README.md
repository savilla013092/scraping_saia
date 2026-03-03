# Scraper PQRSD - SAIA

Automatiza la descarga masiva de PDFs PQRSD desde SAIA:
https://saia-serviciudad.netsaia.com/

## Estructura del proyecto

```text
scrapping/
|-- chain_after_current.py
|-- config.py
|-- extract_cache_for_years.py
|-- fast_api_downloader.py
|-- full_download_supervisor.py
|-- scraper.py
|-- requirements.txt
|-- README.md
|-- .gitignore
|-- log_descargas.csv
|-- radicados_cache.json
|-- radicados_cache_2024_2023.json
|-- Descargas/
|   |-- 2026/
|   |-- 2025/
|   |-- 2024/
|   `-- 2023/
|-- logs/
|-- archives/
`-- venv/
```

Nota: en Windows, `descargas` y `Descargas` resuelven al mismo directorio.

## Requisitos

- Windows + PowerShell
- Python 3.10+
- Google Chrome
- Credenciales activas de SAIA

## Instalacion rapida

1. Crear entorno virtual:

```powershell
& 'C:\Users\SVR\AppData\Local\Programs\Python\Python310\python.exe' -m venv venv
```

2. Activar entorno:

```powershell
.\venv\Scripts\Activate.ps1
```

3. Instalar dependencias:

```powershell
python -m pip install --upgrade pip setuptools wheel
pip install -r requirements.txt
```

4. Crear `.env` desde plantilla:

```powershell
Copy-Item .env.example .env
```

5. Verificar:

```powershell
python -c "import selenium, webdriver_manager, pandas; print('deps ok')"
```

## Configuracion

No colocar credenciales en codigo. Configurar en `.env`:

```env
SAIA_USERNAME=tu_usuario
SAIA_PASSWORD=tu_password
```

Opcionales (por `.env` o variables de entorno):

- `YEARS_TO_PROCESS`
- `HEADLESS`, `TIMEOUT`, `RETRY_COUNT`
- `DOWNLOAD_DIR`, `LOG_FILE`

`config.py` ya carga `.env` automaticamente. `.env` esta ignorado por Git.

## Flujo recomendado (2 fases)

1. Fase 1 - extraer cache de anios objetivo:

```powershell
python extract_cache_for_years.py --years 2024,2023 --output-cache radicados_cache_2024_2023.json
```

2. Fase 2 - descargar por API con supervisor:

```powershell
$env:CACHE_FILE_OVERRIDE='radicados_cache_2024_2023.json'
$env:YEARS_TO_PROCESS_OVERRIDE='2024,2023'
python full_download_supervisor.py
```

3. Encadenado automatico (esperar fase actual y luego seguir con otra):

```powershell
python chain_after_current.py --wait-years 2025,2026 --next-years 2024,2023
```

## Reanudacion y control de estado

- `log_descargas.csv` evita repetir radicados `estado=ok`.
- `radicados_cache*.json` evita re-extraer grilla completa en cada corrida.
- `full_download_supervisor.py` reintenta ciclos hasta `pending=0`.

Comandos utiles:

```powershell
# Pendientes para 2024/2023
$env:CACHE_FILE_OVERRIDE='radicados_cache_2024_2023.json'
$env:YEARS_TO_PROCESS_OVERRIDE='2024,2023'
python -c "from fast_api_downloader import build_targets; print(len(build_targets(log_missing_docid=False, verbose=False)))"
```

```powershell
# Conteo de PDFs por anio
Get-ChildItem .\Descargas\2026 -Filter *.pdf | Measure-Object
Get-ChildItem .\Descargas\2025 -Filter *.pdf | Measure-Object
Get-ChildItem .\Descargas\2024 -Filter *.pdf | Measure-Object
Get-ChildItem .\Descargas\2023 -Filter *.pdf | Measure-Object
```

## Buenas practicas del repo

- Codigo fuente en la raiz.
- Salidas de ejecucion separadas:
  - `Descargas/` para PDFs
  - `logs/` para logs de corrida
  - `archives/` para respaldos/debug legacy
- Artefactos generados ignorados en `.gitignore`.

## Troubleshooting

- Error de credenciales faltantes: verificar `SAIA_USERNAME` y `SAIA_PASSWORD` en `.env`.
- Chrome no abre: validar instalacion de Chrome.
- Login falla: revisar credenciales.
- Muchos errores seguidos: validar red y disponibilidad de SAIA.
- Si la extraccion queda vacia: reintentar fase 1 con mas paginas o sin limite.
