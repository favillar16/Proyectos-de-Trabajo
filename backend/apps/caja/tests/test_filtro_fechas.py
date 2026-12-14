"""
Filtro "desde / hasta" en los cobros de caja y en la ventana de Pedidos
(config/filtro_fechas.py).

Lo que importa probar además de "filtra": que el día se corta en la hora de
Asunción y no en UTC (un cobro de las 23:30 del 13 está en la base como del
14), que las dos puntas son inclusive, y que una fecha mal escrita es un
error y no una lista sin filtrar.
"""
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.caja.models import Pago, SesionCaja
from apps.facturacion.tests import factories as f
from apps.ventas.models import NotaPedido

ASU = ZoneInfo('America/Asuncion')


def _en(anio, mes, dia, hora, minuto=0):
    return datetime(anio, mes, dia, hora, minuto, tzinfo=ASU)


@override_settings(SIFEN=f.SIFEN_APAGADO)
class FiltroFechasCobrosTests(TestCase):
    databases = {'default', 'sync'}

    def setUp(self):
        self.cajero = f.crear_usuario()
        variante = f.crear_variante(precio=Decimal('100000'))
        # Turno cerrado con cobros de tres días distintos.
        sesion = f.crear_sesion(self.cajero)
        self.pagos = {}
        for clave, momento in {
            'dia12':        _en(2026, 12, 12, 10),
            'dia13_noche':  _en(2026, 12, 13, 23, 30),   # 02:30 UTC del 14
            'dia14':        _en(2026, 12, 14, 9),
        }.items():
            pedido = f.crear_pedido(self.cajero, [(variante, 1, '100000')])
            pago = f.crear_pago(pedido, sesion, self.cajero, '100000')
            Pago.objects.filter(pk=pago.pk).update(fecha=momento)
            self.pagos[clave] = pago.id
        sesion.estado = SesionCaja.ESTADO_CERRADA
        sesion.save(update_fields=['estado'])
        self.sesion = sesion

        self.client = APIClient()
        self.client.force_authenticate(self.cajero)

    def _ids(self, **params):
        resp = self.client.get('/api/v1/caja/pagos/lista/', params)
        self.assertEqual(resp.status_code, 200, resp.data)
        return sorted(p['id'] for p in resp.data['results'])

    def test_sin_fechas_no_cambia_nada(self):
        self.assertEqual(self._ids(historico='1'), sorted(self.pagos.values()))

    def test_un_solo_dia_en_hora_de_asuncion(self):
        """El cobro de las 23:30 del 13 es del 13, aunque en UTC sea del 14."""
        self.assertEqual(self._ids(historico='1', desde='2026-12-13', hasta='2026-12-13'),
                         [self.pagos['dia13_noche']])
        self.assertEqual(self._ids(historico='1', desde='2026-12-14', hasta='2026-12-14'),
                         [self.pagos['dia14']])

    def test_las_puntas_son_inclusive(self):
        self.assertEqual(
            self._ids(historico='1', desde='2026-12-12', hasta='2026-12-13'),
            sorted([self.pagos['dia12'], self.pagos['dia13_noche']]))

    def test_solo_desde_o_solo_hasta(self):
        self.assertEqual(self._ids(historico='1', desde='2026-12-13'),
                         sorted([self.pagos['dia13_noche'], self.pagos['dia14']]))
        self.assertEqual(self._ids(historico='1', hasta='2026-12-12'),
                         [self.pagos['dia12']])

    def test_tambien_filtra_dentro_de_un_turno(self):
        self.assertEqual(self._ids(sesion=self.sesion.id, desde='2026-12-14'),
                         [self.pagos['dia14']])

    def test_se_combina_con_el_buscador(self):
        numero = Pago.objects.get(pk=self.pagos['dia12']).numero_ticket
        self.assertEqual(self._ids(historico='1', q=numero, desde='2026-12-13'), [])
        self.assertEqual(self._ids(historico='1', q=numero, hasta='2026-12-12'),
                         [self.pagos['dia12']])

    def test_fecha_mal_escrita_es_un_error(self):
        resp = self.client.get('/api/v1/caja/pagos/lista/',
                               {'historico': '1', 'desde': '13/12/2026'})
        self.assertEqual(resp.status_code, 400)
        self.assertIn('desde', resp.data['error'])

    def test_desde_posterior_a_hasta_es_un_error(self):
        resp = self.client.get('/api/v1/caja/pagos/lista/', {
            'historico': '1', 'desde': '2026-12-14', 'hasta': '2026-12-12'})
        self.assertEqual(resp.status_code, 400)


@override_settings(SIFEN=f.SIFEN_APAGADO)
class FiltroFechasPedidosTests(TestCase):
    databases = {'default', 'sync'}

    def setUp(self):
        self.admin = f.crear_usuario(username='duenha', rol='admin')
        variante = f.crear_variante(precio=Decimal('100000'))
        self.pedidos = {}
        for clave, momento in {
            'dia12':       _en(2026, 12, 12, 10),
            'dia13_noche': _en(2026, 12, 13, 23, 30),
            'dia14':       _en(2026, 12, 14, 9),
        }.items():
            pedido = f.crear_pedido(self.admin, [(variante, 1, '100000')])
            NotaPedido.objects.filter(pk=pedido.pk).update(fecha_creacion=momento)
            self.pedidos[clave] = pedido.id

        self.client = APIClient()
        self.client.force_authenticate(self.admin)

    def _ids(self, **params):
        resp = self.client.get('/api/v1/ventas/pedidos/', params)
        self.assertEqual(resp.status_code, 200, resp.data)
        return sorted(p['id'] for p in resp.data['results'])

    def test_sin_fechas_no_cambia_nada(self):
        self.assertEqual(self._ids(), sorted(self.pedidos.values()))

    def test_un_solo_dia_en_hora_de_asuncion(self):
        self.assertEqual(self._ids(desde='2026-12-13', hasta='2026-12-13'),
                         [self.pedidos['dia13_noche']])

    def test_rango_inclusive(self):
        self.assertEqual(self._ids(desde='2026-12-13', hasta='2026-12-14'),
                         sorted([self.pedidos['dia13_noche'], self.pedidos['dia14']]))

    def test_se_combina_con_el_buscador(self):
        numero = NotaPedido.objects.get(pk=self.pedidos['dia14']).numero
        self.assertEqual(self._ids(buscar=numero, hasta='2026-12-13'), [])
        self.assertEqual(self._ids(buscar=numero, desde='2026-12-14'),
                         [self.pedidos['dia14']])

    def test_fecha_mal_escrita_es_un_error(self):
        resp = self.client.get('/api/v1/ventas/pedidos/', {'hasta': 'ayer'})
        self.assertEqual(resp.status_code, 400)
        self.assertIn('hasta', resp.data['error'])
