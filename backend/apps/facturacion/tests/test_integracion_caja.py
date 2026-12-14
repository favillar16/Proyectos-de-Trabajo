"""
Tests de la integración entre caja y facturación electrónica.

Cubren el punto de unión: qué sale impreso, con qué número, y —sobre todo—
que con el SIFEN apagado el comportamiento sea **idéntico** al que el
negocio tiene hoy. Ese último punto es el que permite dejar todo este código
en producción antes de tener certificado y habilitación.
"""
from decimal import Decimal

from django.test import TestCase, override_settings

from apps.caja.printer import FacturaBuilder, TicketBuilder
from apps.caja.views import _datos_ticket
from apps.facturacion import emisor

from . import factories as f


class BaseCaja(TestCase):
    # El catálogo dispara el registro de cambios del sync, que vive en su
    # propia base (ver apps/sync/routers.py). Sin declararla, Django la
    # bloquea y el signal falla en silencio.
    databases = {'default', 'sync'}

    def setUp(self):
        self.cajero = f.crear_usuario()
        self.variante = f.crear_variante(precio=Decimal('110000'))
        self.pedido = f.crear_pedido(self.cajero, [(self.variante, 1, '110000')])
        self.sesion = f.crear_sesion(self.cajero)
        self.pago = f.crear_pago(self.pedido, self.sesion, self.cajero, '110000')

    def datos(self, **kwargs):
        base = dict(tipo_comprobante='factura', cliente_ruc=f.RUC_RECEPTOR,
                    cliente_razon_social='CONSTRUCTORA X SA')
        base.update(kwargs)
        return _datos_ticket(self.pedido, self.pago, self.sesion, **base)


@override_settings(SIFEN=f.SIFEN_APAGADO)
class SifenApagadoTests(BaseCaja):
    """Con el interruptor apagado nada puede cambiar respecto de hoy."""

    def test_no_se_emite_documento(self):
        self.assertIsNone(emisor.emitir_para_pago(
            self.pago, receptor={'ruc': f.RUC_RECEPTOR, 'razon_social': 'X'}))

    def test_la_factura_usa_el_numero_de_ticket_interno(self):
        d = self.datos()
        self.assertEqual(d['factura_numero'], self.pago.numero_ticket)
        self.assertTrue(d['factura_numero'].startswith('T-'))

    def test_la_factura_no_lleva_cdc(self):
        d = self.datos()
        self.assertIsNone(d.get('cdc'))

    def test_la_factura_sigue_imprimiendo(self):
        papel = FacturaBuilder(self.datos()).build()
        self.assertGreater(len(papel), 0)
        self.assertIn(b'No es una factura electr', papel,
                      'Debe avisar que no es una factura electrónica válida')
        self.assertNotIn(b'CDC:', papel)

    def test_la_factura_sin_documento_no_lleva_timbrado_ni_se_dice_legal(self):
        """
        Regresión: con SIFEN apagado no puede haber un DocumentoElectronico,
        así que este papel no puede imprimir el timbrado real de la DNIT ni
        decir "COMPROBANTE LEGAL" — ese timbrado es del portal, no de esta PC.
        Antes de esta corrección el papel llegaba a mostrar el timbrado real
        en la cabecera y "no válido" en el pie, contradiciéndose.
        """
        d = self.datos()
        self.assertFalse(d.get('timbrado'))
        papel = FacturaBuilder(d).build()
        self.assertNotIn(b'COMPROBANTE LEGAL', papel)
        self.assertNotIn(b'Timbrado N:', papel)
        self.assertIn(b'COMPROBANTE DE VENTA', papel)

    def test_el_ticket_sigue_imprimiendo(self):
        d = _datos_ticket(self.pedido, self.pago, self.sesion)
        self.assertGreater(len(TicketBuilder(d).build()), 0)
        self.assertIsNone(d.get('cdc'))


@override_settings(DATOS_FISCALES=f.DATOS_FISCALES_COMPLETOS, SIFEN=f.SIFEN_PRENDIDO)
class SifenPrendidoTests(BaseCaja):

    def setUp(self):
        super().setUp()
        self.de = emisor.emitir_para_pago(
            self.pago,
            receptor={'ruc': f.RUC_RECEPTOR, 'razon_social': 'CONSTRUCTORA X SA'},
            condicion_venta='Contado')
        self.assertIsNotNone(self.de)

    def test_el_papel_lleva_el_numero_legal_no_el_ticket_interno(self):
        d = self.datos(documento=self.de)
        self.assertEqual(d['factura_numero'], '001-001-0000001')
        self.assertNotEqual(d['factura_numero'], self.pago.numero_ticket)

    def test_los_datos_fiscales_salen_del_snapshot(self):
        d = self.datos(documento=self.de)
        self.assertEqual(d['timbrado'], '12345678')
        self.assertEqual(d['ruc_negocio'], f.RUC_EMISOR)

    def test_el_desglose_de_iva_sale_del_documento(self):
        # No del cálculo global viejo (total/11), que no sirve para un DE.
        d = self.datos(documento=self.de)
        self.assertEqual(Decimal(str(d['iva_10'])), self.de.iva_10)
        self.assertEqual(Decimal(str(d['iva_5'])), self.de.iva_5)

    def test_el_papel_es_un_kude_con_cdc_y_portal(self):
        papel = FacturaBuilder(self.datos(documento=self.de)).build()
        self.assertIn(b'CDC:', papel)
        self.assertIn(b'ekuatia', papel)
        self.assertNotIn(b'Documento no', papel,
                         'Con CDC ya no corresponde la leyenda de "no válido"')

    def test_el_cdc_del_papel_es_el_del_documento(self):
        d = self.datos(documento=self.de)
        self.assertEqual(d['cdc'], self.de.cdc)
        self.assertEqual(d['cdc_legible'].replace(' ', ''), self.de.cdc)

    def test_el_ticket_nunca_lleva_cdc_aunque_haya_documento(self):
        d = _datos_ticket(self.pedido, self.pago, self.sesion,
                          tipo_comprobante='ticket', documento=self.de)
        self.assertIsNone(d.get('cdc'))


@override_settings(DATOS_FISCALES=f.DATOS_FISCALES_COMPLETOS, SIFEN=f.SIFEN_PRENDIDO)
class ReimpresionTests(BaseCaja):
    """
    Reimprimir un pago facturado tiene que sacar la FACTURA, no un ticket:
    un ticket no tiene valor fiscal y el cliente pidió copia de su factura.
    """

    def test_un_pago_sin_documento_no_expone_el_accessor(self):
        # De esto depende la lógica de ReimprimirTicketView. Django hace que
        # RelatedObjectDoesNotExist herede de AttributeError justamente para
        # que getattr con default funcione.
        self.assertIsNone(getattr(self.pago, 'documento_electronico', None))

    def test_un_pago_con_documento_lo_expone(self):
        de = emisor.emitir_para_pago(
            self.pago, receptor={'ruc': f.RUC_RECEPTOR, 'razon_social': 'X SA'})
        self.pago.refresh_from_db()
        self.assertEqual(getattr(self.pago, 'documento_electronico', None), de)

    def test_traer_el_pago_no_rompe_cuando_no_hay_documento(self):
        # Es el caso de TODOS los pagos mientras el SIFEN esté apagado.
        #
        # Antes esto probaba el select_related('documento_electronico'), que
        # dejó de ser válido cuando la relación pasó a ser de varios para
        # que un cobro pueda tener factura Y nota de crédito. Ahora prueba
        # el helper que usa la vista de verdad, que es lo que importaba.
        from apps.caja.views import _pago_para_comprobante
        pago = _pago_para_comprobante(self.pago.pk)
        self.assertIsNone(pago.documento_electronico)
        self.assertIsNone(pago.nota_credito)

    def test_traer_el_pago_encuentra_la_factura_cuando_existe(self):
        de = emisor.emitir_para_pago(
            self.pago,
            receptor={'ruc': f.RUC_RECEPTOR, 'razon_social': 'CONSTRUCTORA X SA'})
        from apps.caja.views import _pago_para_comprobante
        pago = _pago_para_comprobante(self.pago.pk)
        self.assertEqual(pago.documento_electronico, de)

    def test_la_reimpresion_conserva_numero_y_timbrado_originales(self):
        de = emisor.emitir_para_pago(
            self.pago,
            receptor={'ruc': f.RUC_RECEPTOR, 'razon_social': 'CONSTRUCTORA X SA'})
        self.pago.refresh_from_db()

        # Replica lo que hace ReimprimirTicketView con un pago facturado.
        d = _datos_ticket(self.pago.pedido, self.pago, self.pago.sesion_caja,
                          tipo_comprobante='factura',
                          cliente_ruc=de.receptor_ruc,
                          cliente_razon_social=de.receptor_razon_social,
                          documento=de)
        self.assertEqual(d['factura_numero'], de.numero_completo)
        self.assertEqual(d['timbrado'], de.emisor_timbrado)
        self.assertIn(b'CDC:', FacturaBuilder(d).build())


@override_settings(SIFEN=f.SIFEN_APAGADO)
class DatosFacturaPersistidosTests(TestCase):
    """
    Antes de esto, cobrar como factura no dejaba rastro del RUC en el Pago:
    vivía de paso en la request (ConfirmarPago) y se perdía apenas se
    imprimía el papel. Sin eso, reimprimir un pago viejo salía siempre como
    ticket liso —perdiendo el valor de factura— y no había forma de buscar
    cobros por RUC. Estos tests pegan contra la API real (no contra
    _datos_ticket directo) para cubrir el camino completo: registrar el
    pago, listarlo/buscarlo, y reimprimirlo.
    """
    # Igual que BaseCaja: registrar/cobrar un pedido dispara el registro de
    # cambios del sync (apps/sync/signals.py), que vive en su propia base.
    databases = {'default', 'sync'}

    def setUp(self):
        from rest_framework.test import APIClient

        self.cajero = f.crear_usuario()
        self.variante = f.crear_variante(precio=Decimal('110000'))
        self.variante.stock.cantidad = Decimal('10')
        self.variante.stock.save(update_fields=['cantidad'])
        self.pedido = f.crear_pedido(self.cajero, [(self.variante, 1, '110000')])
        self.sesion = f.crear_sesion(self.cajero)
        self.client = APIClient()
        self.client.force_authenticate(self.cajero)

    def _cobrar_como_factura(self):
        return self.client.post('/api/v1/caja/pagos/', {
            'pedido_id':            self.pedido.id,
            'medio_pago':           'efectivo',
            'monto_recibido':       '110000',
            'tipo_comprobante':     'factura',
            'cliente_ruc':          f.RUC_RECEPTOR,
            'cliente_razon_social': 'CONSTRUCTORA X SA',
            'condicion_venta':      'Contado',
        }, format='json')

    def test_el_pago_guarda_el_ruc_y_el_tipo_de_comprobante(self):
        from apps.caja.models import Pago
        resp = self._cobrar_como_factura()
        self.assertEqual(resp.status_code, 201, resp.data)
        pago = Pago.objects.get(pedido=self.pedido)
        self.assertEqual(pago.tipo_comprobante, Pago.COMPROBANTE_FACTURA)
        self.assertEqual(pago.cliente_ruc, f.RUC_RECEPTOR)
        self.assertEqual(pago.cliente_razon_social, 'CONSTRUCTORA X SA')

    def test_un_ticket_normal_no_guarda_ruc(self):
        from apps.caja.models import Pago
        resp = self.client.post('/api/v1/caja/pagos/', {
            'pedido_id':      self.pedido.id,
            'medio_pago':     'efectivo',
            'monto_recibido': '110000',
        }, format='json')
        self.assertEqual(resp.status_code, 201, resp.data)
        pago = Pago.objects.get(pedido=self.pedido)
        self.assertEqual(pago.tipo_comprobante, Pago.COMPROBANTE_TICKET)
        self.assertEqual(pago.cliente_ruc, '')

    def test_la_lista_de_pagos_se_puede_filtrar_por_ruc(self):
        self._cobrar_como_factura()
        resp = self.client.get('/api/v1/caja/pagos/lista/', {
            'sesion': self.sesion.id, 'ruc': f.RUC_RECEPTOR[:6],
        })
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data['count'], 1)
        self.assertEqual(resp.data['results'][0]['cliente_ruc'], f.RUC_RECEPTOR)

    def test_un_ruc_que_no_coincide_no_devuelve_nada(self):
        self._cobrar_como_factura()
        resp = self.client.get('/api/v1/caja/pagos/lista/', {
            'sesion': self.sesion.id, 'ruc': '99999999',
        })
        self.assertEqual(resp.data['count'], 0)

    def test_reimprimir_un_pago_facturado_sin_documento_sigue_siendo_factura(self):
        """
        Regresión: antes de persistir estos datos en el Pago, reimprimir un
        pago cobrado como factura (sin DE real detrás, el caso de hoy con
        SIFEN apagado) volvía a salir como 'ticket' liso, sin RUC ni razón
        social en el papel reimpreso.
        """
        from apps.caja.models import Pago
        self._cobrar_como_factura()
        pago = Pago.objects.get(pedido=self.pedido)

        resp = self.client.post(f'/api/v1/caja/pagos/{pago.id}/reimprimir/')
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(resp.data['tipo_comprobante'], 'factura')
        self.assertEqual(resp.data['ticket']['cliente_ruc'], f.RUC_RECEPTOR)
        self.assertEqual(resp.data['ticket']['cliente_razon_social'], 'CONSTRUCTORA X SA')

    def test_reimprimir_un_ticket_normal_sigue_siendo_ticket(self):
        from apps.caja.models import Pago
        self.client.post('/api/v1/caja/pagos/', {
            'pedido_id':      self.pedido.id,
            'medio_pago':     'efectivo',
            'monto_recibido': '110000',
        }, format='json')
        pago = Pago.objects.get(pedido=self.pedido)

        resp = self.client.post(f'/api/v1/caja/pagos/{pago.id}/reimprimir/')
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(resp.data['tipo_comprobante'], 'ticket')

    def test_la_lista_se_puede_buscar_por_nombre_del_cliente(self):
        """
        Los usuarios finales buscan por nombre, no por RUC. La razón social
        solo existe en cobros facturados, así que este es el campo que cubre
        el caso "quiero cargar al portal la factura de CONSTRUCTORA X".
        """
        self._cobrar_como_factura()
        resp = self.client.get('/api/v1/caja/pagos/lista/', {
            'sesion': self.sesion.id, 'q': 'constructora',
        })
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data['count'], 1)
        self.assertEqual(resp.data['results'][0]['cliente_razon_social'],
                         'CONSTRUCTORA X SA')

    def test_la_busqueda_por_nombre_tambien_alcanza_a_los_tickets(self):
        """
        Un ticket normal no tiene razón social (ver
        test_un_ticket_normal_no_guarda_ruc): su nombre vive en el pedido.
        Buscar solo en cliente_razon_social dejaría afuera a todos los cobros
        sin factura.
        """
        self.client.post('/api/v1/caja/pagos/', {
            'pedido_id':      self.pedido.id,
            'medio_pago':     'efectivo',
            'monto_recibido': '110000',
        }, format='json')
        resp = self.client.get('/api/v1/caja/pagos/lista/', {
            'sesion': self.sesion.id, 'q': 'Cliente de Prueba',
        })
        self.assertEqual(resp.data['count'], 1)
        self.assertEqual(resp.data['results'][0]['tipo_comprobante'], 'ticket')

    def test_la_busqueda_por_nombre_que_no_coincide_no_devuelve_nada(self):
        self._cobrar_como_factura()
        resp = self.client.get('/api/v1/caja/pagos/lista/', {
            'sesion': self.sesion.id, 'q': 'ferreteria lopez',
        })
        self.assertEqual(resp.data['count'], 0)

    def test_ver_el_comprobante_devuelve_lo_mismo_que_reimprimir(self):
        """
        El cuadro "Datos para cargar en e-Kuatia'i" del frontend se arma
        desde esta respuesta: si no coincidiera con la de reimprimir, la
        cajera copiaría al portal datos distintos a los del papel.
        """
        from apps.caja.models import Pago
        self._cobrar_como_factura()
        pago = Pago.objects.get(pedido=self.pedido)

        visto   = self.client.get(f'/api/v1/caja/pagos/{pago.id}/comprobante/')
        impreso = self.client.post(f'/api/v1/caja/pagos/{pago.id}/reimprimir/')

        self.assertEqual(visto.status_code, 200, visto.data)
        self.assertEqual(visto.data['tipo_comprobante'],
                         impreso.data['tipo_comprobante'])
        self.assertEqual(visto.data['ticket'], impreso.data['ticket'])

    def test_ver_el_comprobante_no_toca_la_impresora(self):
        """
        La razón de ser del endpoint: antes, volver a ver los datos para
        cargarlos al portal obligaba a reimprimir, o sea gastar un papel por
        cada factura. Si esto vuelve a imprimir, el endpoint no sirve.
        """
        from unittest.mock import patch
        from apps.caja.models import Pago
        self._cobrar_como_factura()
        pago = Pago.objects.get(pedido=self.pedido)

        with patch('apps.caja.views.imprimir_factura') as factura, \
             patch('apps.caja.views.imprimir_ticket') as ticket:
            resp = self.client.get(f'/api/v1/caja/pagos/{pago.id}/comprobante/')

        self.assertEqual(resp.status_code, 200)
        factura.assert_not_called()
        ticket.assert_not_called()


class HistorialDeCobrosTests(TestCase):
    """
    La lista de cobros solo miraba la sesión abierta, y la pantalla de caja
    ni se renderiza sin sesión: un cobro de ayer era inalcanzable. Como las
    facturas se cargan al portal del DNIT cuando se puede —típicamente al día
    siguiente— eso dejaba sin ayudante de carga justo al caso más frecuente.

    `historico=1` levanta ese recorte, pero no la regla de visibilidad: quien
    no es admin sigue viendo solo sus propios cobros.
    """
    databases = {'default', 'sync'}

    def setUp(self):
        from rest_framework.test import APIClient
        from apps.caja.models import SesionCaja

        self.cajero   = f.crear_usuario()
        self.variante = f.crear_variante(precio=Decimal('110000'))

        # Turno de ayer: se cobra una factura y después se cierra.
        pedido_viejo = f.crear_pedido(self.cajero, [(self.variante, 1, '110000')])
        self.sesion_vieja = f.crear_sesion(self.cajero)
        self.pago_viejo = f.crear_pago(pedido_viejo, self.sesion_vieja,
                                       self.cajero, '110000')
        self.pago_viejo.tipo_comprobante     = 'factura'
        self.pago_viejo.cliente_ruc          = f.RUC_RECEPTOR
        self.pago_viejo.cliente_razon_social = 'CONSTRUCTORA X SA'
        self.pago_viejo.save()
        # Una sola sesión abierta por cajero (UniqueConstraint del modelo),
        # así que hay que cerrar esta antes de abrir la de hoy.
        self.sesion_vieja.estado = SesionCaja.ESTADO_CERRADA
        self.sesion_vieja.save(update_fields=['estado'])

        # Turno de hoy, vacío.
        self.sesion_hoy = f.crear_sesion(self.cajero)

        self.client = APIClient()
        self.client.force_authenticate(self.cajero)

    def test_sin_historico_un_cobro_de_otro_turno_no_aparece(self):
        resp = self.client.get('/api/v1/caja/pagos/lista/', {
            'sesion': self.sesion_hoy.id,
        })
        self.assertEqual(resp.data['count'], 0)
        self.assertEqual(resp.data['alcance'], 'turno')

    def test_con_historico_aparece_el_cobro_del_turno_cerrado(self):
        resp = self.client.get('/api/v1/caja/pagos/lista/', {'historico': '1'})
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(resp.data['alcance'], 'historico')
        self.assertEqual(resp.data['count'], 1)
        self.assertEqual(resp.data['results'][0]['id'], self.pago_viejo.id)

    def test_el_historico_trae_todos_los_cobros_sin_tope(self):
        """
        Hasta el 14/12/2026 se cortaba en los 50 más recientes. Se sacó el
        tope a pedido del usuario: ahora se acota con el buscador y las
        fechas, y la lista tiene que traer todo.
        """
        for _ in range(55):
            pedido = f.crear_pedido(self.cajero, [(self.variante, 1, '110000')])
            f.crear_pago(pedido, self.sesion_hoy, self.cajero, '110000')

        resp = self.client.get('/api/v1/caja/pagos/lista/', {'historico': '1'})
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(resp.data['count'], 56)
        self.assertEqual(len(resp.data['results']), 56)
        self.assertNotIn('truncado', resp.data)
        # El más viejo (el del turno cerrado) también llega, al final.
        self.assertEqual(resp.data['results'][-1]['id'], self.pago_viejo.id)

    def test_el_historico_se_puede_buscar_por_nombre(self):
        resp = self.client.get('/api/v1/caja/pagos/lista/', {
            'historico': '1', 'q': 'constructora',
        })
        self.assertEqual(resp.data['count'], 1)
        self.assertEqual(resp.data['results'][0]['id'], self.pago_viejo.id)

    def test_el_historico_no_muestra_cobros_de_otro_cajero(self):
        """
        Es la misma regla que ya regía al pedir una sesión explícita. Sin
        esto, `historico=1` sería el agujero por el que cualquier cajero ve
        la caja entera del negocio.
        """
        otra   = f.crear_usuario(username='otra_cajera')
        pedido = f.crear_pedido(otra, [(self.variante, 1, '110000')])
        sesion = f.crear_sesion(otra)
        f.crear_pago(pedido, sesion, otra, '110000')

        resp = self.client.get('/api/v1/caja/pagos/lista/', {'historico': '1'})
        ids = [p['id'] for p in resp.data['results']]
        self.assertEqual(ids, [self.pago_viejo.id])

    def test_un_admin_ve_los_cobros_de_todos(self):
        from rest_framework.test import APIClient
        otra   = f.crear_usuario(username='otra_cajera')
        pedido = f.crear_pedido(otra, [(self.variante, 1, '110000')])
        sesion = f.crear_sesion(otra)
        pago_ajeno = f.crear_pago(pedido, sesion, otra, '110000')

        admin = f.crear_usuario(username='duenha', rol='admin')
        cliente_admin = APIClient()
        cliente_admin.force_authenticate(admin)

        resp = cliente_admin.get('/api/v1/caja/pagos/lista/', {'historico': '1'})
        ids = sorted(p['id'] for p in resp.data['results'])
        self.assertEqual(ids, sorted([self.pago_viejo.id, pago_ajeno.id]))

    def test_un_cobro_viejo_se_puede_reabrir_para_cargarlo_al_portal(self):
        """
        El recorrido completo del pedido: encontrar la factura de ayer y
        volver a abrir sus datos, sin imprimir.
        """
        resp = self.client.get(
            f'/api/v1/caja/pagos/{self.pago_viejo.id}/comprobante/')
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(resp.data['tipo_comprobante'], 'factura')
        self.assertEqual(resp.data['ticket']['cliente_ruc'], f.RUC_RECEPTOR)
        # Lo que el ayudante de carga necesita para el portal.
        self.assertIn('base_gravada_10', resp.data['ticket'])
        self.assertIn('iva_10', resp.data['ticket'])
