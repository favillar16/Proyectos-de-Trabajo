"""
La notebook espejo no registra ventas, cobros ni movimientos de stock.

La notebook de la propietaria corre el backend sobre una copia de la base del
servidor que el sync **reemplaza entera** cada 5 minutos (`pg_dump` → `psql`,
docs/sync_notebook.md). Solo el catálogo vuelve al servidor
(docs/sync_bidireccional.md): un cobro, un pedido o un ajuste de stock
guardado ahí desaparece en el sync siguiente, y el servidor nunca se entera.

Hasta el 13/12/2026 nada lo impedía. El 10/12 daphne no arrancó en el
servidor (Smart App Control) y las PCs que buscaron servidor ese día dieron
con la notebook y se quedaron con ella: cobraban contra el espejo, y el
ticket fallaba porque la notebook no tiene la térmica. El arreglo de fondo
está en el frontend (`services/servidor.js` ya no acepta la notebook como
servidor); esto es la segunda barrera, para que si vuelve a pasar el error
sea un mensaje claro y no una venta que se pierde en silencio.

Solo actúa con `NODO_ROL=notebook`. En el servidor no hace nada.
"""
from django.conf import settings
from django.http import JsonResponse

# Lo que es del servidor y no se sincroniza. El catálogo (productos, costos)
# y el sync quedan libres: son justamente lo que la notebook sí puede editar.
PREFIJOS_DEL_SERVIDOR = (
    '/api/v1/caja/',
    '/api/v1/ventas/',
    '/api/v1/inventario/',
    '/api/v1/facturacion/',
)
METODOS_DE_LECTURA = ('GET', 'HEAD', 'OPTIONS')

MENSAJE = (
    'Este equipo es la notebook espejo ({nombre}): acá no se registran cobros, '
    'pedidos ni movimientos de stock, porque se borrarían en la próxima '
    'sincronización. Abrí el sistema desde el servidor del local.'
)


class SoloLecturaEnNotebook:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if (settings.NODO.get('rol') == 'notebook'
                and request.method not in METODOS_DE_LECTURA
                and request.path.startswith(PREFIJOS_DEL_SERVIDOR)):
            return JsonResponse(
                {'error': MENSAJE.format(nombre=settings.NODO.get('nombre', ''))},
                status=403)
        return self.get_response(request)
