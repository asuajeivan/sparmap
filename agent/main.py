# agent/main.py — Servidor FastAPI + Webhook de WhatsApp
# Generado por AgentKit

"""
Servidor principal del agente de WhatsApp.
Funciona con cualquier proveedor (Twilio, Meta) gracias a la capa de providers.
"""

import os
import asyncio
import logging
import secrets
from collections import OrderedDict
from contextlib import asynccontextmanager
from fastapi import Depends, FastAPI, Request, HTTPException
from fastapi.responses import PlainTextResponse, FileResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from dotenv import load_dotenv
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from agent.memory import inicializar_db, guardar_mensaje, obtener_historial
from agent.providers import obtener_proveedor
from agent.respuestas_rapidas import intentar_respuesta_rapida, respuesta_contacto
from agent.escalamiento import NOMBRE_AGENTE, PRESENTACION, notificar_equipo_ventas
from agent.transcripcion import transcribir_audio
from agent.vacaciones import agregar_aviso

# Seleccionar el cerebro según AI_PROVIDER y ODOO_ENABLED
ODOO_ENABLED = os.getenv("ODOO_ENABLED", "false").lower() == "true"
AI_PROVIDER = os.getenv("AI_PROVIDER", "anthropic").lower()

if ODOO_ENABLED:
    if AI_PROVIDER == "gemini":
        from agent.brain_gemini import generar_respuesta
    else:
        from agent.brain_odoo import generar_respuesta
else:
    from agent.brain import generar_respuesta

load_dotenv()

# Configuración de logging según entorno
ENVIRONMENT = os.getenv("ENVIRONMENT", "development")
log_level = logging.DEBUG if ENVIRONMENT == "development" else logging.INFO
logging.basicConfig(level=log_level)
logger = logging.getLogger("agentkit")

# Proveedor de WhatsApp (se configura en .env con WHATSAPP_PROVIDER)
proveedor = obtener_proveedor()
PORT = int(os.getenv("PORT", 8000))

# Número de WhatsApp del dueño/admin para recibir el reporte diario
REPORTE_TELEFONO = os.getenv("REPORTE_TELEFONO", "")

scheduler = AsyncIOScheduler()


async def _enviar_reporte_diario_programado():
    """Tarea programada: genera y envía el reporte diario por WhatsApp."""
    if not ODOO_ENABLED or not REPORTE_TELEFONO:
        return
    try:
        from agent.odoo.herramientas import obtener_datos_reporte_diario
        from agent.pdf_generator import generar_reporte_diario_pdf

        resultado = obtener_datos_reporte_diario()
        if not resultado.get("exito"):
            logger.error(f"Reporte diario programado falló: {resultado.get('error')}")
            return

        ruta_pdf = generar_reporte_diario_pdf(resultado["datos"])
        await proveedor.enviar_documento(
            REPORTE_TELEFONO, ruta_pdf,
            caption="Reporte Diario — SPARMAP, C.A.",
        )
        logger.info(f"Reporte diario enviado a {REPORTE_TELEFONO}")
    except Exception as e:
        logger.error(f"Error en reporte diario programado: {e}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Inicializa la base de datos y conexiones al arrancar el servidor."""
    await inicializar_db()
    logger.info("Base de datos inicializada")
    logger.info(f"Servidor AgentKit corriendo en puerto {PORT}")
    logger.info(f"Proveedor de WhatsApp: {proveedor.__class__.__name__}")
    logger.info(f"Proveedor de IA: {AI_PROVIDER}")

    # Inicializar integración Odoo si está activada
    if ODOO_ENABLED:
        from agent.odoo.conector import ConectorOdoo
        from agent.odoo.herramientas import inicializar as inicializar_odoo
        conector = ConectorOdoo()
        if conector.conectar():
            inicializar_odoo(conector)
            logger.info("Integración Odoo activa")
        else:
            logger.warning("Integración Odoo configurada pero no pudo conectar — revisar credenciales")

    # Programar reporte diario a las 7:00 PM hora Venezuela (UTC-4)
    if ODOO_ENABLED and REPORTE_TELEFONO:
        scheduler.add_job(
            _enviar_reporte_diario_programado,
            CronTrigger(hour=19, minute=0, timezone="America/Caracas"),
            id="reporte_diario",
            replace_existing=True,
        )
        scheduler.start()
        logger.info(f"Reporte diario programado a las 7:00 PM VET → {REPORTE_TELEFONO}")

    yield

    scheduler.shutdown(wait=False)


app = FastAPI(
    title="AgentKit — WhatsApp AI Agent",
    version="1.0.0",
    lifespan=lifespan
)


@app.get("/")
async def health_check():
    """Endpoint de salud para Railway/monitoreo."""
    return {"status": "ok", "service": "agentkit"}


_basic = HTTPBasic(auto_error=False)


def _exigir_clave_reporte(credenciales: HTTPBasicCredentials | None = Depends(_basic)):
    """
    Protege los datos financieros. El navegador pide usuario y clave: el usuario
    puede ser cualquiera, la clave es REPORTE_CLAVE. Sin REPORTE_CLAVE, queda cerrado.
    """
    clave = os.getenv("REPORTE_CLAVE", "")
    if not clave:
        raise HTTPException(status_code=503, detail="Reportes deshabilitados: falta REPORTE_CLAVE")
    if not credenciales or not secrets.compare_digest(credenciales.password.encode(), clave.encode()):
        raise HTTPException(
            status_code=401, detail="Clave incorrecta", headers={"WWW-Authenticate": "Basic"}
        )


@app.get("/output/{filename}")
async def servir_output(filename: str, credenciales: HTTPBasicCredentials | None = Depends(_basic)):
    """Sirve PDFs de la carpeta output. Solo las cotizaciones (COT-) son publicas."""
    from pathlib import Path
    if not filename.startswith("COT-"):
        _exigir_clave_reporte(credenciales)
    filepath = Path(__file__).parent.parent / "output" / filename
    if not filepath.exists() or not filepath.is_file():
        raise HTTPException(status_code=404, detail="Archivo no encontrado")
    return FileResponse(str(filepath), media_type="application/pdf", filename=filename)


@app.get("/webhook")
async def webhook_verificacion(request: Request):
    """Verificación GET del webhook (requerido por Meta Cloud API, no-op para otros)."""
    resultado = await proveedor.validar_webhook(request)
    if resultado is not None:
        return PlainTextResponse(str(resultado))
    return {"status": "ok"}


# IDs de mensajes ya procesados (evita responder dos veces si el proveedor reintenta)
_MENSAJES_VISTOS: OrderedDict[str, None] = OrderedDict()
_MAX_VISTOS = 2000
# Tareas en curso (referencia fuerte para que el GC no las cancele)
_TAREAS: set[asyncio.Task] = set()
# Un candado por cliente: sus mensajes se responden en orden, no en paralelo
_CANDADOS: dict[str, asyncio.Lock] = {}


def _ya_procesado(mensaje_id: str) -> bool:
    """Marca el mensaje como visto. Retorna True si ya se habia recibido antes."""
    if not mensaje_id:
        return False
    if mensaje_id in _MENSAJES_VISTOS:
        return True
    _MENSAJES_VISTOS[mensaje_id] = None
    if len(_MENSAJES_VISTOS) > _MAX_VISTOS:
        _MENSAJES_VISTOS.popitem(last=False)
    return False


async def _procesar_mensaje(msg):
    """Procesa los mensajes de un mismo cliente de uno en uno."""
    candado = _CANDADOS.setdefault(msg.telefono, asyncio.Lock())
    async with candado:
        await _responder(msg)


async def _responder(msg):
    """Transcribe (si es audio), genera la respuesta y la envia. Nunca lanza excepciones."""
    try:
        # Si es audio, transcribir antes de procesar
        if msg.audio_id and not msg.texto:
            audio_bytes = None
            if hasattr(proveedor, "descargar_media"):
                audio_bytes = await proveedor.descargar_media(msg.audio_id)
            if audio_bytes:
                msg.texto = await transcribir_audio(audio_bytes)
                if msg.texto:
                    logger.info(f"Audio transcrito de {msg.telefono}: {msg.texto}")
                else:
                    await proveedor.enviar_mensaje(
                        msg.telefono,
                        "No pude entender el audio. ¿Podrías escribirme tu consulta por texto?"
                    )
                    return
            else:
                await proveedor.enviar_mensaje(
                    msg.telefono,
                    "No pude procesar el audio. ¿Podrías escribirme tu consulta por texto?"
                )
                return

        if not msg.texto:
            return

        logger.info(f"Mensaje de {msg.telefono}: {msg.texto}")

        historial = await obtener_historial(msg.telefono)

        # Intentar respuesta rapida (sin API) para ahorrar creditos
        respuesta = intentar_respuesta_rapida(msg.texto, historial)
        if respuesta:
            logger.info(f"Respuesta rapida (sin API) a {msg.telefono}")
            # El cliente pidio un vendedor → avisar al equipo, no solo dar los numeros
            if respuesta == respuesta_contacto():
                await notificar_equipo_ventas(
                    msg.telefono, msg.texto, "pide hablar con un vendedor"
                )
        else:
            respuesta = await generar_respuesta(msg.texto, historial, telefono=msg.telefono)

        # Primer contacto: el cliente siempre debe saber que habla con un agente virtual
        if not historial:
            if isinstance(respuesta, dict):
                if NOMBRE_AGENTE not in respuesta.get("texto", ""):
                    respuesta["texto"] = f"{PRESENTACION}\n\n{respuesta.get('texto', '')}"
            elif NOMBRE_AGENTE not in respuesta:
                respuesta = f"{PRESENTACION}\n\n{respuesta}"

        texto = respuesta.get("texto", "") if isinstance(respuesta, dict) else respuesta
        pdf_path = respuesta.get("pdf_path") if isinstance(respuesta, dict) else None
        texto = agregar_aviso(texto, historial, con_pdf=bool(pdf_path))

        await guardar_mensaje(msg.telefono, "user", msg.texto)
        await guardar_mensaje(msg.telefono, "assistant", texto)

        # Enviar texto primero, luego el PDF (si existe)
        if not await proveedor.enviar_mensaje(msg.telefono, texto):
            logger.error(f"No se pudo enviar la respuesta a {msg.telefono}")
        if pdf_path:
            enviado = await proveedor.enviar_documento(
                msg.telefono, pdf_path,
                caption="Cotización SPARMAP, C.A.",
            )
            if not enviado:
                logger.error(f"No se pudo enviar el PDF {pdf_path} a {msg.telefono}")
        logger.info(f"Respuesta{' + PDF' if pdf_path else ''} a {msg.telefono}: {texto}")

    except Exception as e:
        logger.exception(f"Error procesando mensaje de {msg.telefono}: {type(e).__name__} {e}")


@app.post("/webhook")
async def webhook_handler(request: Request):
    """
    Recibe mensajes de WhatsApp via el proveedor configurado.
    Responde 200 de inmediato y procesa cada mensaje en segundo plano, para que
    el proveedor no corte por timeout ni reintente mientras Claude/Odoo trabajan.
    """
    try:
        mensajes = await proveedor.parsear_webhook(request)
    except Exception as e:
        logger.exception(f"Error parseando webhook: {type(e).__name__} {e}")
        return {"status": "ignored"}

    for msg in mensajes:
        if msg.es_propio or (not msg.texto and not msg.audio_id):
            continue
        if _ya_procesado(msg.mensaje_id):
            logger.info(f"Mensaje duplicado ignorado: {msg.mensaje_id}")
            continue
        tarea = asyncio.create_task(_procesar_mensaje(msg))
        _TAREAS.add(tarea)
        tarea.add_done_callback(_TAREAS.discard)

    return {"status": "ok"}


@app.get("/reporte-diario", dependencies=[Depends(_exigir_clave_reporte)])
async def reporte_diario():
    """
    Genera el reporte diario del negocio en PDF.
    Consulta Odoo para: ventas, cuentas por cobrar/pagar, stock bajo,
    top productos, proveedores activos.
    """
    if not ODOO_ENABLED:
        raise HTTPException(status_code=400, detail="Odoo no esta habilitado")

    try:
        from agent.odoo.herramientas import obtener_datos_reporte_diario
        from agent.pdf_generator import generar_reporte_diario_pdf

        resultado = obtener_datos_reporte_diario()
        if not resultado.get("exito"):
            raise HTTPException(status_code=500, detail=resultado.get("error", "Error consultando Odoo"))

        ruta_pdf = generar_reporte_diario_pdf(resultado["datos"])
        return FileResponse(
            ruta_pdf,
            media_type="application/pdf",
            filename=os.path.basename(ruta_pdf),
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error generando reporte diario: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/reporte-diario/enviar/{telefono}", dependencies=[Depends(_exigir_clave_reporte)])
async def enviar_reporte_diario(telefono: str):
    """Genera el reporte diario y lo envia por WhatsApp al numero indicado."""
    if not ODOO_ENABLED:
        raise HTTPException(status_code=400, detail="Odoo no esta habilitado")

    try:
        from agent.odoo.herramientas import obtener_datos_reporte_diario
        from agent.pdf_generator import generar_reporte_diario_pdf

        resultado = obtener_datos_reporte_diario()
        if not resultado.get("exito"):
            raise HTTPException(status_code=500, detail=resultado.get("error", "Error consultando Odoo"))

        ruta_pdf = generar_reporte_diario_pdf(resultado["datos"])

        enviado = await proveedor.enviar_documento(
            telefono, ruta_pdf,
            caption="Reporte Diario — SPARMAP, C.A.",
        )
        return {"status": "ok" if enviado else "error", "pdf": os.path.basename(ruta_pdf)}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error enviando reporte diario: {e}")
        raise HTTPException(status_code=500, detail=str(e))
