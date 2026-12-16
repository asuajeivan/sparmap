# tests/test_variantes.py — python -m unittest tests.test_variantes
# No usa red: Odoo se simula.

import unittest
from unittest.mock import patch

from agent.odoo import herramientas as h

AZUL = {"id": 1, "name": "CABLE 12 AWG ", "display_name": "[THW-2/12AZ] CABLE 12 AWG  (Azul)",
        "default_code": "THW-2/12AZ", "list_price": 1.2, "qty_available": 9, "categ_id": [3, "CABLES"]}
ROJO = {**AZUL, "id": 2, "display_name": "[THW-2/12RO] CABLE 12 AWG  (Rojo)", "default_code": "THW-2/12RO"}


class OdooFalso:
    def esta_disponible(self):
        return True

    def llamar(self, modelo, metodo, args, kwargs=None):
        if modelo != "product.product":
            return []
        if metodo == "read":
            return [p for p in (AZUL, ROJO) if p["id"] in args[0]]
        return [AZUL, ROJO]


class TestVariantes(unittest.TestCase):
    def setUp(self):
        for p in (patch.object(h, "_odoo", OdooFalso()), patch.object(h, "_crear_presupuesto_venta")):
            p.start()
            self.addCleanup(p.stop)

    def test_nombre(self):
        self.assertEqual(h._nombre_con_variante(AZUL), "CABLE 12 AWG (Azul)")
        self.assertEqual(h._nombre_con_variante({"name": "X", "display_name": "[NO] X", "default_code": False}), "[NO] X")
        self.assertEqual(h._nombre_con_variante({"name": "X"}), "X")

    def test_busqueda_y_catalogo_distinguen_color(self):
        esperado = ["CABLE 12 AWG (Azul)", "CABLE 12 AWG (Rojo)"]
        self.assertEqual([p["nombre"] for p in h.buscar_producto("cable 12")["datos"]], esperado)
        catalogo = h.obtener_catalogo()["datos"]
        self.assertEqual([p["nombre"] for ps in catalogo.values() for p in ps], esperado)

    def test_cotizacion_incluye_color(self):
        with patch("agent.pdf_generator.generar_cotizacion_pdf", return_value="x.pdf") as pdf:
            h.generar_cotizacion([{"nombre": "cable", "product_id": 2, "cantidad": 20}])
        self.assertEqual(pdf.call_args.kwargs["productos"][0]["nombre"], "CABLE 12 AWG (Rojo)")


if __name__ == "__main__":
    unittest.main()
