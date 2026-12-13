"""
App: caja
Sesiones de caja, pagos y cierre
"""
import decimal

from django.db import models
from django.conf import settings
from django.core.validators import MinValueValidator


class SesionCaja(models.Model):
    """Apertura y cierre de caja por turno"""
    ESTADO_ABIERTA = 'abierta'
    ESTADO_CERRADA = 'cerrada'

    cajero = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='sesiones_caja'
    )
    estado = models.CharField(
        max_length=10,
        choices=[(ESTADO_ABIERTA, 'Abierta'), (ESTADO_CERRADA, 'Cerrada')],
        default=ESTADO_ABIERTA
    )
    monto_apertura = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    monto_cierre = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    observaciones_cierre = models.TextField(blank=True)

    fecha_apertura = models.DateTimeField(auto_now_add=True)
    fecha_cierre = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'sesiones_caja'
        ordering = ['-fecha_apertura']
        verbose_name = 'Sesión de caja'
        verbose_name_plural = 'Sesiones de caja'
        constraints = [
            models.UniqueConstraint(
                fields=['cajero'],
                condition=models.Q(estado='abierta'),
                name='unique_sesion_abierta_por_cajero',
            ),
        ]

    def __str__(self):
        return f'Caja {self.cajero} — {self.fecha_apertura.strftime("%d/%m/%Y %H:%M")} ({self.estado})'

    @property
    def total_ventas(self):
        return self.pagos.filter(
            estado=Pago.ESTADO_CONFIRMADO
        ).aggregate(
            total=models.Sum('monto')
        )['total'] or 0


class Pago(models.Model):
    """Pago asociado a una nota de pedido"""
    MEDIO_EFECTIVO = 'efectivo'
    MEDIO_TARJETA_DEBITO = 'debito'
    MEDIO_TARJETA_CREDITO = 'credito'
    MEDIO_TRANSFERENCIA = 'transferencia'
    MEDIO_CHEQUE = 'cheque'
    # Tarjeta cobrada leyendo un QR (con la app del banco o de la
    # procesadora) en vez de pasarla por la terminal. Para el SIFEN siguen
    # siendo tarjeta de débito / crédito — ver codigos.MEDIO_PAGO.
    MEDIO_QR_DEBITO = 'qr_debito'
    MEDIO_QR_CREDITO = 'qr_credito'
    # Transferencia instantánea brasileña: el cliente paga en reales desde su
    # banco y el local recibe guaraníes. Para el SIFEN es una transferencia.
    MEDIO_PIX = 'pix'
    # Cobro con más de un medio distinto (cheque + efectivo, …). No es un
    # medio en sí: el detalle está en las líneas (`PagoMedio`), que es lo que
    # suman el cierre, el arqueo y los reportes por medio.
    MEDIO_MIXTO = 'mixto'

    MEDIOS = [
        (MEDIO_EFECTIVO, 'Efectivo'),
        (MEDIO_TARJETA_DEBITO, 'Tarjeta de débito'),
        (MEDIO_TARJETA_CREDITO, 'Tarjeta de crédito'),
        (MEDIO_TRANSFERENCIA, 'Transferencia bancaria'),
        (MEDIO_CHEQUE, 'Cheque'),
        (MEDIO_QR_DEBITO, 'QR Débito'),
        (MEDIO_QR_CREDITO, 'QR Crédito'),
        (MEDIO_PIX, 'PIX'),
    ]
    MEDIOS_Y_MIXTO = MEDIOS + [(MEDIO_MIXTO, 'Pago mixto')]

    ESTADO_PENDIENTE = 'pendiente'
    ESTADO_CONFIRMADO = 'confirmado'
    ESTADO_ANULADO = 'anulado'

    ESTADOS = [
        (ESTADO_PENDIENTE, 'Pendiente'),
        (ESTADO_CONFIRMADO, 'Confirmado'),
        (ESTADO_ANULADO, 'Anulado'),
    ]

    pedido = models.ForeignKey(
        'ventas.NotaPedido',
        on_delete=models.PROTECT,
        related_name='pagos'
    )
    sesion_caja = models.ForeignKey(
        SesionCaja,
        on_delete=models.PROTECT,
        related_name='pagos'
    )
    cajero = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='pagos_procesados'
    )

    # El medio del cobro si fue uno solo (aunque sean varios cheques), o
    # 'mixto'. Para saber cuánto entró por cada medio hay que leer las
    # líneas (`medios`), no este campo.
    medio_pago = models.CharField(max_length=20, choices=MEDIOS_Y_MIXTO)
    monto = models.DecimalField(max_digits=14, decimal_places=2, validators=[MinValueValidator(0)])
    monto_recibido = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    vuelto = models.DecimalField(max_digits=14, decimal_places=2, default=0)

    descuento_porcentaje = models.DecimalField(
        max_digits=5, decimal_places=2, default=0,
        validators=[MinValueValidator(0)],
        help_text='Descuento porcentual aplicado en caja (0-100).'
    )
    monto_sin_descuento = models.DecimalField(
        max_digits=14, decimal_places=2, null=True, blank=True,
        help_text='Monto del pedido antes de aplicar el descuento de caja.'
    )

    estado = models.CharField(max_length=15, choices=ESTADOS, default=ESTADO_PENDIENTE)
    # 'T-<AAAAMMDDhhmmss>-<pedido_id>': 17 caracteres fijos + el id del
    # pedido. Hasta el 09/12/2026 la columna era de 20, así que desde el
    # pedido 1000 el número no entraba y PostgreSQL rechazaba TODOS los
    # cobros ("value too long for type character varying(20)"). 32 alcanza
    # para cualquier id entero.
    numero_ticket = models.CharField(max_length=32, blank=True)
    referencia_externa = models.CharField(
        max_length=100, blank=True,
        help_text='Nro de autorización de tarjeta, nro de transferencia, etc.'
    )

    # ── Datos del comprobante ──────────────────────────────────
    # Antes de esto, "ticket" vs "factura" y los datos del cliente (RUC,
    # razón social...) solo vivían de paso en la request de ConfirmarPago:
    # se usaban para armar el papel impreso en el momento y se perdían. Sin
    # DocumentoElectronico real (SIFEN_HABILITADO=False, el caso de hoy),
    # reimprimir un pago viejo no tenía de dónde sacar esos datos — salía
    # siempre como ticket, aunque se hubiera cobrado como factura. Quedan
    # acá para que ReimprimirTicketView pueda reconstruir el comprobante
    # correcto y para poder buscar cobros por RUC.
    COMPROBANTE_TICKET = 'ticket'
    COMPROBANTE_FACTURA = 'factura'
    TIPOS_COMPROBANTE = [
        (COMPROBANTE_TICKET, 'Ticket'),
        (COMPROBANTE_FACTURA, 'Factura'),
    ]
    tipo_comprobante = models.CharField(
        max_length=10, choices=TIPOS_COMPROBANTE, default=COMPROBANTE_TICKET,
    )
    cliente_ruc = models.CharField(max_length=30, blank=True, db_index=True)
    cliente_razon_social = models.CharField(max_length=200, blank=True)
    cliente_telefono = models.CharField(max_length=30, blank=True)
    cliente_direccion = models.CharField(max_length=255, blank=True)
    # Correo del receptor. No es un dato de contacto más: es el campo D216
    # (`dEmailRec`) del documento electrónico, por el que el comprobante le
    # llega al cliente una vez que la facturación electrónica esté en marcha.
    # 80 caracteres es el máximo que fija el Manual V150 para ese campo — no
    # el largo de un EmailField cualquiera. Ver codigos.validar_email_receptor.
    cliente_email = models.EmailField(max_length=80, blank=True)
    condicion_venta = models.CharField(max_length=20, blank=True, default='Contado')

    fecha = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'pagos'
        ordering = ['-fecha']
        verbose_name = 'Pago'
        verbose_name_plural = 'Pagos'

    def save(self, *args, **kwargs):
        if not self.numero_ticket:
            from django.utils import timezone
            ts = timezone.now().strftime('%Y%m%d%H%M%S')
            self.numero_ticket = f'T-{ts}-{self.pedido_id}'
        if self.monto_recibido and self.medio_pago == self.MEDIO_EFECTIVO:
            self.vuelto = max(0, self.monto_recibido - self.monto)
        nuevo = self._state.adding
        super().save(*args, **kwargs)

        # Un cobro de un solo medio tiene una sola línea, y se arma sola: así
        # todo lo que crea un `Pago` sin saber de líneas (el cobro de un
        # cambio, los tests) queda igual de bien sumado en el cierre y los
        # reportes. RegistrarPagoView, que sí las conoce, avisa con
        # `_lineas_explicitas` para cargarlas ella.
        if (nuevo and self.medio_pago != self.MEDIO_MIXTO
                and not getattr(self, '_lineas_explicitas', False)):
            PagoMedio.objects.create(
                pago=self, medio=self.medio_pago, monto=self.monto,
                monto_recibido=self.monto_recibido, vuelto=self.vuelto,
                referencia_externa=self.referencia_externa)

    @property
    def documento_electronico(self):
        """
        La factura electrónica de este cobro, si se emitió.

        Existe para que el resto del sistema siga hablando de "el documento
        electrónico del pago" en singular, que es como se lo piensa: un cobro
        se factura una sola vez. La relación por debajo es de varios porque
        además puede colgar una nota de crédito, que es otro documento sobre
        el mismo cobro — pero cuando alguien pide "el documento" de una venta
        se refiere a su factura.
        """
        from apps.facturacion.codigos import TIPO_DE_FACTURA
        return self.documentos_electronicos.filter(
            tipo_documento=TIPO_DE_FACTURA).first()

    @property
    def nota_credito(self):
        """La nota de crédito que anula o corrige esta venta, si existe."""
        from apps.facturacion.codigos import TIPO_DE_NOTA_CREDITO
        return self.documentos_electronicos.filter(
            tipo_documento=TIPO_DE_NOTA_CREDITO).first()

    def __str__(self):
        return f'Pago {self.numero_ticket} — {self.get_medio_pago_display()} — {self.monto}'


class PagoMedio(models.Model):
    """
    Una línea de un cobro: cuánto se pagó con qué medio.

    Existe para el pago mixto —parte en cheque, parte en efectivo— y para
    cobrar con más de un cheque. Un cobro sigue siendo **un** `Pago` (un
    ticket, una factura): el SIFEN pide justamente eso, un documento con
    varias entregas (grupo E605), y las devoluciones, la reimpresión y la
    remisión siguen hablando de "el cobro" de una venta.

    Cada cheque y cada tarjeta es una línea propia, con sus datos colgando de
    ella (`datos_cheque` / `datos_tarjeta`): dos cheques son dos papeles con
    dos números, y en la factura dos entregas.

    `monto` es lo que la línea imputa a la venta. En efectivo, lo entregado
    de más es `monto_recibido` y vuelve como `vuelto`; las líneas suman
    siempre el `Pago.monto`. Todo lo que suma "por medio" (cierre, arqueo,
    KPI) suma estas líneas.
    """
    pago = models.ForeignKey(Pago, on_delete=models.CASCADE, related_name='medios')
    medio = models.CharField(max_length=20, choices=Pago.MEDIOS)
    monto = models.DecimalField(max_digits=14, decimal_places=2,
                                validators=[MinValueValidator(0)])
    monto_recibido = models.DecimalField(max_digits=14, decimal_places=2,
                                         null=True, blank=True)
    vuelto = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    referencia_externa = models.CharField(max_length=100, blank=True)

    class Meta:
        db_table = 'caja_pago_medios'
        ordering = ['id']
        verbose_name = 'Medio de un cobro'
        verbose_name_plural = 'Medios de un cobro'

    def __str__(self):
        return f'{self.get_medio_display()} {self.monto} — {self.pago.numero_ticket}'

    @property
    def descripcion_corta(self) -> str:
        """'Cheque 00012345 — Banco Itaú' — lo que va en el ticket."""
        datos = getattr(self, 'datos_cheque', None)
        if datos is not None:
            return f'Cheque {datos.descripcion_corta}'
        return self.get_medio_display()


def _linea_libre(pago, relacion):
    """
    La línea del cobro a la que engancharse cuando un cheque o una tarjeta se
    crean con `pago=` y sin `linea=` (la forma de antes del pago mixto, que
    siguen usando los tests y cualquier código viejo): la primera línea de un
    medio compatible que todavía no tenga datos.
    """
    from apps.facturacion import codigos
    for linea in pago.medios.all():
        if hasattr(linea, relacion):
            continue
        codigo = codigos.codigo_medio_pago(linea.medio)
        if relacion == 'datos_cheque' and codigo in codigos.MEDIOS_CON_CHEQUE:
            return linea
        if relacion == 'datos_tarjeta' and codigo in codigos.MEDIOS_CON_TARJETA:
            return linea
    return None


class DatosTarjeta(models.Model):
    """
    Datos del cobro con tarjeta, tal como los pide el SIFEN.

    Existe por una razón concreta: el grupo E620 (`gPagTarCD`) del Manual
    Técnico **se activa obligatoriamente** cuando el medio de pago es tarjeta
    de crédito o débito. Sin al menos la denominación de la tarjeta, el
    documento electrónico de esa venta vuelve rechazado.

    Va en una tabla aparte y no en columnas de `Pago` porque solo aplica a
    una parte de los cobros, y porque así se puede preguntar directamente
    cuáles son los cobros con tarjeta a los que les falta el dato.

    Los datos salen de la terminal POS: o los copia la cajera del voucher, o
    los manda la terminal si algún día se integra (ver apps/caja/pos.py). El
    modelo es el mismo en los dos casos.
    """
    pago = models.ForeignKey(
        Pago, on_delete=models.CASCADE, related_name='tarjetas')
    # La línea del cobro que pagó esta tarjeta. Con pago mixto puede haber
    # más de una tarjeta por cobro, y cada una es una entrega aparte en la
    # factura.
    linea = models.OneToOneField(
        PagoMedio, on_delete=models.CASCADE, null=True, blank=True,
        related_name='datos_tarjeta')

    # ── Obligatorios para el SIFEN ───────────────────────────────────────
    denominacion = models.PositiveSmallIntegerField(
        help_text='Código E621: 1 Visa, 2 Mastercard, 3 Amex, 4 Maestro, '
                  '5 Panal, 6 Cabal, 99 Otra.')
    denominacion_descripcion = models.CharField(
        max_length=20, blank=True,
        help_text='Solo para denominación 99: el nombre real de la tarjeta.')
    forma_procesamiento = models.PositiveSmallIntegerField(
        default=1, help_text='Código E626: 1 POS, 2 pago electrónico, 9 otro.')

    # ── Opcionales para el SIFEN, útiles para conciliar ──────────────────
    codigo_autorizacion = models.CharField(
        max_length=10, blank=True,
        help_text='El que imprime el voucher de la terminal.')
    titular = models.CharField(max_length=30, blank=True)
    ultimos_digitos = models.CharField(
        max_length=4, blank=True,
        help_text='Los últimos cuatro de la tarjeta. Nunca el número entero: '
                  'guardarlo completo sería un problema de seguridad y el '
                  'SIFEN tampoco lo pide.')
    procesadora_ruc = models.CharField(max_length=20, blank=True)
    procesadora_razon_social = models.CharField(max_length=60, blank=True)
    numero_boleta = models.CharField(
        max_length=30, blank=True,
        help_text='Número del voucher, para cruzar con el resumen de la '
                  'procesadora al cierre.')

    origen = models.CharField(
        max_length=20, default='manual',
        help_text='Qué terminal produjo estos datos (manual, simulada, o el '
                  'driver de la procesadora).')
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'caja_datos_tarjeta'
        verbose_name = 'Datos de tarjeta'
        verbose_name_plural = 'Datos de tarjeta'

    def __str__(self):
        cola = f' ****{self.ultimos_digitos}' if self.ultimos_digitos else ''
        return f'{self.descripcion_sifen}{cola} — {self.pago.numero_ticket}'

    def save(self, *args, **kwargs):
        if self.linea_id is None and self.pago_id:
            self.linea = _linea_libre(self.pago, 'datos_tarjeta')
        super().save(*args, **kwargs)

    @property
    def descripcion_sifen(self) -> str:
        """Descripción del campo E622, coherente con el código E621."""
        from apps.facturacion import codigos
        return codigos.descripcion_tarjeta(
            self.denominacion, self.denominacion_descripcion)


class DatosCheque(models.Model):
    """
    Datos del cobro con cheque: qué papel recibió la caja.

    Existe por dos motivos que apuntan al mismo lado. El primero es fiscal:
    el grupo E630 (`gPagCheq`) del Manual Técnico **se activa
    obligatoriamente** cuando el medio de pago es cheque, y sus dos campos
    —número y banco emisor— son de ocurrencia 1-1. Sin ellos el documento
    electrónico de esa venta vuelve rechazado.

    El segundo es del negocio, y rige aunque el SIFEN esté apagado: a
    diferencia de la tarjeta —donde la terminal ya autorizó el cobro y el
    voucher queda impreso—, un cheque es una promesa de pago. Si la caja no
    anota de qué banco es y qué número tiene, el local se queda con un papel
    que después no puede cruzar contra nada. Por eso los dos campos se
    exigen siempre, no solo al facturar.

    Va en una tabla aparte, igual que `DatosTarjeta` y por la misma razón:
    solo aplica a una parte de los cobros.
    """
    pago = models.ForeignKey(
        Pago, on_delete=models.CASCADE, related_name='cheques')
    # Cada cheque es una línea del cobro: así se cobra con dos cheques, o
    # con un cheque y el resto en efectivo.
    linea = models.OneToOneField(
        PagoMedio, on_delete=models.CASCADE, null=True, blank=True,
        related_name='datos_cheque')

    # ── Obligatorios para el SIFEN ───────────────────────────────────────
    numero = models.CharField(
        max_length=8,
        help_text='Campo E631: ocho dígitos, completados con ceros a la '
                  'izquierda. Se normaliza al guardar.')
    banco = models.CharField(
        max_length=20,
        help_text='Campo E632: banco emisor, de 4 a 20 caracteres. El '
                  'mínimo es del SIFEN, así que va el nombre y no la sigla.')

    # ── Del negocio, no del SIFEN ────────────────────────────────────────
    titular = models.CharField(
        max_length=60, blank=True,
        help_text='A nombre de quién está librado el cheque.')
    fecha_cobro = models.DateField(
        null=True, blank=True,
        help_text='Fecha a partir de la cual el cheque se puede cobrar. '
                  'Vacío = a la vista. Cargada = cheque diferido, que no es '
                  'plata en el cajón todavía.')

    fecha_creacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'caja_datos_cheque'
        verbose_name = 'Datos de cheque'
        verbose_name_plural = 'Datos de cheque'

    def __str__(self):
        return f'Cheque {self.numero} — {self.banco} — {self.pago.numero_ticket}'

    def save(self, *args, **kwargs):
        from apps.facturacion import codigos
        self.numero = codigos.numero_cheque_sifen(self.numero)
        if self.linea_id is None and self.pago_id:
            self.linea = _linea_libre(self.pago, 'datos_cheque')
        super().save(*args, **kwargs)

    @property
    def es_diferido(self) -> bool:
        """¿El cheque todavía no se puede depositar?"""
        from django.utils import timezone
        return bool(self.fecha_cobro and self.fecha_cobro > timezone.localdate())

    @property
    def descripcion_corta(self) -> str:
        """Una línea para el ticket y las pantallas: 'Nro — Banco'."""
        texto = f'{self.numero} — {self.banco}'
        if self.fecha_cobro:
            texto += f' (al {self.fecha_cobro.strftime("%d/%m/%Y")})'
        return texto


class Devolucion(models.Model):
    """
    El cliente trae de vuelta mercadería de una venta ya cobrada.

    Cubre tres casos que en el mostrador son uno solo:

      · **Devolución sin cambio** — vuelve la mercadería; no sale plata de
        la caja.
      · **Cambio por algo que vale más** — lo que trae queda como crédito a
        favor del pedido nuevo (`pedido_cambio`) y se cobra solo la
        diferencia, en un `Pago` normal (`pago_cambio`) cuyo monto ya viene
        neto del crédito.
      · **Cambio por algo que vale menos** — el pedido nuevo se da por pagado
        con el crédito (su `Pago` es de 0) y el sobrante queda para el local.

    **El local no devuelve dinero** desde el 13/12/2026. Así, en cualquiera
    de los tres, la suma de los cobros es lo que realmente entró al negocio,
    y ningún reporte tiene que conocer el crédito para cuadrar.
    `monto_reintegro`/`medio_reintegro` son de antes de esa fecha: quedan con
    lo que se registró entonces, pero nada los escribe ni los lee.

    El crédito sale de lo que **se cobró** por cada ítem, no de su precio de
    lista: si la venta tuvo descuento en caja o precio negociado, devolver al
    precio de lista le daría al cliente más de lo que pagó. Ver
    apps/caja/devoluciones.py.

    Mientras no exista la nota de crédito parcial, una venta con factura
    electrónica viva no se puede devolver por acá: el SIFEN seguiría teniendo
    la venta entera. Ver `devoluciones.validar_fiscal`.
    """
    MOTIVO_CAMBIO            = 'cambio'
    MOTIVO_ESTADO_INADECUADO = 'estado_inadecuado'
    MOTIVO_OTRO              = 'otro'
    MOTIVOS = [
        (MOTIVO_CAMBIO,            'Cambio de producto'),
        (MOTIVO_ESTADO_INADECUADO, 'Devolución por estado inadecuado'),
        (MOTIVO_OTRO,              'Otro motivo'),
    ]

    numero = models.CharField(max_length=20, unique=True)
    pago_original = models.ForeignKey(
        Pago, on_delete=models.PROTECT, related_name='devoluciones',
        help_text='El cobro de la venta de la que vuelve la mercadería.')
    sesion_caja = models.ForeignKey(
        SesionCaja, on_delete=models.PROTECT, related_name='devoluciones',
        help_text='El turno por el que se movió la plata, no el de la venta.')
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        related_name='devoluciones_registradas')

    motivo = models.CharField(max_length=20, choices=MOTIVOS)
    motivo_detalle = models.CharField(
        max_length=200, blank=True,
        help_text='Obligatorio con "Otro motivo"; opcional en el resto.')
    observaciones = models.TextField(blank=True)

    total_credito = models.DecimalField(
        max_digits=14, decimal_places=2,
        help_text='Lo que vale, a precio cobrado, la mercadería que volvió.')

    pedido_cambio = models.OneToOneField(
        'ventas.NotaPedido', on_delete=models.PROTECT,
        null=True, blank=True, related_name='devolucion_de_cambio',
        help_text='Lo que el cliente se lleva a cambio, si se lleva algo.')
    pago_cambio = models.OneToOneField(
        Pago, on_delete=models.PROTECT,
        null=True, blank=True, related_name='devolucion_aplicada',
        help_text='El cobro del pedido de cambio, ya neto del crédito.')

    # Histórico, hasta el 13/12/2026: el local ya no devuelve dinero. Nada
    # escribe ni lee estas dos columnas; quedan por los registros viejos.
    monto_reintegro = models.DecimalField(
        max_digits=14, decimal_places=2, default=0,
        validators=[MinValueValidator(0)],
        help_text='Lo que salió de la caja hacia el cliente.')
    medio_reintegro = models.CharField(
        max_length=20, choices=Pago.MEDIOS, blank=True)

    fecha = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'caja_devoluciones'
        ordering = ['-fecha']
        verbose_name = 'Devolución'
        verbose_name_plural = 'Devoluciones'

    def __str__(self):
        return f'{self.numero} — {self.get_motivo_display()} — {self.total_credito}'

    def save(self, *args, **kwargs):
        if not self.numero:
            from django.utils import timezone
            hoy = timezone.now()
            correlativo = Devolucion.objects.filter(
                fecha__year=hoy.year, fecha__month=hoy.month).count() + 1
            prefijo = f'DEV-{hoy.strftime("%Y%m")}-'
            while Devolucion.objects.filter(
                    numero=f'{prefijo}{correlativo:04d}').exists():
                correlativo += 1
            self.numero = f'{prefijo}{correlativo:04d}'
        super().save(*args, **kwargs)

    @property
    def credito_aplicado(self):
        """
        La parte del crédito que se usó para pagar el pedido de cambio: lo que
        vale lo que se llevó menos lo que puso de su bolsillo. Si el crédito
        era mayor, el sobrante quedó para el local y no cuenta: si después
        devuelve lo que se llevó, se le reconoce lo que vale eso, no lo que
        valía lo primero.
        """
        if self.pago_cambio_id is None:
            return decimal.Decimal('0')
        pago = self.pago_cambio
        return min(self.total_credito, pago.monto_sin_descuento - pago.monto)

    @property
    def motivo_texto(self):
        if self.motivo_detalle:
            return f'{self.get_motivo_display()}: {self.motivo_detalle}'
        return self.get_motivo_display()


class ItemDevolucion(models.Model):
    """Una línea de la venta original que volvió, total o parcialmente."""
    devolucion = models.ForeignKey(
        Devolucion, on_delete=models.CASCADE, related_name='items')
    item_pedido = models.ForeignKey(
        'ventas.ItemPedido', on_delete=models.PROTECT,
        related_name='devoluciones')
    variante = models.ForeignKey(
        'productos.Variante', on_delete=models.PROTECT,
        related_name='items_devueltos')
    cantidad = models.DecimalField(max_digits=10, decimal_places=4)
    monto = models.DecimalField(
        max_digits=14, decimal_places=2,
        help_text='Crédito por esta línea, a precio cobrado.')
    reingresa_stock = models.BooleanField(
        default=True,
        help_text='False para mercadería dañada: vuelve al local pero no al '
                  'stock vendible, o el showroom ofrecería piezas rotas.')

    class Meta:
        db_table = 'caja_items_devolucion'
        verbose_name = 'Ítem devuelto'
        verbose_name_plural = 'Ítems devueltos'

    def __str__(self):
        return f'{self.variante} × {self.cantidad} = {self.monto}'


class ComisionBancaria(models.Model):
    """
    Lo que el banco o la procesadora se queda de cada cobro con un medio
    bancario (tarjeta, QR, PIX), con la fecha desde la que rige.

    La propietaria lo vio en la liquidación del banco: de un cobro por QR
    crédito de Gs. 2.778.000 llegaron 2.633.291, porque además de la comisión
    (3 %) descuentan el IVA de esa comisión (10 %), una retención de renta
    (1 % del cobro) y una retención de IVA (10 % del IVA que trae el cobro,
    o sea 1/110). La cuenta está en `apps/caja/comisiones.py`.

    Una tasa no se edita: cuando el banco la cambia se carga otra con su
    `vigente_desde`. Así un cobro de hace tres meses se sigue calculando con
    la tasa de entonces, y la ganancia de ese mes no cambia sola.
    """
    medio = models.CharField(max_length=20, choices=Pago.MEDIOS)
    vigente_desde = models.DateField()
    porcentaje = models.DecimalField(
        max_digits=6, decimal_places=3, validators=[MinValueValidator(0)],
        help_text='Comisión del banco, en % del cobro.')
    iva_aparte = models.BooleanField(
        default=True,
        help_text='True = "x % + IVA": el banco cobra además el 10 % de IVA sobre '
                  'la comisión. False = el porcentaje ya trae el IVA adentro.')
    retencion_renta = models.DecimalField(
        max_digits=6, decimal_places=3, default=1, validators=[MinValueValidator(0)],
        help_text='Retención de renta, en % del cobro.')
    retencion_iva = models.DecimalField(
        max_digits=6, decimal_places=3, default=10, validators=[MinValueValidator(0)],
        help_text='Retención de IVA, en % del IVA incluido en el cobro (cobro / 11).')
    registrada_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, blank=True, related_name='+')
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'caja_comisiones_bancarias'
        ordering = ['medio', '-vigente_desde']
        verbose_name = 'Comisión bancaria'
        verbose_name_plural = 'Comisiones bancarias'
        constraints = [
            models.UniqueConstraint(fields=['medio', 'vigente_desde'],
                                    name='unique_comision_medio_vigencia'),
        ]

    def __str__(self):
        iva = ' + IVA' if self.iva_aparte else ''
        return (f'{self.get_medio_display()}: {self.porcentaje.normalize()} %{iva} '
                f'desde {self.vigente_desde:%d/%m/%Y}')
