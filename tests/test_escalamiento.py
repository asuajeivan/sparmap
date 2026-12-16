# tests/test_escalamiento.py — python -m unittest tests.test_escalamiento
# No usa red: el aviso al vendedor se simula.

import os
import unittest
from unittest.mock import AsyncMock, patch

os.environ.setdefault("WHATSAPP_PROVIDER", "whapi")
os.environ.setdefault("ANTHROPIC_API_KEY", "test")

from fastapi.testclient import TestClient

from agent import escalamiento as esc
from agent.main import app

OK = {"exito": True, "datos": {"asesor_asignado": "+58 412-0000000"}}
FALLO = {"exito": False, "error": "x"}
VACIO = {"exito": True, "datos": []}
HALLADO = {"exito": True, "datos": [{"id": 1}]}


class TestSeguimiento(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        esc._ultimo_aviso.clear()

    async def cerrar(self, texto, eventos=(), aviso=OK):
        s = esc.SeguimientoTurno("100", "contactor 12A")
        for e in eventos:
            s.registrar(*e)
        with patch.object(esc, "notificar_equipo_ventas", AsyncMock(return_value=aviso)) as m:
            return await s.cerrar(texto), m.await_count

    async def test_promesa_sin_aviso_avisa(self):
        for t in ("Ya le pasé tu consulta a nuestro equipo", "Nuestro equipo te va a contactar",
                  "En breve se comunican contigo!", "Un asesor ya fue notificado",
                  "El asesor se pondrá en contacto contigo"):
            self.assertEqual(await self.cerrar(t), (t, 1), t)

    async def test_busqueda_sin_resultados_avisa(self):
        for r in (VACIO, FALLO):
            texto, n = await self.cerrar("No lo tenemos.", [("buscar_producto", r)])
            self.assertEqual(n, 1)
            self.assertIn("+58 412-0000000", texto)

    async def test_no_avisa_de_mas(self):
        pago = "Una vez realizado el pago nos pondremos en contacto contigo para coordinar la entrega."
        self.assertEqual(await self.cerrar(pago), (pago, 0))
        self.assertEqual(await self.cerrar("Hay cable.", [("buscar_producto", VACIO), ("buscar_producto", HALLADO)]),
                         ("Hay cable.", 0))
        t = "Ya le pase tu consulta"
        self.assertEqual(await self.cerrar(t, [("notificar_equipo_ventas", OK)]), (t, 0))

    async def test_no_repite_promesa_reciente(self):
        esc._ultimo_aviso["100"] = (esc.time.time(), "999")
        self.assertEqual((await self.cerrar("El asesor te va a escribir."))[1], 0)

    async def test_respuesta_incompleta_se_completa(self):
        texto, _ = await self.cerrar("En que mas te ayudo?", [("notificar_equipo_ventas", OK, "No hay. Ya le pase tu consulta.")])
        self.assertEqual(texto, "No hay. Ya le pase tu consulta.\n\nEn que mas te ayudo?")
        texto, _ = await self.cerrar("En que mas te ayudo?", [("notificar_equipo_ventas", OK)])
        self.assertIn("+58 412-0000000", texto)

    async def test_aviso_fallido_no_promete(self):
        texto, _ = await self.cerrar("Ya le pase tu consulta", aviso=FALLO)
        self.assertFalse(esc.promete_aviso(texto))
        self.assertIn("412-0399694", texto)


class TestReporteProtegido(unittest.TestCase):
    RUTAS = [("GET", "/reporte-diario"), ("POST", "/reporte-diario/enviar/1"), ("GET", "/output/REPORTE-20261216.pdf")]

    def test_acceso(self):
        c = TestClient(app)
        for metodo, ruta in self.RUTAS:
            with patch.dict(os.environ, {"REPORTE_CLAVE": ""}):
                self.assertEqual(c.request(metodo, ruta).status_code, 503)
            with patch.dict(os.environ, {"REPORTE_CLAVE": "clave-123"}):
                self.assertEqual(c.request(metodo, ruta).status_code, 401)
                self.assertEqual(c.request(metodo, ruta, auth=("x", "mala")).status_code, 401)
                self.assertNotIn(c.request(metodo, ruta, auth=("x", "clave-123".encode())).status_code, (401, 503))
        self.assertEqual(c.get("/output/COT-1.pdf").status_code, 404)


if __name__ == "__main__":
    unittest.main()
