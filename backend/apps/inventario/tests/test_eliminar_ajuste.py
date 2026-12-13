"""
Eliminar un movimiento de stock cargado a mano por error (13/12/2026).

El movimiento no se borra —es el historial de auditoría—: se deshace su
efecto con un contramovimiento y sale del registro de ajustes. Lo que hay que
garantizar es que el stock quede como si nunca se hubiera cargado, que lo que
pasó después se respete, y que nada que no sea un ajuste manual se pueda
eliminar por acá.
"""
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from apps.inventario.models import MovimientoStock, Stock
from apps.inventario.views import REF_ELIMINACION
from apps.productos.tests.factories import (crear_producto, crear_usuario,
                                            crear_variante)
from apps.usuarios.models import Usuario


class EliminarAjusteTests(TestCase):
    databases = {'default', 'sync'}

    def setUp(self):
        self.admin = crear_usuario('admin_elimina', rol=Usuario.ROL_ADMIN)
        self.api = APIClient()
        self.api.force_authenticate(self.admin)
        self.variante = crear_variante(producto=crear_producto(nombre='Piso 60x60'))
        self.stock = Stock.objects.get(variante=self.variante)
        self.stock.registrar_movimiento(MovimientoStock.TIPO_ENTRADA, Decimal('100'), self.admin)

    def _cargar(self, tipo, cantidad, motivo='Carga'):
        r = self.api.post(reverse('stock-ajuste'), {
            'variante_id': self.variante.id, 'tipo': tipo,
            'cantidad': cantidad, 'observaciones': motivo,
        }, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        return r.data['movimiento']['id']

    def _eliminar(self, mov_id):
        return self.api.delete(reverse('stock-ajuste-eliminar', args=[mov_id]))

    def _cantidad(self):
        self.stock.refresh_from_db()
        return self.stock.cantidad

    def test_eliminar_una_entrada_la_descuenta(self):
        mov = self._cargar('entrada', '30', 'Entrada duplicada')
        self.assertEqual(self._cantidad(), Decimal('130'))
        r = self._eliminar(mov)
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(self._cantidad(), Decimal('100'))
        # El original sigue en la base, con su contramovimiento apuntándolo.
        self.assertTrue(MovimientoStock.objects.filter(pk=mov).exists())
        self.assertTrue(MovimientoStock.objects.filter(
            referencia_tipo=REF_ELIMINACION, referencia_id=mov).exists())

    def test_eliminar_una_salida_la_devuelve(self):
        mov = self._cargar('salida', '12', 'Rotura que no era')
        self.assertEqual(self._cantidad(), Decimal('88'))
        self.assertEqual(self._eliminar(mov).status_code, 200)
        self.assertEqual(self._cantidad(), Decimal('100'))

    def test_eliminar_un_ajuste_deshace_su_diferencia_y_respeta_lo_posterior(self):
        mov = self._cargar('ajuste', '80', 'Conteo mal hecho')      # 100 → 80
        self._cargar('entrada', '5', 'Reposición')                   # 80 → 85
        self.assertEqual(self._eliminar(mov).status_code, 200)
        # Se devuelven los 20 que había quitado; la reposición se mantiene.
        self.assertEqual(self._cantidad(), Decimal('105'))

    def test_eliminar_una_devolucion_manual(self):
        mov = self._cargar('devolucion', '2.5')
        self.assertEqual(self._eliminar(mov).status_code, 200)
        self.assertEqual(self._cantidad(), Decimal('100'))

    def test_un_ajuste_que_no_cambio_nada_igual_sale_del_registro(self):
        mov = self._cargar('ajuste', '100', 'Conteo igual')
        self.assertEqual(self._eliminar(mov).status_code, 200)
        self.assertEqual(self._cantidad(), Decimal('100'))
        registro = self.api.get(reverse('stock-ajuste'))
        self.assertNotIn(mov, [m['id'] for m in registro.data['results']])

    def test_sale_del_registro_y_del_reporte(self):
        queda = self._cargar('entrada', '10', 'Buena')
        se_va = self._cargar('entrada', '10', 'Duplicada')
        self._eliminar(se_va)
        registro = self.api.get(reverse('stock-ajuste'))
        ids = [m['id'] for m in registro.data['results']]
        self.assertEqual(ids, [queda])
        self.assertEqual(registro.data['count'], 1)

    def test_no_se_elimina_dos_veces(self):
        mov = self._cargar('entrada', '30')
        self.assertEqual(self._eliminar(mov).status_code, 200)
        r = self._eliminar(mov)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self._cantidad(), Decimal('100'))

    def test_no_se_elimina_lo_que_ya_se_reservo(self):
        mov = self._cargar('entrada', '30')                          # 130
        self.stock.refresh_from_db()
        self.stock.registrar_movimiento(MovimientoStock.TIPO_RESERVA, Decimal('110'), self.admin)
        r = self._eliminar(mov)
        self.assertEqual(r.status_code, 400)
        self.assertIn('reservó', r.data['error'])
        self.assertEqual(self._cantidad(), Decimal('130'))

    def test_un_movimiento_de_un_documento_no_se_elimina(self):
        self.stock.registrar_movimiento(
            MovimientoStock.TIPO_SALIDA, Decimal('3'), self.admin,
            referencia_tipo='venta', referencia_id=1)
        mov = MovimientoStock.objects.filter(referencia_tipo='venta').latest('id')
        r = self._eliminar(mov.id)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self._cantidad(), Decimal('97'))

    def test_el_vendedor_no_puede(self):
        mov = self._cargar('entrada', '30')
        vendedor = crear_usuario('vend_elimina', rol=Usuario.ROL_VENDEDOR)
        api = APIClient()
        api.force_authenticate(vendedor)
        r = api.delete(reverse('stock-ajuste-eliminar', args=[mov]))
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self._cantidad(), Decimal('130'))

    def test_el_historial_lo_marca_y_ventas_no_lo_cuenta(self):
        mov = self._cargar('entrada', '30')
        self._eliminar(mov)
        historial = self.api.get(reverse('stock-movimientos'),
                                 {'variante_id': self.variante.id}).data['results']
        original = next(m for m in historial if m['id'] == mov)
        self.assertTrue(original['eliminado'])
        self.assertFalse(original['eliminable'])
        self.assertTrue(any(m['es_eliminacion'] for m in historial))
        # El contramovimiento es una "salida" de stock pero no una venta.
        ventas = self.api.get(reverse('stock-movimientos'),
                              {'variante_id': self.variante.id, 'tipo': 'salida'}).data
        self.assertEqual(ventas['count'], 0)
