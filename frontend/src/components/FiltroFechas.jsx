/**
 * Filtro "Desde / Hasta" de los listados de Caja (cobros) y Pedidos.
 *
 * Las fechas viajan como AAAA-MM-DD (lo que da un <input type="date">) en
 * `?desde=` / `?hasta=`; el backend corta el día en la hora de Asunción y
 * toma las dos puntas inclusive (config/filtro_fechas.py). Cualquiera de las
 * dos puede quedar vacía.
 */
import { CalendarDays, X } from 'lucide-react'

const C = {
  gold:'#B99C74', goldDark:'#8a7355', goldMuted:'rgba(185,156,116,0.10)',
  border:'#e8e4df', bg:'#ffffff', text:'#1a1714', textSec:'#6b6560', textMuted:'#9e9892',
}

/** Hoy en la hora del equipo (las tablets y PCs están en hora de Asunción). */
export function hoyIso() {
  const d = new Date()
  const dos = (n) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${dos(d.getMonth() + 1)}-${dos(d.getDate())}`
}

/**
 * Parámetros para la API: omite lo vacío y, si quedaron al revés (se puede
 * tipear a mano por encima del min/max), los da vuelta en vez de mandar un
 * rango que el backend rechazaría.
 */
export function paramsFechas({ desde, hasta }) {
  let d = desde || '', h = hasta || ''
  if (d && h && d > h) [d, h] = [h, d]
  return { ...(d ? { desde: d } : {}), ...(h ? { hasta: h } : {}) }
}

export default function FiltroFechas({ desde, hasta, onCambio, compacto = false }) {
  const activo = Boolean(desde || hasta)
  const hoy = hoyIso()
  const esHoy = desde === hoy && hasta === hoy

  const estiloInput = (valor) => ({
    height: compacto ? '30px' : '38px',
    width: '100%', minWidth: 0,
    padding: compacto ? '0 6px' : '0 8px',
    border: `1px solid ${valor ? C.gold : C.border}`,
    borderRadius: compacto ? '7px' : '9px',
    fontSize: compacto ? '11.5px' : '13px',
    color: valor ? C.text : C.textMuted, background: C.bg, outline: 'none',
  })

  const etiqueta = {
    fontSize: compacto ? '10px' : '10.5px', color: C.textMuted,
    textTransform: 'uppercase', letterSpacing: '0.05em', marginBottom: '2px',
  }

  const botonChico = (marcado) => ({
    height: compacto ? '26px' : '38px',
    padding: compacto ? '0 8px' : '0 12px',
    borderRadius: compacto ? '6px' : '9px',
    fontSize: compacto ? '11px' : '12.5px', cursor: 'pointer', whiteSpace: 'nowrap',
    border: `1px solid ${marcado ? C.gold : C.border}`,
    background: marcado ? C.goldMuted : C.bg,
    color: marcado ? C.goldDark : C.textSec,
    fontWeight: marcado ? '600' : '400',
    display: 'flex', alignItems: 'center', gap: '4px',
  })

  const campos = (
    <>
      <label style={{ flex: 1, minWidth: 0 }}>
        <div style={etiqueta}>Desde</div>
        <input type="date" value={desde || ''} max={hasta || undefined}
          aria-label="Desde"
          onChange={e => onCambio({ desde: e.target.value, hasta })}
          style={estiloInput(desde)} />
      </label>
      <label style={{ flex: 1, minWidth: 0 }}>
        <div style={etiqueta}>Hasta</div>
        <input type="date" value={hasta || ''} min={desde || undefined}
          aria-label="Hasta"
          onChange={e => onCambio({ desde, hasta: e.target.value })}
          style={estiloInput(hasta)} />
      </label>
    </>
  )

  const botones = (
    <>
      <button type="button" onClick={() => onCambio({ desde: hoy, hasta: hoy })}
        style={botonChico(esHoy)} title="Solo lo de hoy">
        {!compacto && <CalendarDays size={14} />} Hoy
      </button>
      {activo && (
        <button type="button" onClick={() => onCambio({ desde: '', hasta: '' })}
          style={botonChico(false)} title="Quitar el filtro de fechas">
          <X size={compacto ? 12 : 14} /> {compacto ? 'Quitar fechas' : 'Quitar'}
        </button>
      )}
    </>
  )

  // En la columna de caja (≈300 px) no entran las dos fechas y los botones
  // en una línea: van en dos.
  if (compacto) {
    return (
      <div style={{ marginBottom: '8px' }}>
        <div style={{ display: 'flex', gap: '6px' }}>{campos}</div>
        <div style={{ display: 'flex', gap: '4px', marginTop: '5px' }}>{botones}</div>
      </div>
    )
  }

  return (
    <div style={{ display: 'flex', gap: '8px', alignItems: 'flex-end' }}>
      <div style={{ display: 'flex', gap: '8px', width: '290px' }}>{campos}</div>
      {botones}
    </div>
  )
}
