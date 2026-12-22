# tests/test_vacaciones.py — python -m unittest tests.test_vacaciones

import os
import unittest
from datetime import date
from unittest.mock import AsyncMock, patch

os.environ.setdefault("WHATSAPP_PROVIDER", "whapi")
os.environ.setdefault("ANTHROPIC_API_KEY", "test")

from agent import main, vacaciones as v
from agent.brain_odoo import _cargar_system_prompt
from agent.escalamiento import promete_aviso
from agent.providers.base import MensajeEntrante
from agent.respuestas_rapidas import intentar_respuesta_rapida as rapida

REGRESO = date(2027, 1, 11)
FECHA = "lunes 11 de enero"


class TestVacaciones(unittest.IsolatedAsyncioTestCase):
    def en(self, hoy, regreso=REGRESO):
        for p in (patch.object(v, "_hoy", return_value=hoy), patch.object(v, "_regreso", return_value=regreso)):
            p.start()
            self.addCleanup(p.stop)

    def test_config_valida(self):
        with self.assertNoLogs("agentkit", "ERROR"):
            v._regreso()

    def test_durante(self):
        self.en(date(2027, 1, 10))
        for m in ("hola", "horario", "estan de vacaciones?", "cuando regresan", "donde quedan", "quiero un asesor", "asesor"):
            r = rapida(m, [])
            if r is not None:
                self.assertIn(FECHA, r, m)
                self.assertNotIn("en breve", r, m)
        self.assertTrue(promete_aviso(rapida("asesor", [])))
        self.assertIn(FECHA, _cargar_system_prompt())

    def test_se_apaga_al_regresar(self):
        self.en(REGRESO)
        self.assertEqual(v.aviso(), "")
        self.assertNotIn("vacaciones", rapida("hola", []))
        self.assertIn("en breve", rapida("asesor", []))
        self.assertIn("VACACIONES TERMINADAS", _cargar_system_prompt())

    def test_sin_fecha(self):
        self.en(date(2026, 12, 22), None)
        self.assertEqual(v.agregar_aviso("Hay cable.", []), "Hay cable.")
        self.assertEqual(v.instruccion_prompt(), "")

    def test_aviso_no_se_repite_salvo_asesores_o_pdf(self):
        self.en(date(2026, 12, 22))
        previo = [{"role": "assistant", "content": v.aviso()}]
        self.assertIn(FECHA, v.agregar_aviso("Hay cable.", []))
        self.assertEqual(v.agregar_aviso("Hay cable.", previo), "Hay cable.")
        self.assertIn(FECHA, v.agregar_aviso("Llama al +58 412-0399694", previo))
        self.assertIn(FECHA, v.agregar_aviso("Listo", previo, con_pdf=True))

    async def test_mensaje_completo(self):
        self.en(date(2026, 12, 22))
        for texto, ia, avisos in (("tienen cable 12?", "Hay cable.", 0), ("asesor", "", 1)):
            with patch.object(main, "proveedor", AsyncMock()) as prov, \
                 patch.object(main, "obtener_historial", AsyncMock(return_value=[])), \
                 patch.object(main, "guardar_mensaje", AsyncMock()), \
                 patch.object(main, "generar_respuesta", AsyncMock(return_value=ia)), \
                 patch.object(main, "notificar_equipo_ventas", AsyncMock()) as notificar:
                await main._responder(MensajeEntrante(telefono="1", texto=texto, mensaje_id="x", es_propio=False))
            self.assertIn(FECHA, prov.enviar_mensaje.await_args.args[1])
            self.assertEqual(notificar.await_count, avisos)


if __name__ == "__main__":
    unittest.main()
