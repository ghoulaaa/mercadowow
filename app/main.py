"""Servidor web local (FastAPI). Es la alternativa a Netlify para usar la página en tu PC.

Escucha solo en 127.0.0.1, así que no pide contraseña. Los datos viven en Supabase.
"""

from __future__ import annotations

import logging
import mimetypes
import re
from contextlib import asynccontextmanager
from logging.handlers import RotatingFileHandler
from pathlib import Path

import httpx
import psycopg
from psycopg.types.json import Jsonb
from fastapi import Body, FastAPI, Query, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app import __version__
from app import db, fuentes
from app.config import Settings, load_settings

STATIC_DIR = Path(__file__).resolve().parent / "static"
# Windows a veces registra .js como text/plain y el navegador rechaza los módulos.
mimetypes.add_type("text/javascript", ".js")
IDS_RE = re.compile(r"\d{1,9}(?:,\d{1,9}){0,299}")
log = logging.getLogger("mercado")
SIN_CACHE = {"Cache-Control": "no-store"}
SIN_CONEXION = {"error": "No se pudo conectar con Supabase"}


def setup_logging(log_dir: Path) -> None:
    log_dir.mkdir(parents=True, exist_ok=True)
    if any(isinstance(h, RotatingFileHandler) for h in log.handlers):
        return
    handler = RotatingFileHandler(
        log_dir / "app.log", maxBytes=1_000_000, backupCount=5, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)


def build_status(settings: Settings, estado: dict | None, pendientes: list[str],
                 mercados: list[dict] | None = None) -> dict:
    """Respuesta pública del panel. Nunca incluye credenciales."""
    base_de_datos = {"proveedor": "Supabase", "proyecto": settings.project_ref,
                     "migraciones_pendientes": pendientes}
    if estado is None:
        return {
            "app_version": __version__,
            "mercado": {"clave": settings.market, "nombre": settings.market_label},
            "actualizacion": {"configurada": False},
            "registro": [],
            "mercados": [],
            "mercado_principal": settings.market,
            "base_de_datos": base_de_datos,
        }
    return {**estado, "app_version": __version__, "mercados": mercados or [],
            "mercado_principal": settings.market, "base_de_datos": base_de_datos}


def _error_validacion(exc: Exception) -> JSONResponse | None:
    """Los `raise exception` de las funciones SQL son errores de validación: se muestran tal cual."""
    if isinstance(exc, psycopg.errors.RaiseException):
        return JSONResponse(status_code=422, content={"error": exc.diag.message_primary})
    return None


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        setup_logging(settings.log_dir)
        log.info("Inicio: mercado=%s proyecto=%s", settings.market, settings.project_ref)
        yield
        log.info("Apagado")

    app = FastAPI(title="Mercado WoW Forever", version=__version__, lifespan=lifespan)
    app.state.settings = settings

    @app.get("/api/estado")
    def estado(mercado: str | None = Query(default=None, max_length=100)):
        clave = mercado or settings.market
        try:
            with db.connect(settings.database_url) as conn:
                pendientes = db.pending_migrations(conn)
                datos = mercados = None
                if not pendientes:
                    # Sin mercado pedido: el principal guardado en la base de datos (TSM desde 0020).
                    if not mercado:
                        clave = db.main_market(conn) or clave
                    datos = db.market_status(conn, clave)
                    mercados = db.list_markets(conn)
        except Exception as exc:  # sin conexión: el panel lo muestra en vez de romperse
            log.warning("No se pudo leer el estado: %s", exc)
            return JSONResponse(status_code=503, headers=SIN_CACHE,
                                content={**SIN_CONEXION, "detalle": type(exc).__name__})
        if not pendientes and datos is None:
            return JSONResponse(status_code=404, content={"error": f"Mercado {clave} no registrado"})
        return JSONResponse(build_status(settings, datos, pendientes, mercados), headers=SIN_CACHE)

    @app.post("/api/actualizar")
    def actualizar(cuerpo: dict | None = Body(default=None)):
        mercado = (cuerpo or {}).get("mercado") or settings.market
        if not isinstance(mercado, str) or len(mercado) > 100:
            return JSONResponse(status_code=400, content={"error": "Mercado no válido"})
        try:
            with db.connect(settings.database_url) as conn:
                r = db.request_update(conn, mercado)
        except Exception as exc:
            log.warning("Fallo al pedir actualización: %s", exc)
            return JSONResponse(status_code=503, content=SIN_CONEXION)
        if not r.get("ok"):
            mensajes = {
                "en_curso": "Ya hay una actualización en curso.",
                "espera": f"Hubo un intento reciente de actualización. Espera {r.get('segundos', 0)} s antes de volver a pedirla.",
                "mercado_sin_fuente": "Este mercado no tiene descarga automática.",
            }
            espera = r.get("motivo") == "espera"
            return JSONResponse(status_code=429 if espera else 409,
                                content={**r, "mensaje": mensajes.get(r.get("motivo"), "No disponible")},
                                headers={"Retry-After": str(max(1, int(r.get("segundos") or 1)))} if espera else None)
        log.info("Actualización manual solicitada")
        return JSONResponse(status_code=202, content={"ok": True, "mensaje": "Actualización solicitada."})

    @app.post("/api/importar")
    def importar(cuerpo: dict = Body(...)):
        if not isinstance(cuerpo.get("mercado"), str) or not isinstance(cuerpo.get("hora_dato"), str) \
                or not isinstance(cuerpo.get("filas"), list):
            return JSONResponse(status_code=400, content={"error": "Faltan mercado, hora_dato o filas"})
        try:
            with db.connect(settings.database_url) as conn:
                r = db.import_prices(conn, cuerpo["mercado"], cuerpo["hora_dato"], cuerpo["filas"],
                                     str(cuerpo.get("nombre_archivo") or "sin nombre"))
        except Exception as exc:
            if (resp := _error_validacion(exc)) is not None:
                return resp
            log.warning("Fallo al importar: %s", exc)
            return JSONResponse(status_code=503, content=SIN_CONEXION)
        log.info("Importación CSV: %s", r)
        return r

    @app.get("/api/precios")
    def precios(mercado: str | None = Query(default=None, max_length=100)):
        clave = mercado or settings.market
        try:
            with db.connect(settings.database_url) as conn:
                version = db.market_version(conn, clave)
                if version is None:
                    return JSONResponse(status_code=404, content={"error": f"Mercado {clave} no registrado"})
                motor = db.recompute(conn, clave)
                objetos = db.price_table(conn, clave)
                resumen = db.recommendations_summary(conn, clave)
        except Exception as exc:
            log.warning("Fallo al leer precios: %s", exc)
            return JSONResponse(status_code=503, content=SIN_CONEXION)
        return JSONResponse({"mercado": clave, "version": version, "motor": motor, "resumen": resumen,
                             "objetos": objetos}, headers=SIN_CACHE)

    @app.get("/api/explicacion")
    def explicacion(id: int = Query(gt=0), mercado: str | None = Query(default=None, max_length=100)):
        clave = mercado or settings.market
        try:
            with db.connect(settings.database_url) as conn:
                db.recompute(conn, clave)
                r = db.explain(conn, clave, id)
        except Exception as exc:
            if (resp := _error_validacion(exc)) is not None:
                return resp
            log.warning("Fallo al explicar: %s", exc)
            return JSONResponse(status_code=503, content=SIN_CONEXION)
        if r is None:
            return JSONResponse(status_code=404, content={"error": "Objeto sin recomendación en este mercado"})
        return JSONResponse(r, headers=SIN_CACHE)

    @app.get("/api/historial")
    def historial(id: int = Query(gt=0), dias: int = Query(default=30, ge=1, le=60),
                  mercado: str | None = Query(default=None, max_length=100)):
        try:
            with db.connect(settings.database_url) as conn:
                return JSONResponse(db.price_history(conn, mercado or settings.market, id, dias), headers=SIN_CACHE)
        except Exception as exc:
            log.warning("Fallo al leer historial: %s", exc)
            return JSONResponse(status_code=503, content=SIN_CONEXION)

    @app.get("/api/inventario")
    def inventario_leer(mercado: str | None = Query(default=None, max_length=100)):
        clave = mercado or settings.market
        try:
            with db.connect(settings.database_url) as conn:
                db.recompute(conn, clave)
                return JSONResponse(db.inventory(conn, clave), headers=SIN_CACHE)
        except Exception as exc:
            if (resp := _error_validacion(exc)) is not None:
                return resp
            log.warning("Fallo al leer inventario: %s", exc)
            return JSONResponse(status_code=503, content=SIN_CONEXION)

    @app.post("/api/inventario")
    def inventario_cambiar(c: dict = Body(...)):
        def entero(v):
            return isinstance(v, int) and not isinstance(v, bool)

        coste_ok = c.get("coste") is None or entero(c.get("coste"))
        accion = c.get("accion")
        validos = {
            "agregar": entero(c.get("item_id")) and entero(c.get("cantidad")) and coste_ok,
            "editar": entero(c.get("id")) and entero(c.get("cantidad")) and coste_ok,
            "borrar": entero(c.get("id")),
            "importar": isinstance(c.get("filas"), list),
        }
        if not isinstance(c.get("mercado"), str) or accion not in validos:
            return JSONResponse(status_code=400, content={"error": "Falta mercado o la acción es desconocida"})
        if not validos[accion]:
            return JSONResponse(status_code=400, content={"error": "Datos del lote no válidos"})
        try:
            with db.connect(settings.database_url) as conn:
                return db.inventory_action(conn, c)
        except Exception as exc:
            if (resp := _error_validacion(exc)) is not None:
                return resp
            log.warning("Fallo en inventario: %s", exc)
            return JSONResponse(status_code=503, content=SIN_CONEXION)

    @app.get("/api/ventas")
    def ventas_leer(mercado: str | None = Query(default=None, max_length=100)):
        clave = mercado or settings.market
        try:
            with db.connect(settings.database_url) as conn:
                db.recompute(conn, clave)
                return JSONResponse(db.sales(conn, clave), headers=SIN_CACHE)
        except Exception as exc:
            if (resp := _error_validacion(exc)) is not None:
                return resp
            log.warning("Fallo al leer ventas: %s", exc)
            return JSONResponse(status_code=503, content=SIN_CONEXION)

    @app.post("/api/ventas")
    def ventas_cambiar(c: dict = Body(...)):
        def entero(v):
            return isinstance(v, int) and not isinstance(v, bool)

        def opcional(v):
            return v is None or entero(v)

        accion = c.get("accion")
        if not isinstance(c.get("mercado"), str) or accion not in ("registrar", "borrar"):
            return JSONResponse(status_code=400, content={"error": "Falta mercado o la acción es desconocida"})
        ok = (entero(c.get("item_id")) and entero(c.get("cantidad")) and entero(c.get("precio"))
              and isinstance(c.get("vendido_en"), str) and opcional(c.get("comision"))
              and opcional(c.get("deposito")) and opcional(c.get("lote_id"))) if accion == "registrar" \
            else entero(c.get("id"))
        if not ok:
            return JSONResponse(status_code=400, content={"error": "Datos de la venta no válidos"})
        try:
            with db.connect(settings.database_url) as conn:
                return db.sales_action(conn, c)
        except Exception as exc:
            if (resp := _error_validacion(exc)) is not None:
                return resp
            log.warning("Fallo en ventas: %s", exc)
            return JSONResponse(status_code=503, content=SIN_CONEXION)

    def _http_get(url: str):
        return httpx.get(url, timeout=20, headers={"User-Agent": "mercadowow/0.1 (uso personal)"})

    @app.get("/api/historial-fuente")
    def historial_fuente(id: int = Query(gt=0), rango: str = Query(default="7d"),
                         mercado: str | None = Query(default=None, max_length=100),
                         guardado: str | None = Query(default=None, max_length=1)):
        clave = mercado or settings.market
        if rango not in fuentes.RANGOS:
            return JSONResponse(status_code=400, content={"error": f"rango debe ser {', '.join(fuentes.RANGOS)}"})
        try:
            with db.connect(settings.database_url) as conn:
                m = conn.execute("select provider, source_url from markets where key = %s", (clave,)).fetchone()
                if m is None:
                    return JSONResponse(status_code=404, content={"error": f"Mercado {clave} no registrado"})
                if m["provider"] == "ahledger" and guardado != "1":
                    datos = fuentes.historial_ahledger(_http_get, m["source_url"], id, rango)
                else:
                    dias = {"24h": 1, "7d": 7, "30d": 30, "90d": 60}[rango]
                    cant = conn.execute("select coalesce(jsonb_agg(jsonb_build_array((extract(epoch from p.hour) * 1000)::bigint, p.quantity) order by p.hour), '[]'::jsonb) as r from price_hourly p join markets m on m.id = p.market_id where m.key = %s and p.item_id = %s and p.quantity is not null and p.hour > now() - make_interval(days => %s)", (clave, id, dias)).fetchone()["r"]
                    datos = fuentes.historial_propio(db.price_history(conn, clave, id, dias), rango, cant)
        except fuentes.ErrorFuente as exc:
            return JSONResponse(status_code=502, content={"error": str(exc)})
        except Exception as exc:
            log.warning("Fallo al leer historial de la fuente: %s", exc)
            return JSONResponse(status_code=503, content=SIN_CONEXION)
        return JSONResponse(datos, headers={"Cache-Control": "private, max-age=300"})

    @app.get("/api/catalogo")
    def catalogo(q: str = Query(default="", max_length=200), mercado: str | None = Query(default=None, max_length=100)):
        clave, texto = mercado or settings.market, q.strip()[:80]
        if not texto:
            return {"q": texto, "resultados": []}
        try:
            with db.connect(settings.database_url) as conn:
                res = db.search_catalog(conn, clave, texto)
                if texto.isdigit() and len(texto) <= 9 and not any(r["id"] == int(texto) for r in res):
                    if db.add_to_catalog(conn, clave, int(texto), _http_get):
                        res = db.search_catalog(conn, clave, texto)
        except Exception as exc:
            log.warning("Fallo al buscar en el catálogo: %s", exc)
            return JSONResponse(status_code=503, content=SIN_CONEXION)
        return JSONResponse({"q": texto, "resultados": res}, headers=SIN_CACHE)

    @app.get("/api/objeto")
    def objeto(id: int = Query(gt=0), mercado: str | None = Query(default=None, max_length=100)):
        clave = mercado or settings.market
        try:
            with db.connect(settings.database_url) as conn:
                f = db.item_sheet(conn, clave, id)
                if not (f and f.get("en_catalogo")) and db.add_to_catalog(conn, clave, id, _http_get):
                    f = db.item_sheet(conn, clave, id)
        except Exception as exc:
            log.warning("Fallo al leer la ficha: %s", exc)
            return JSONResponse(status_code=503, content=SIN_CONEXION)
        if f is None:
            return JSONResponse(status_code=404, content={"error": "Ese objeto no existe en el catálogo ni en AHledger"})
        return JSONResponse(f, headers=SIN_CACHE)

    @app.get("/api/categorias")
    def categorias(mercado: str | None = Query(default=None, max_length=100)):
        try:
            with db.connect(settings.database_url) as conn:
                return JSONResponse(db.categories(conn, mercado or settings.market), headers=SIN_CACHE)
        except Exception as exc:
            log.warning("Fallo al leer categorías: %s", exc)
            return JSONResponse(status_code=503, content=SIN_CONEXION)

    @app.get("/api/cobertura")
    def cobertura(informe: str | None = Query(default=None, max_length=1)):
        funcion = "informe_catalogo" if informe == "1" else "cobertura_catalogo"
        try:
            with db.connect(settings.database_url) as conn:
                r = conn.execute(f"select {funcion}('forever') as r").fetchone()["r"]
        except Exception as exc:
            log.warning("Fallo al leer la cobertura: %s", exc)
            return JSONResponse(status_code=503, content=SIN_CONEXION)
        return JSONResponse(r, headers=SIN_CACHE)

    @app.post("/api/cobertura")
    def solicitar_catalogo(c: dict = Body(...)):
        ids = c.get("ids")
        if (not isinstance(ids, list) or not 1 <= len(ids) <= 5000
                or not all(isinstance(x, int) and not isinstance(x, bool) and abs(x) < 2**31 for x in ids)):
            return JSONResponse(status_code=400, content={"error": "ids debe ser una lista de 1 a 5000 números enteros"})
        try:
            with db.connect(settings.database_url) as conn, conn.transaction():
                r = conn.execute("select solicitar_catalogo('forever', %s::integer[]) as r", (ids,)).fetchone()["r"]
        except Exception as exc:
            if (resp := _error_validacion(exc)) is not None:
                return resp
            log.warning("Fallo al importar IDs: %s", exc)
            return JSONResponse(status_code=503, content=SIN_CONEXION)
        log.info("IDs pedidos para el catálogo: %s", len(ids))
        return r

    @app.get("/api/perfil-subasta")
    def perfil_subasta_leer():
        try:
            with db.connect(settings.database_url) as conn:
                r = conn.execute("select leer_perfil_subasta() as r").fetchone()["r"]
        except Exception as exc:
            log.warning("Fallo al leer la banda de precios: %s", exc)
            return JSONResponse(status_code=503, content=SIN_CONEXION)
        return JSONResponse(r, headers=SIN_CACHE)

    @app.post("/api/perfil-subasta")
    def perfil_subasta_guardar(c: dict = Body(...)):
        if not isinstance(c.get("ajustes"), dict):
            return JSONResponse(status_code=400, content={"error": "Faltan los ajustes"})
        try:
            with db.connect(settings.database_url) as conn, conn.transaction():
                r = conn.execute("select guardar_perfil_subasta(%s) as r", (Jsonb(c["ajustes"]),)).fetchone()["r"]
        except Exception as exc:
            if (resp := _error_validacion(exc)) is not None:
                return resp
            log.warning("Fallo al guardar la banda de precios: %s", exc)
            return JSONResponse(status_code=503, content=SIN_CONEXION)
        return r

    @app.get("/api/mapa")
    def mapa(request: Request, mercado: str | None = Query(default=None, max_length=100)):
        ambito = request.query_params.get("ambito")
        if ambito not in (None, "materiales", "casa"):
            return JSONResponse(status_code=400, content={"error": "ambito debe ser materiales o casa"})
        claves = (("periodo", "clase", "subclase", "calidad", "solo_ofertas") if ambito == "casa"
                  else ("periodo", "profesion", "familia", "calidad", "solo_ofertas"))
        p = {k: v[:80] for k, v in request.query_params.items() if k in claves and v != ""}
        if p.get("solo_ofertas") not in (None, "true", "false"):
            return JSONResponse(status_code=400, content={"error": "solo_ofertas debe ser true o false"})
        funcion = "mapa_casa" if ambito == "casa" else "mapa_materiales"
        try:
            with db.connect(settings.database_url) as conn:
                r = conn.execute(f"select {funcion}(%s, %s) as r", (mercado or settings.market, Jsonb(p))).fetchone()["r"]
        except Exception as exc:
            if (resp := _error_validacion(exc)) is not None:
                return resp
            log.warning("Fallo al leer el mapa: %s", exc)
            return JSONResponse(status_code=503, content=SIN_CONEXION)
        return JSONResponse(r, headers=SIN_CACHE)

    @app.get("/api/mercado")
    def mercado(request: Request, mercado: str | None = Query(default=None, max_length=100)):
        p = {k: v[:80] for k, v in request.query_params.items()
             if k in db.PARAMS_MERCADO and v != ""}
        for k in ("solo_ofertas", "materiales"):
            if p.get(k) not in (None, "true", "false"):
                return JSONResponse(status_code=400, content={"error": f"{k} debe ser true o false"})
        try:
            with db.connect(settings.database_url) as conn:
                r = db.market_page(conn, mercado or settings.market, p)
        except Exception as exc:
            if (resp := _error_validacion(exc)) is not None:
                return resp
            log.warning("Fallo al leer la página del mercado: %s", exc)
            return JSONResponse(status_code=503, content=SIN_CONEXION)
        return JSONResponse(r, headers=SIN_CACHE)

    @app.get("/api/recetas")
    def recetas(mercado: str | None = Query(default=None, max_length=100),
                profesion: str | None = Query(default=None, max_length=40),
                objeto: int | None = Query(default=None, gt=0),
                base: str = Query(default="mediana", pattern="^(mediana|minimo|tsm)$"),
                fabricacion: str | None = Query(default=None, max_length=5),
                historial: str | None = Query(default=None, max_length=5),
                ids: str | None = Query(default=None, max_length=3000),
                dias: int = Query(default=7)):
        clave = mercado or settings.market
        # Se valida aquí y no con pattern=: el regex con {0,299} supera el límite de tamaño de pydantic-core.
        if ids is not None and not IDS_RE.fullmatch(ids):
            return JSONResponse(status_code=422, content={"error": "ids debe ser de 1 a 300 números separados por comas"})
        if historial is not None and (not ids or dias not in (1, 7, 30, 90)):
            return JSONResponse(status_code=400, content={"error": "historial necesita ids y dias (1, 7, 30 o 90)"})
        try:
            with db.connect(settings.database_url) as conn:
                r = db.recipes(conn, clave, profesion=profesion, objeto=objeto, base=base,
                               fabricacion=fabricacion is not None,
                               historial=[int(x) for x in ids.split(",")] if historial is not None else None,
                               dias=dias)
        except Exception as exc:
            if (resp := _error_validacion(exc)) is not None:
                return resp
            log.warning("Fallo al leer recetas: %s", exc)
            return JSONResponse(status_code=503, content=SIN_CONEXION)
        return JSONResponse(r, headers=SIN_CACHE)

    @app.get("/api/tooltip")
    def tooltip(id: int = Query(gt=0, le=2147483647), mercado: str | None = Query(default=None, max_length=100)):
        try:
            with db.connect(settings.database_url) as conn:
                r = conn.execute("select ficha_blizzard(%s, %s::integer) as r", (mercado or settings.market, id)).fetchone()["r"]
        except Exception as exc:
            log.warning("Fallo al leer la ficha del objeto: %s", exc)
            return JSONResponse(status_code=503, content=SIN_CONEXION)
        return JSONResponse({"ficha": r}, headers=SIN_CACHE)

    @app.get("/api/nombres-es")
    def nombres_es(mercado: str | None = Query(default=None, max_length=100)):
        try:
            with db.connect(settings.database_url) as conn:
                r = conn.execute("select nombres_es(%s) as r", (mercado or settings.market,)).fetchone()["r"]
        except Exception as exc:
            log.warning("Fallo al leer los nombres en español: %s", exc)
            return JSONResponse(status_code=503, content=SIN_CONEXION)
        return JSONResponse(r, headers=SIN_CACHE)

    @app.get("/api/listas")
    def listas_leer(objeto: int | None = Query(default=None, gt=0, le=2147483647)):
        try:
            with db.connect(settings.database_url) as conn:
                r = conn.execute("select listar_listas(%s::integer) as r", (objeto,)).fetchone()["r"]
        except Exception as exc:
            log.warning("Fallo al leer listas: %s", exc)
            return JSONResponse(status_code=503, content=SIN_CONEXION)
        return JSONResponse(r, headers=SIN_CACHE)

    @app.post("/api/listas")
    def listas_gestionar(c: dict = Body(...)):
        if not isinstance(c.get("accion"), str):
            return JSONResponse(status_code=400, content={"error": "Falta accion"})
        try:
            with db.connect(settings.database_url) as conn, conn.transaction():
                r = conn.execute("select gestionar_lista(%s::jsonb) as r", (Jsonb(c),)).fetchone()["r"]
        except Exception as exc:
            if (resp := _error_validacion(exc)) is not None:
                return resp
            log.warning("Fallo al gestionar listas: %s", exc)
            return JSONResponse(status_code=503, content=SIN_CONEXION)
        return r

    # Crafting Sniper: misma lógica que /api/sniper en Vercel (la validación está en SQL).
    @app.get("/api/sniper")
    def sniper_leer(serie: int | None = Query(default=None, gt=0, le=2147483647),
                    horas: int | None = Query(default=None)):
        if horas is not None and horas not in (24, 168, 336, 720):
            return JSONResponse(status_code=400, content={"error": "Parámetros no válidos"})
        try:
            with db.connect(settings.database_url) as conn:
                if serie is not None:
                    r = conn.execute("select sniper_serie_pagina(%s, %s) as r", (serie, horas)).fetchone()["r"]
                else:
                    r = conn.execute("select sniper_estado() as r").fetchone()["r"]
        except Exception as exc:
            log.warning("Fallo al leer el sniper: %s", exc)
            return JSONResponse(status_code=503, content=SIN_CONEXION)
        return JSONResponse(r, headers=SIN_CACHE)

    @app.post("/api/sniper")
    def sniper_gestionar(c: dict = Body(...)):
        if not isinstance(c.get("accion"), str):
            return JSONResponse(status_code=400, content={"error": "Falta accion"})
        envio = c["accion"] in ("prueba", "manual", "analizar")
        try:
            with db.connect(settings.database_url) as conn, conn.transaction():
                sql = "select sniper_solicitar(%s::jsonb) as r" if envio else "select gestionar_sniper(%s::jsonb) as r"
                r = conn.execute(sql, (Jsonb(c),)).fetchone()["r"]
        except Exception as exc:
            if (resp := _error_validacion(exc)) is not None:
                return resp
            log.warning("Fallo al gestionar el sniper: %s", type(exc).__name__)   # sin detalles: podría llevar la URL
            return JSONResponse(status_code=503, content=SIN_CONEXION)
        return JSONResponse(status_code=202, content={"ok": True}) if envio else r

    # Informe diario: misma lógica que /api/informes en Vercel (la validación está en SQL).
    @app.get("/api/informes")
    def informes_leer(id: int | None = Query(default=None, gt=0, le=9007199254740991),
                      png: int | None = Query(default=None, gt=0, le=9007199254740991),
                      pagina: str = Query(default="resumen", pattern="^[a-z]{3,20}$")):
        try:
            with db.connect(settings.database_url) as conn:
                if id is not None:
                    return JSONResponse(conn.execute("select informe_datos(%s) as r", (id,)).fetchone()["r"], headers=SIN_CACHE)
                if png is not None:
                    url = conn.execute("select sniper_url_funcion() as r").fetchone()["r"]
                    token = conn.execute("select sniper_token() as r").fetchone()["r"]
                else:
                    return JSONResponse(conn.execute("select informe_estado() as r").fetchone()["r"], headers=SIN_CACHE)
        except Exception as exc:
            log.warning("Fallo al leer los informes: %s", type(exc).__name__)
            return JSONResponse(status_code=503, content=SIN_CONEXION)
        if not url or not token:
            return JSONResponse(status_code=503, content={"error": "La Edge Function no está configurada"})
        import json as _json
        import urllib.request
        from fastapi import Response
        pedido = urllib.request.Request(url, data=_json.dumps({"tarea": "informe_png", "token": token, "id": png, "pagina": pagina}).encode(),
                                        headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(pedido, timeout=60) as r:
                if not (r.headers.get("content-type") or "").startswith("image/png"):
                    return JSONResponse(status_code=502, content={"error": "No se pudo dibujar la imagen"})
                datos = r.read()
        except Exception:
            return JSONResponse(status_code=502, content={"error": "No se pudo dibujar la imagen"})
        return Response(datos, media_type="image/png", headers={**SIN_CACHE,
                        "Content-Disposition": f'attachment; filename="mercadowow-informe-{png}-{pagina}.png"'})

    @app.post("/api/informes")
    def informes_gestionar(c: dict = Body(...)):
        if not isinstance(c.get("accion"), str):
            return JSONResponse(status_code=400, content={"error": "Falta accion"})
        envio = c["accion"] in ("generar", "enviar", "prueba")
        try:
            with db.connect(settings.database_url) as conn, conn.transaction():
                sql = "select informe_solicitar(%s::jsonb) as r" if envio else "select gestionar_informe(%s::jsonb) as r"
                r = conn.execute(sql, (Jsonb(c),)).fetchone()["r"]
        except Exception as exc:
            if (resp := _error_validacion(exc)) is not None:
                return resp
            log.warning("Fallo al gestionar los informes: %s", type(exc).__name__)
            return JSONResponse(status_code=503, content=SIN_CONEXION)
        return JSONResponse(status_code=202, content={"ok": True}) if envio else r

    @app.get("/api/alertas")
    def alertas_leer(mercado: str | None = Query(default=None, max_length=100),
                     objeto: int | None = Query(default=None, gt=0, le=2147483647)):
        try:
            with db.connect(settings.database_url) as conn:
                r = conn.execute("select leer_alertas(%s, %s::integer) as r", (mercado or settings.market, objeto)).fetchone()["r"]
        except Exception as exc:
            log.warning("Fallo al leer alertas: %s", exc)
            return JSONResponse(status_code=503, content=SIN_CONEXION)
        return JSONResponse(r, headers=SIN_CACHE)

    @app.post("/api/alertas")
    def alertas_gestionar(c: dict = Body(...), mercado: str | None = Query(default=None, max_length=100)):
        if not isinstance(c.get("accion"), str):
            return JSONResponse(status_code=400, content={"error": "Falta accion"})
        try:
            with db.connect(settings.database_url) as conn, conn.transaction():
                r = conn.execute("select gestionar_alerta(%s, %s::jsonb) as r", (mercado or settings.market, Jsonb(c))).fetchone()["r"]
        except Exception as exc:
            if (resp := _error_validacion(exc)) is not None:
                return resp
            log.warning("Fallo al gestionar alertas: %s", exc)
            return JSONResponse(status_code=503, content=SIN_CONEXION)
        return r

    @app.get("/api/compra-npc")
    def compra_npc_leer(mercado: str | None = Query(default=None, max_length=100)):
        try:
            with db.connect(settings.database_url) as conn:
                r = conn.execute("select listar_compra_npc(%s) as r", (mercado or settings.market,)).fetchone()["r"]
        except Exception as exc:
            log.warning("Fallo al leer precios de compra al NPC: %s", exc)
            return JSONResponse(status_code=503, content=SIN_CONEXION)
        return JSONResponse(r, headers=SIN_CACHE)

    @app.post("/api/compra-npc")
    def compra_npc_importar(c: dict = Body(...), mercado: str | None = Query(default=None, max_length=100)):
        if not isinstance(c.get("filas"), list) or not isinstance(c.get("aplicar"), bool):
            return JSONResponse(status_code=400, content={"error": "Faltan filas o aplicar"})
        if len(c["filas"]) > 2000:
            return JSONResponse(status_code=400, content={"error": "Máximo 2000 filas por importación"})
        try:
            with db.connect(settings.database_url) as conn, conn.transaction():
                r = conn.execute("select importar_compra_npc(%s, %s::jsonb, %s) as r",
                                 (mercado or settings.market, Jsonb(c["filas"]), c["aplicar"])).fetchone()["r"]
        except Exception as exc:
            if (resp := _error_validacion(exc)) is not None:
                return resp
            log.warning("Fallo al importar precios de compra al NPC: %s", exc)
            return JSONResponse(status_code=503, content=SIN_CONEXION)
        return r

    @app.get("/api/tasas")
    def tasas_leer():
        try:
            with db.connect(settings.database_url) as conn:
                r = conn.execute("select leer_tasas('forever') as r").fetchone()["r"]
        except Exception as exc:
            log.warning("Fallo al leer tasas: %s", exc)
            return JSONResponse(status_code=503, content=SIN_CONEXION)
        return JSONResponse(r, headers=SIN_CACHE)

    @app.post("/api/tasas")
    def tasas_guardar(c: dict = Body(...)):
        if not (isinstance(c.get("id"), int) and not isinstance(c.get("id"), bool)) or not isinstance(c.get("cambios"), dict):
            return JSONResponse(status_code=400, content={"error": "Faltan id o cambios"})
        try:
            with db.connect(settings.database_url) as conn, conn.transaction():
                r = conn.execute("select guardar_tasa(%s::smallint, %s::jsonb) as r",
                                 (c["id"], Jsonb(c["cambios"]))).fetchone()["r"]
        except Exception as exc:
            if (resp := _error_validacion(exc)) is not None:
                return resp
            log.warning("Fallo al guardar tasa: %s", exc)
            return JSONResponse(status_code=503, content=SIN_CONEXION)
        log.info("Regla de comisión/depósito cambiada: %s", c)
        return r

    @app.get("/api/ajustes")
    def ajustes_leer():
        try:
            with db.connect(settings.database_url) as conn:
                return JSONResponse(db.read_settings(conn), headers=SIN_CACHE)
        except Exception as exc:
            log.warning("Fallo al leer ajustes: %s", exc)
            return JSONResponse(status_code=503, content=SIN_CONEXION)

    @app.post("/api/ajustes")
    def ajustes_guardar(cuerpo: dict = Body(...)):
        try:
            with db.connect(settings.database_url) as conn:
                r = db.save_settings(conn, cuerpo)
        except Exception as exc:
            if (resp := _error_validacion(exc)) is not None:
                return resp
            log.warning("Fallo al guardar ajustes: %s", exc)
            return JSONResponse(status_code=503, content=SIN_CONEXION)
        log.info("Ajustes del motor cambiados: %s", cuerpo)
        return r

    @app.get("/api/version")
    def version(mercado: str | None = Query(default=None, max_length=100)):
        clave = mercado or settings.market
        try:
            with db.connect(settings.database_url) as conn:
                v = db.market_version(conn, clave)
        except Exception as exc:
            log.warning("Fallo al leer versión: %s", exc)
            return JSONResponse(status_code=503, content=SIN_CONEXION)
        if v is None:
            return JSONResponse(status_code=404, content={"error": f"Mercado {clave} no registrado"})
        return JSONResponse(v, headers=SIN_CACHE)

    @app.post("/api/favorito")
    def favorito(cuerpo: dict = Body(...)):
        mercado, item, fav = cuerpo.get("mercado"), cuerpo.get("id"), cuerpo.get("favorito")
        if not isinstance(mercado, str) or not isinstance(fav, bool) \
                or not isinstance(item, int) or isinstance(item, bool):
            return JSONResponse(status_code=400, content={"error": "Faltan mercado, id o favorito"})
        try:
            with db.connect(settings.database_url) as conn:
                return db.set_favorite(conn, mercado, item, fav)
        except Exception as exc:
            if (resp := _error_validacion(exc)) is not None:
                return resp
            log.warning("Fallo al marcar favorito: %s", exc)
            return JSONResponse(status_code=503, content=SIN_CONEXION)

    @app.post("/api/demo")
    def demo(cuerpo: dict | None = Body(default=None)):
        dias = (cuerpo or {}).get("dias", 30)
        if not isinstance(dias, int) or not 1 <= dias <= 60:
            return JSONResponse(status_code=400, content={"error": "dias debe estar entre 1 y 60"})
        try:
            with db.connect(settings.database_url) as conn:
                return db.generate_demo(conn, dias)
        except Exception as exc:
            if (resp := _error_validacion(exc)) is not None:
                return resp
            log.warning("Fallo al generar demo: %s", exc)
            return JSONResponse(status_code=503, content=SIN_CONEXION)

    # La misma carpeta que publica Netlify: index.html, app.js, styles.css…
    # «no-cache» = el navegador revalida cada archivo: tras una actualización nunca mezcla
    # una página nueva con un JavaScript viejo (Netlify ya lo hace así por defecto).
    class EstaticosSinCache(StaticFiles):
        async def get_response(self, path, scope):
            resp = await super().get_response(path, scope)
            resp.headers["Cache-Control"] = "no-cache"
            return resp

    app.mount("/", EstaticosSinCache(directory=STATIC_DIR, html=True), name="static")
    return app
