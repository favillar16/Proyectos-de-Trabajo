"""
Número de ticket con pedidos de cuatro cifras o más.

`Pago.numero_ticket` se arma como 'T-<AAAAMMDDhhmmss>-<pedido_id>': 17
caracteres fijos más el id del pedido. La columna era varchar(20), así que
desde el pedido 1000 el número no entraba y PostgreSQL rechazaba el INSERT
("value too long for type character varying(20)") — todos los cobros
fallaban. SQLite no controla el largo de un varchar, por eso ningún test lo
veía: este hay que correrlo también contra PostgreSQL.
"""
from decimal import Decimal

from django.db import connection
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.caja.models import Pago
from apps.facturacion.tests.factories import (
    SIFEN_APAGADO, crear_pedido, crear_sesion, crear_usuario, crear_variante)
from apps.ventas.models import NotaPedido


TOTAL = Decimal('150000')


@override_settings(SIFEN=SIFEN_APAGADO)
class NumeroTicketLargoTests(TestCase):
    databases = {'default', 'sync'}

    def setUp(self):
        self.cajero = crear_usuario(username='cajero_ticket')
        self.variante = crear_variante(nombre='Producto ticket', precio=TOTAL)
        self.variante.stock.cantidad = Decimal('10')
        self.variante.stock.save(update_fields=['cantidad'])
        self.sesion = crear_sesion(self.cajero)
        self.client = APIClient()
        self.client.force_authenticate(self.cajero)

    def test_el_campo_admite_cualquier_id_de_pedido(self):
        largo = Pago._meta.get_field('numero_ticket').max_length
        # 'T-' + 14 dígitos de fecha + '-' + id de hasta 10 dígitos (int32)
        self.assertGreaterEqual(largo, len('T-20261209101500-') + 10)

    def test_cobra_un_pedido_con_id_de_cuatro_cifras(self):
        if connection.vendor == 'postgresql':
            with connection.cursor() as c:
                c.execute("SELECT setval(pg_get_serial_sequence(%s, 'id'), 1233)",
                          [NotaPedido._meta.db_table])
        pedido = crear_pedido(self.cajero, [(self.variante, 1, TOTAL)])
        pedido.recalcular_totales()
        if connection.vendor != 'postgresql':
            NotaPedido.objects.filter(pk=pedido.pk).update(id=1234)
            pedido = NotaPedido.objects.get(pk=1234)

        resp = self.client.post('/api/v1/caja/pagos/', {
            'pedido_id': pedido.id, 'medio_pago': 'efectivo',
            'monto_recibido': int(TOTAL),
        }, format='json')

        self.assertEqual(resp.status_code, 201, getattr(resp, 'data', resp))
        pago = Pago.objects.get(pedido=pedido)
        self.assertTrue(pago.numero_ticket.endswith(f'-{pedido.id}'))
