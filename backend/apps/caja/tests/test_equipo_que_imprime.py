"""
Cobros desde el equipo equivocado (13/12/2026).

Desde el 10/12 hubo PCs que cobraban contra la notebook espejo en vez del
servidor: el cobro "salía" pero el ticket avisaba que no encontraba la
impresora, y la venta se borraba en el sync siguiente. Lo que se prueba:

  · con NODO_ROL=notebook, el backend rechaza cobros, pedidos y stock con un
    mensaje que dice qué pasa — y deja leer y editar el catálogo;
  · el aviso de impresión dice en qué equipo se intentó imprimir;
  · en Windows, un win32print que no carga es un error, no un "simulado".
"""
import sys
from unittest import mock

from django.test import SimpleTestCase, TestCase, override_settings
from rest_framework.test import APIClient

from apps.caja import printer
from apps.facturacion.tests.factories import crear_usuario

NOTEBOOK = {'rol': 'notebook', 'nombre': 'NOTEBOOK-DUENIA', 'red_wifi': 'OGA PORA'}
SERVIDOR = {'rol': 'servidor', 'nombre': 'OGAPORA', 'red_wifi': 'OGA PORA'}


class NotebookSoloLecturaTests(TestCase):
    databases = {'default', 'sync'}

    def setUp(self):
        self.api = APIClient()
        self.api.force_authenticate(crear_usuario('admin_nb', rol='admin'))

    @override_settings(NODO=NOTEBOOK)
    def test_en_la_notebook_no_se_cobra(self):
        r = self.api.post('/api/v1/caja/pagos/', {'pedido_id': 1}, format='json')
        self.assertEqual(r.status_code, 403)
        self.assertIn('notebook espejo', r.json()['error'])
        self.assertIn('NOTEBOOK-DUENIA', r.json()['error'])

    @override_settings(NODO=NOTEBOOK)
    def test_en_la_notebook_no_se_toca_stock_ni_pedidos(self):
        for url in ('/api/v1/inventario/ajustes/', '/api/v1/ventas/pedidos/',
                    '/api/v1/caja/sesiones/'):
            self.assertEqual(self.api.post(url, {}, format='json').status_code, 403, url)

    @override_settings(NODO=NOTEBOOK)
    def test_en_la_notebook_se_puede_leer(self):
        self.assertEqual(self.api.get('/api/v1/caja/impresora/estado/').status_code, 200)
        self.assertEqual(self.api.get('/api/v1/inventario/stock/').status_code, 200)

    @override_settings(NODO=NOTEBOOK)
    def test_en_la_notebook_el_catalogo_sigue_editable(self):
        # El catálogo es lo único que la notebook empuja al servidor.
        r = self.api.post('/api/v1/productos/categorias/', {'nombre': 'Prueba NB'}, format='json')
        self.assertNotEqual(r.status_code, 403)

    @override_settings(NODO=SERVIDOR)
    def test_en_el_servidor_no_bloquea(self):
        r = self.api.post('/api/v1/inventario/ajustes/', {}, format='json')
        self.assertEqual(r.status_code, 400)   # validación normal, no el bloqueo

    @override_settings(NODO=NOTEBOOK)
    def test_el_estado_de_impresora_dice_que_equipo_responde(self):
        datos = self.api.get('/api/v1/caja/impresora/estado/').json()
        self.assertEqual(datos['equipo'], 'NOTEBOOK-DUENIA')
        self.assertEqual(datos['rol_equipo'], 'notebook')


class ErrorDeImpresionTests(SimpleTestCase):

    @override_settings(NODO=NOTEBOOK)
    def test_el_error_nombra_el_equipo(self):
        # Sin impresora configurada (así corren los tests): falla, y dice dónde.
        resultado = printer.WindowsPrinter().imprimir(b'x')
        self.assertFalse(resultado['ok'])
        self.assertIn('NOTEBOOK-DUENIA', resultado['error'])
        self.assertEqual(resultado['equipo'], 'NOTEBOOK-DUENIA')

    def test_en_windows_un_win32print_bloqueado_no_se_da_por_impreso(self):
        impresora = printer.WindowsPrinter()
        impresora.nombre, impresora.puerto = 'FTX FTXP-80W', ''
        with mock.patch.object(sys, 'platform', 'win32'), \
                mock.patch.dict(sys.modules, {'win32print': None}):
            resultado = impresora._por_cola_windows(b'x')
        self.assertFalse(resultado['ok'])
        self.assertIn('win32print', resultado['error'])

    def test_fuera_de_windows_sigue_simulando(self):
        impresora = printer.WindowsPrinter()
        impresora.nombre, impresora.puerto = 'FTX FTXP-80W', ''
        with mock.patch.object(sys, 'platform', 'linux'), \
                mock.patch.dict(sys.modules, {'win32print': None}):
            resultado = impresora._por_cola_windows(b'x')
        self.assertTrue(resultado['ok'])
        self.assertEqual(resultado['metodo'], 'simulado')

    def test_impresora_no_encontrada_en_castellano(self):
        error = OSError(1801, 'OpenPrinter', 'El nombre de la impresora no es válido.')
        error.winerror = 1801
        with mock.patch.dict(sys.modules, {'win32print': None}):
            mensaje = printer._mensaje_win32(error, r'\\CAJA\TERMICA80')
        self.assertIn('No se encontró la impresora', mensaje)
        self.assertIn('TERMICA80', mensaje)
