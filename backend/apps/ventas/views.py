"""
Views de ventas — Nota de Pedido
Cada cambio de estado emite un evento WebSocket a los grupos correspondientes.
"""
from rest_framework import views, status
from rest_framework.response import Response
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.db import transaction
from django.db.models import F
from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer

from .models import NotaPedido, ItemPedido, Cliente
from .serializers import (
    NotaPedidoReadSerializer,
    NotaPedidoListSerializer,
    NotaPedidoCreateSerializer,
    ItemPedidoWriteSerializer,
    ClienteSerializer,
)
from apps.usuarios.permissions import (
    EsAdminOVendedor, EsAdminOCajero, EsAdminODeposito,
    EsAdminVendedorODeposito, TodosLosRoles,
)
from . import nota_pedido_doc as nota_doc
from config.filtro_fechas import FechaInvalida, filtrar_por_fecha


# ─── Helpers WebSocket ────────────────────────────────────────────────────────

def _serializar_pedido(pedido, request=None):
    return NotaPedidoReadSerializer(pedido, context={'request': request}).data


def _emitir_evento(pedido, tipo_evento, request=None):
    """
    Envía el pedido actualizado a:
    - Room del pedido específico (pedido_<id>)
    - Rooms de roles involucrados (deposito, cajero, admin)
    """
    layer = get_channel_layer()
    if not layer:
        return

    data = {
        'tipo':   tipo_evento,
        'pedido': _serializar_pedido(pedido, request),
    }

    # Room del pedido
    async_to_sync(layer.group_send)(
        f'pedido_{pedido.id}',
        {'type': 'pedido_actualizado', 'data': data},
    )

    # Rooms por rol según el tipo de evento
    roles_destino = {
        # El pedido nace "pendiente" en la ventana de Pedidos (no en caja):
        # el vendedor todavía puede editarlo, imprimirlo o cancelarlo antes
        # de mandarlo a cobrar, así que caja no necesita enterarse todavía.
        'pedido_creado':      ['admin'],
        'pedido_preparando':  ['vendedor', 'cajero', 'admin'],
        'pedido_listo':       ['cajero', 'vendedor', 'admin'],
        'pedido_pagado':      ['vendedor', 'admin'],
        'pedido_cancelado':   ['deposito', 'cajero', 'admin'],
        'item_preparado':     ['cajero', 'vendedor', 'admin'],
        # Puede desaparecer de cualquier pantalla: la de depósito si estaba
        # pendiente, la de caja si estaba lista para cobrar.
        'pedido_eliminado':   ['vendedor', 'deposito', 'cajero', 'admin'],
    }

    for rol in roles_destino.get(tipo_evento, ['admin']):
        async_to_sync(layer.group_send)(
            f'rol_{rol}',
            {'type': 'pedido_estado_cambio', 'data': data},
        )


# ─── Vistas ───────────────────────────────────────────────────────────────────

class NotaPedidoListCreateView(views.APIView):
    """
    GET:  admin, vendedor, depósito, cajero (filtrado por rol)
    POST: solo vendedor y admin pueden crear pedidos
    """

    def get_permissions(self):
        if self.request.method == 'POST':
            return [EsAdminOVendedor()]
        return [TodosLosRoles()]

    def get(self, request):
        """
        Listado filtrado por rol (y por ?buscar=, ?estado=, ?desde=, ?hasta=):
        - vendedor:  sus propios pedidos
        - deposito:  pendientes y en preparación
        - cajero:    listos para cobrar
        - admin:     todos
        """
        # Las notas eliminadas (pruebas, ver NotaPedidoDetailView.delete) no
        # aparecen en ningún listado ni pestaña, tampoco en "Cancelados".
        qs = NotaPedido.objects.filter(eliminado=False).select_related(
            'vendedor', 'preparado_por', 'cliente'
        ).prefetch_related('items__variante__producto').order_by('-fecha_creacion')

        rol = request.user.rol

        if rol == 'vendedor':
            qs = qs.filter(vendedor=request.user)
        elif rol == 'deposito':
            qs = qs.filter(estado__in=[
                NotaPedido.ESTADO_PENDIENTE,
                NotaPedido.ESTADO_EN_PREPARACION,
            ])
        elif rol == 'cajero':
            # Por defecto, lo que hay para cobrar. Con ?estado=pagado, lo ya
            # cobrado: la pantalla le ofrece esa pestaña, y filtrar "pagado"
            # sobre un listado de solo "listo" la dejaba siempre vacía.
            if request.query_params.get('estado') == NotaPedido.ESTADO_PAGADO:
                qs = qs.filter(estado=NotaPedido.ESTADO_PAGADO)
            else:
                qs = qs.filter(estado=NotaPedido.ESTADO_LISTO)

        # Filtros opcionales
        # Sin estado elegido no se listan los cancelados: la propietaria usa
        # "Todos" para cruzar lo vendido contra caja y los cancelados solo
        # ensucian. No se borran —tienen movimientos de stock asociados que
        # son la auditoría— y siguen a mano en su propia pestaña.
        estado = request.query_params.get('estado')
        if estado:
            qs = qs.filter(estado=estado)
        else:
            qs = qs.exclude(estado=NotaPedido.ESTADO_CANCELADO)

        # Buscador: nombre del cliente, su CI/RUC o el número de pedido.
        # Los tres en un solo campo porque quien busca en el mostrador tiene
        # a mano uno cualquiera de ellos —el cliente dice su nombre, muestra
        # la cédula o trae la nota impresa— y no sabe cuál es "el correcto".
        buscar = request.query_params.get('buscar', '').strip()
        if buscar:
            from django.db.models import Q
            qs = qs.filter(
                Q(cliente_nombre__icontains=buscar)
                | Q(cliente_ruc__icontains=buscar)
                | Q(cliente__razon_social__icontains=buscar)
                | Q(cliente__ruc__icontains=buscar)
                | Q(numero__icontains=buscar)
            ).distinct()

        # ?desde= / ?hasta= por fecha de creación del pedido (inclusive, día
        # de Asunción). Se combina con el estado y el buscador.
        try:
            qs = filtrar_por_fecha(qs, 'fecha_creacion', request.query_params)
        except FechaInvalida as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)

        serializer = NotaPedidoListSerializer(qs, many=True, context={'request': request})
        return Response({'results': serializer.data, 'count': qs.count()})

    def post(self, request):
        """Crear nueva nota de pedido (vendedor)."""
        serializer = NotaPedidoCreateSerializer(
            data=request.data,
            context={'request': request},
        )
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        pedido = serializer.save()
        _emitir_evento(pedido, 'pedido_creado', request)

        return Response(
            NotaPedidoReadSerializer(pedido, context={'request': request}).data,
            status=status.HTTP_201_CREATED,
        )


class NotaPedidoDetailView(views.APIView):
    """
    GET:    todos los roles
    PATCH:  vendedor puede editar campos de cliente mientras está pendiente
    DELETE: oculta la nota (vendedor la suya, encargada/admin cualquiera)
    """

    def get_permissions(self):
        if self.request.method in ('PUT', 'PATCH', 'DELETE'):
            return [EsAdminOVendedor()]
        return [TodosLosRoles()]

    def _get_pedido(self, pk):
        return get_object_or_404(
            NotaPedido.objects.select_related('vendedor', 'preparado_por')
                              .prefetch_related(
                                  'items__variante__producto',
                                  'items__variante__acabado',
                                  'items__variante__imagenes',
                                  'items__variante__producto__imagenes',
                                  'items__variante__stock',
                              ),
            pk=pk
        )

    def get(self, request, pk):
        pedido = self._get_pedido(pk)
        return Response(NotaPedidoReadSerializer(pedido, context={'request': request}).data)

    # Los tres datos que identifican al cliente ante el Fisco. Se separan del
    # resto porque son los únicos que se pueden tocar después de cobrar (ver
    # `patch`): la nota de remisión no admite receptor innominado (NT 023) y
    # sin esta rendija un pedido cobrado como ticket, sin RUC cargado, no
    # podría despacharse nunca.
    CAMPOS_IDENTIDAD_CLIENTE = ('cliente_nombre', 'cliente_ruc',
                                'cliente_telefono')

    def patch(self, request, pk):
        """
        Actualizar campos editables mientras el pedido está PENDIENTE.
        - Datos del cliente: admin, encargada de ventas o vendedor.
        - Monto (descuento / total_ajustado): SOLO admin o encargada de ventas.
        Una vez que el pedido pasa a 'en preparación' o más, nada es editable.

        **Con una excepción, y una sola:** en un pedido ya PAGADO se pueden
        corregir los tres datos que identifican al cliente. El motivo es
        concreto: la nota de remisión se emite después de cobrar y el SIFEN no
        la acepta sin receptor identificado (NT 023). Si el cobro salió como
        ticket —donde nadie pide el RUC— el pedido queda sin documento y la
        mercadería no se puede despachar, sin ninguna pantalla donde
        arreglarlo. Esta rendija es esa pantalla.

        Lo que la excepción **no** toca: ítems, montos, descuentos ni estado.
        Y no reescribe la factura ya emitida — el `DocumentoElectronico`
        guarda su propio snapshot del receptor al emitir, que es un registro
        histórico y no una vista de estos campos. Corregir el pedido sirve
        para el documento que todavía no salió, nunca para el que ya salió.
        """
        pedido = self._get_pedido(pk)

        # La nota interna se edita en cualquier estado: es un apunte del
        # local para seguir el pedido (una entrega a cuenta, un aviso), no
        # cambia nada de lo que se cobra ni de lo que se imprime.
        if set(request.data.keys()) == {'nota_interna'}:
            pedido.nota_interna = (request.data.get('nota_interna') or '').strip()
            pedido.save(update_fields=['nota_interna', 'fecha_actualizacion'])
            _emitir_evento(pedido, 'pedido_actualizado', request)
            return Response(NotaPedidoReadSerializer(
                pedido, context={'request': request}).data)

        if pedido.estado != NotaPedido.ESTADO_PENDIENTE:
            campos_pedidos = set(request.data.keys())
            solo_identidad = campos_pedidos and campos_pedidos.issubset(
                set(self.CAMPOS_IDENTIDAD_CLIENTE))

            if not (pedido.estado == NotaPedido.ESTADO_PAGADO and solo_identidad):
                return Response(
                    {'error': 'Solo se puede editar un pedido en estado Pendiente. '
                              'Un pedido en preparación o posterior no admite cambios. '
                              'En un pedido pagado solo se pueden corregir los datos '
                              'del cliente, para poder emitir la nota de remisión.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            for campo in self.CAMPOS_IDENTIDAD_CLIENTE:
                if campo in request.data:
                    setattr(pedido, campo, request.data[campo])
            pedido.save(update_fields=[*self.CAMPOS_IDENTIDAD_CLIENTE,
                                       'fecha_actualizacion'])

            _emitir_evento(pedido, 'pedido_actualizado', request)
            return Response(NotaPedidoReadSerializer(
                pedido, context={'request': request}).data)

        usuario = request.user
        puede_precio = (
            hasattr(usuario, 'puede_editar_precio_pedido')
            and usuario.puede_editar_precio_pedido()
        )

        # Campos de cliente: cualquier rol que pueda crear pedidos
        # cliente_ruc entra acá porque el buscador de pedidos filtra por él:
        # si no se puede corregir después, un RUC mal tipeado al crear el
        # pedido deja ese pedido imposible de encontrar por documento.
        for campo in ['cliente_nombre', 'cliente_ruc', 'cliente_telefono',
                      'cliente_observaciones']:
            if campo in request.data:
                setattr(pedido, campo, request.data[campo])

        # Campos que afectan el monto: SOLO admin / encargada de ventas
        intento_monto = ('descuento' in request.data) or ('total_ajustado' in request.data)
        if intento_monto and not puede_precio:
            return Response(
                {'error': 'Solo la Encargada de Ventas o un administrador pueden '
                          'modificar el monto del pedido.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        if puede_precio:
            if 'descuento' in request.data:
                pedido.descuento = request.data['descuento'] or 0

        # Recalcular el total base siempre
        pedido.subtotal = sum(i.subtotal for i in pedido.items.all())
        pedido.total    = pedido.subtotal - pedido.descuento

        # Monto final ajustado (precio negociado) — solo con permiso
        if puede_precio and 'total_ajustado' in request.data:
            ajustado = request.data['total_ajustado']
            if ajustado in (None, '', 'null'):
                pedido.total_ajustado = None      # quitar el ajuste, vuelve al total calculado
            else:
                from decimal import Decimal, InvalidOperation
                try:
                    valor = Decimal(str(ajustado))
                except (InvalidOperation, ValueError):
                    return Response({'error': 'Monto ajustado inválido.'},
                                    status=status.HTTP_400_BAD_REQUEST)
                if valor < 0:
                    return Response({'error': 'El monto no puede ser negativo.'},
                                    status=status.HTTP_400_BAD_REQUEST)
                pedido.total_ajustado = valor if valor != pedido.total else None

        pedido.save()

        _emitir_evento(pedido, 'pedido_actualizado', request)
        return Response(NotaPedidoReadSerializer(pedido, context={'request': request}).data)


    @transaction.atomic
    def delete(self, request, pk):
        """
        "Eliminar" una nota de pedido: la oculta de todos los listados, no
        borra la fila. En el local quedaban a la vista notas hechas de prueba
        y borrarlas de verdad se llevaría sus movimientos de stock —que son la
        auditoría— y dejaría un hueco en la numeración sin explicación.

        Si todavía tenía mercadería reservada, se cancela primero (libera la
        reserva igual que "Cancelar pedido"); una nota oculta no puede seguir
        apartando stock que nadie ve.

        Un pedido cobrado también se puede eliminar, para que los ya cerrados
        no llenen la ventana: solo se oculta de Pedidos. Su estado no cambia y
        no se toca el stock — el cobro sigue en el cierre de caja, en los
        reportes, en la ficha de producto y en Devoluciones, que leen de los
        Pagos y no de este listado. Revertir una venta sigue siendo una
        devolución desde Caja, no esto.
        """
        pedido = get_object_or_404(NotaPedido.objects.select_for_update(), pk=pk)

        if pedido.eliminado:
            return Response({'error': 'La nota ya estaba eliminada.'},
                            status=status.HTTP_400_BAD_REQUEST)

        if request.user.rol == 'vendedor' and pedido.vendedor_id != request.user.id:
            return Response({'error': 'Solo podés eliminar tus propias notas de pedido.'},
                            status=status.HTTP_403_FORBIDDEN)

        if pedido.estado in NotaPedido.ESTADOS_CON_RESERVA:
            pedido.liberar_stock(usuario=request.user)
            pedido.estado = NotaPedido.ESTADO_CANCELADO

        pedido.eliminado         = True
        pedido.eliminado_por     = request.user
        pedido.fecha_eliminacion = timezone.now()
        pedido.save()

        _emitir_evento(pedido, 'pedido_eliminado', request)
        return Response(status=status.HTTP_204_NO_CONTENT)


class CambioEstadoView(views.APIView):
    """
    POST /ventas/pedidos/<id>/estado/
    Transiciones permitidas según rol:
      pendiente → en_preparacion  : depósito
      pendiente → listo           : vendedor/admin — "Enviar a caja" desde la
                                     ventana de Pedidos, saltando depósito
                                     (el vendedor ya vio el stock disponible
                                     en el Showroom al armar el pedido)
      en_preparacion → listo      : depósito
      listo → pagado              : cajero (desde módulo de caja)
      cualquiera → cancelado      : admin o vendedor (solo si no está pagado)
    """
    permission_classes = [EsAdminVendedorODeposito]

    TRANSICIONES = {
        NotaPedido.ESTADO_PENDIENTE:       [NotaPedido.ESTADO_EN_PREPARACION, NotaPedido.ESTADO_LISTO,
                                             NotaPedido.ESTADO_CANCELADO],
        NotaPedido.ESTADO_EN_PREPARACION:  [NotaPedido.ESTADO_LISTO,          NotaPedido.ESTADO_CANCELADO],
        NotaPedido.ESTADO_LISTO:           [NotaPedido.ESTADO_CANCELADO],
    }

    EVENTO_POR_ESTADO = {
        NotaPedido.ESTADO_EN_PREPARACION: 'pedido_preparando',
        NotaPedido.ESTADO_LISTO:          'pedido_listo',
        NotaPedido.ESTADO_PAGADO:         'pedido_pagado',
        NotaPedido.ESTADO_CANCELADO:      'pedido_cancelado',
    }

    @transaction.atomic
    def post(self, request, pk):
        # select_for_update() bloquea la fila del pedido durante toda la
        # transición: dos requests casi simultáneos sobre el mismo pedido
        # (doble tap, reintento tras timeout) se serializan en vez de que
        # ambos lean el mismo estado "pre-cambio" y, por ejemplo, ambos
        # liberen la reserva de stock del pedido.
        pedido      = get_object_or_404(NotaPedido.objects.select_for_update(), pk=pk)
        nuevo_estado = request.data.get('estado')

        # El pago SIEMPRE se registra desde el módulo de Caja (RegistrarPagoView),
        # que crea el Pago, descuenta stock e imprime el comprobante. Permitir
        # "pagado" acá dejaría un pedido cerrado sin cobro, sin descuento de
        # stock y sin rastro en los reportes de caja.
        if nuevo_estado == NotaPedido.ESTADO_PAGADO:
            return Response(
                {'error': 'El pago se registra desde el módulo de Caja, no se puede '
                          'marcar un pedido como pagado directamente.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        permitidos = self.TRANSICIONES.get(pedido.estado, [])
        if nuevo_estado not in permitidos:
            return Response(
                {'error': f'Transición no permitida: {pedido.estado} → {nuevo_estado}. '
                          f'Permitidas: {permitidos}'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Validaciones extra
        if nuevo_estado == NotaPedido.ESTADO_LISTO:
            if pedido.estado == NotaPedido.ESTADO_PENDIENTE:
                # Atajo del vendedor: pendiente → listo directo, sin pasar por
                # depósito. Los ítems nunca se marcaron preparado (eso lo hace
                # PrepararItemView, restringido a depósito/admin) — se marcan
                # acá mismo, igual que hacía NotaPedidoCreateSerializer antes
                # de que el pedido pasara a nacer "pendiente".
                pedido.items.update(preparado=True, cantidad_preparada=F('cantidad'))
            else:
                no_prep = pedido.items.filter(preparado=False).count()
                if no_prep > 0:
                    return Response(
                        {'error': f'{no_prep} ítem(s) aún no están marcados como preparados.'},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

        pedido.estado = nuevo_estado

        if nuevo_estado == NotaPedido.ESTADO_EN_PREPARACION:
            pedido.preparado_por = request.user

        if nuevo_estado == NotaPedido.ESTADO_LISTO:
            pedido.fecha_preparacion = timezone.now()
            if request.data.get('observaciones_deposito'):
                pedido.observaciones_deposito = request.data['observaciones_deposito']

        if nuevo_estado == NotaPedido.ESTADO_CANCELADO:
            # Liberar reservas de stock antes de guardar el estado
            pedido.liberar_stock(usuario=request.user)

        pedido.save()

        evento = self.EVENTO_POR_ESTADO.get(nuevo_estado, 'pedido_actualizado')
        _emitir_evento(pedido, evento, request)

        return Response(NotaPedidoReadSerializer(pedido, context={'request': request}).data)


class PrepararItemView(views.APIView):
    """
    POST /ventas/pedidos/<id>/items/<item_id>/preparar/
    Solo el personal de depósito y el admin pueden marcar ítems como preparados.
    """
    permission_classes = [EsAdminODeposito]

    def post(self, request, pk, item_id):
        pedido = get_object_or_404(NotaPedido, pk=pk)
        item   = get_object_or_404(ItemPedido, pk=item_id, pedido=pedido)

        if pedido.estado not in [NotaPedido.ESTADO_PENDIENTE, NotaPedido.ESTADO_EN_PREPARACION]:
            return Response(
                {'error': 'Solo se pueden preparar ítems de pedidos pendientes o en preparación.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        item.preparado         = request.data.get('preparado', True)
        item.cantidad_preparada = request.data.get('cantidad_preparada', item.cantidad)
        item.save(update_fields=['preparado', 'cantidad_preparada'])

        # Si todos están preparados, emitir aviso
        todos = not pedido.items.filter(preparado=False).exists()
        _emitir_evento(pedido, 'item_preparado', request)

        return Response({
            'item_id':    item.id,
            'preparado':  item.preparado,
            'todos_listos': todos,
        })


class CancelarItemView(views.APIView):
    """
    DELETE /ventas/pedidos/<id>/items/<item_id>/
    Solo vendedor y admin pueden eliminar ítems (solo en estado pendiente).

    Sacar un ítem **devuelve su reserva al stock**. Sin eso la mercadería
    quedaba reservada por un ítem que ya no existe: seguía en depósito pero
    el sistema no la dejaba vender de nuevo, y la única forma de recuperarla
    era un ajuste manual de inventario.
    """
    permission_classes = [EsAdminOVendedor]

    @transaction.atomic
    def delete(self, request, pk, item_id):
        # select_for_update por lo mismo que en CambioEstadoView: dos borrados
        # casi simultáneos del mismo ítem no pueden liberar la reserva dos veces.
        pedido = get_object_or_404(NotaPedido.objects.select_for_update(), pk=pk)

        if pedido.estado != NotaPedido.ESTADO_PENDIENTE:
            return Response(
                {'error': 'Solo se pueden eliminar ítems de pedidos pendientes.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        item = get_object_or_404(ItemPedido, pk=item_id, pedido=pedido)
        liberado = pedido.liberar_reserva_item(item, usuario=request.user)
        item.delete()

        # Recalcular totales
        pedido.subtotal = sum(i.subtotal for i in pedido.items.all())
        pedido.total    = pedido.subtotal - pedido.descuento
        pedido.save(update_fields=['subtotal', 'total'])

        _emitir_evento(pedido, 'pedido_actualizado', request)
        return Response({'liberado': float(liberado)}, status=status.HTTP_200_OK)


class AgregarItemsView(views.APIView):
    """
    POST /ventas/pedidos/<id>/items/
    Body: { "items": [ { "variante_id": 5, "cantidad": 2.88 }, ... ] }

    Suma productos a un pedido PENDIENTE, reservando solo lo que se agrega.
    Existe porque un cliente que vuelve a sumar cosas a un pedido ya armado
    obligaba a cancelarlo entero —liberando todo— y cargarlo de nuevo, con
    el riesgo de que en el medio otro vendedor se llevara la mercadería.

    Un producto que ya estaba en el pedido, al mismo precio, se suma a ese
    renglón en vez de duplicarlo: la nota del cliente tiene que decir 5
    cajas, no 3 y 2. Si el precio es otro (lo cambió la encargada), va en un
    renglón aparte para no reescribir el precio de lo ya acordado.

    Mismas reglas de precio que al crear: solo admin/encargada pueden fijar
    uno distinto al de catálogo. Si el pedido tenía un monto negociado, lo
    agregado se le suma a precio de lista: el descuento acordado era sobre
    lo que había, no sobre lo que viene.

    Todo o nada: si a un producto no le alcanza el stock, no se agrega
    ninguno.
    """
    permission_classes = [EsAdminOVendedor]

    @transaction.atomic
    def post(self, request, pk):
        from .models import StockInsuficienteError

        pedido = get_object_or_404(NotaPedido.objects.select_for_update(), pk=pk)

        if pedido.estado != NotaPedido.ESTADO_PENDIENTE or pedido.eliminado:
            return Response(
                {'error': 'Solo se pueden agregar productos a un pedido pendiente.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if request.user.rol == 'vendedor' and pedido.vendedor_id != request.user.id:
            return Response({'error': 'Solo podés modificar tus propios pedidos.'},
                            status=status.HTTP_403_FORBIDDEN)

        serializer = ItemPedidoWriteSerializer(
            data=request.data.get('items') or [], many=True)
        serializer.is_valid(raise_exception=True)
        if not serializer.validated_data:
            return Response({'error': 'Indicá al menos un producto.'},
                            status=status.HTTP_400_BAD_REQUEST)

        usuario = request.user
        puede_precio = (
            hasattr(usuario, 'puede_editar_precio_pedido')
            and usuario.puede_editar_precio_pedido()
        )

        agregado = 0
        errores = []
        for datos in serializer.validated_data:
            variante = datos['variante_id']
            precio = (datos.get('precio_unitario') or variante.precio_venta)                 if puede_precio else variante.precio_venta
            desc_item = datos.get('descuento_item', 0) if puede_precio else 0
            cantidad = datos['cantidad']

            item = None
            if not desc_item:
                item = pedido.items.filter(
                    variante=variante, precio_unitario=precio,
                    descuento_item=0).first()
            if item is not None:
                item.cantidad += cantidad
                item.save()
            else:
                item = ItemPedido.objects.create(
                    pedido=pedido, variante=variante, cantidad=cantidad,
                    precio_unitario=precio, descuento_item=desc_item,
                    observaciones=datos.get('observaciones', ''),
                )
            agregado += cantidad * precio - desc_item

            try:
                pedido.reservar_cantidad(variante, cantidad, usuario)
            except StockInsuficienteError as e:
                errores.extend(f'{err["sku"]}: {err["error"]}' for err in e.errores)

        if errores:
            transaction.set_rollback(True)
            return Response({'stock_insuficiente': errores},
                            status=status.HTTP_400_BAD_REQUEST)

        pedido.subtotal = sum(i.subtotal for i in pedido.items.all())
        pedido.total    = pedido.subtotal - pedido.descuento
        if pedido.total_ajustado is not None:
            pedido.total_ajustado += agregado
        pedido.save(update_fields=['subtotal', 'total', 'total_ajustado',
                                   'fecha_actualizacion'])

        _emitir_evento(pedido, 'pedido_actualizado', request)
        pedido = NotaPedidoDetailView()._get_pedido(pk)
        return Response(NotaPedidoReadSerializer(
            pedido, context={'request': request}).data)


# ════════════════════════════════════════════════════════
# PADRÓN DE CLIENTES (buscador por RUC + CRUD)
# ════════════════════════════════════════════════════════

class ClienteListCreateView(views.APIView):
    """
    GET  /ventas/clientes/?buscar=texto   → busca por razón social o RUC
    POST /ventas/clientes/                → crea un cliente
    """
    def get_permissions(self):
        return [EsAdminOVendedor()] if self.request.method == 'POST' else [TodosLosRoles()]

    def get(self, request):
        qs = Cliente.objects.filter(activo=True)
        buscar = request.query_params.get('buscar', '').strip()
        if buscar:
            from django.db.models import Q
            qs = qs.filter(Q(razon_social__icontains=buscar) | Q(ruc__icontains=buscar))
        # Materializar como lista (máximo 50) y contar sobre la lista, NO sobre
        # el queryset ya cortado (un slice no admite .count()).
        clientes = list(qs[:50])
        data = ClienteSerializer(clientes, many=True).data
        return Response({'results': data, 'count': len(data)})

    def post(self, request):
        s = ClienteSerializer(data=request.data)
        if not s.is_valid():
            return Response(s.errors, status=status.HTTP_400_BAD_REQUEST)
        return Response(ClienteSerializer(s.save()).data, status=status.HTTP_201_CREATED)


class ClienteDetailView(views.APIView):
    permission_classes = [EsAdminOVendedor]

    def get(self, request, pk):
        return Response(ClienteSerializer(get_object_or_404(Cliente, pk=pk)).data)

    def patch(self, request, pk):
        cliente = get_object_or_404(Cliente, pk=pk)
        s = ClienteSerializer(cliente, data=request.data, partial=True)
        if not s.is_valid():
            return Response(s.errors, status=status.HTTP_400_BAD_REQUEST)
        return Response(ClienteSerializer(s.save()).data)

    def delete(self, request, pk):
        cliente = get_object_or_404(Cliente, pk=pk)
        cliente.activo = False
        cliente.save(update_fields=['activo'])
        return Response({'detail': 'Cliente desactivado.'}, status=status.HTTP_200_OK)


# ════════════════════════════════════════════════════════
# Nota para el cliente, como documento descargable (PDF / Excel)
# ════════════════════════════════════════════════════════
class NotaPedidoDocumentoView(views.APIView):
    """
    GET /api/ventas/pedidos/<pk>/nota/?formato=pdf|xlsx&tipo=presupuesto|pedido

    Devuelve el pedido diagramado como la nota que el negocio ya usaba.
    Depósito queda afuera: el documento lleva precios y totales, y ese rol
    no ve montos en ningún lado del sistema.
    """
    permission_classes = [EsAdminOVendedor | EsAdminOCajero]

    def get(self, request, pk):
        pedido = get_object_or_404(
            NotaPedido.objects.select_related('vendedor', 'cliente')
                              .prefetch_related('items__variante__producto',
                                                'items__variante__acabado'),
            pk=pk,
        )
        formato = request.query_params.get('formato', 'pdf').lower()
        formato = 'xlsx' if formato in ('xlsx', 'excel') else 'pdf'
        tipo = request.query_params.get('tipo', nota_doc.TIPO_DEFECTO).lower()
        datos = nota_doc.datos_desde_pedido(pedido, tipo=tipo)
        return nota_doc.responder(datos, formato)
