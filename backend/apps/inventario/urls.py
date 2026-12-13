from django.urls import path
from .views import (
    ConsultaRapidaStockView, StockListView, AjusteStockView,
    MovimientoStockListView, ReservasVigentesView, EliminarAjusteView,
)

urlpatterns = [
    path('consulta/',    ConsultaRapidaStockView.as_view(),  name='stock-consulta-rapida'),
    path('stock/',       StockListView.as_view(),            name='stock-list'),
    path('ajustes/',     AjusteStockView.as_view(),          name='stock-ajuste'),
    path('ajustes/<int:pk>/', EliminarAjusteView.as_view(),  name='stock-ajuste-eliminar'),
    path('movimientos/', MovimientoStockListView.as_view(),  name='stock-movimientos'),
    path('reservas/',    ReservasVigentesView.as_view(),     name='stock-reservas'),
]
