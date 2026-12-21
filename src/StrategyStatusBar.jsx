import { useEffect, useState } from 'react'
import { apiFetch } from './api'

// One line under the India chart: what the auto-strategy is doing now (backend
// /api/strategy-status <- storesupportzone.py's strategy_status.json), polled every 5s.
// `index`: the chart's index (NIFTY/BANKNIFTY/SENSEX) or null -> every enabled index.
export default function StrategyStatusBar({ index }) {
  const [s, setS] = useState(null)

  useEffect(() => {
    let alive = true
    const load = () => apiFetch('/api/strategy-status')
      .then((r) => r.json()).then((d) => alive && setS(d)).catch(() => {})
    load()
    const id = setInterval(load, 5000)
    return () => { alive = false; clearInterval(id) }
  }, [])

  if (!s) return null
  const shown = index ? [index] : (s.enabled?.length ? s.enabled : Object.keys(s.indexes || {}))
  const stale = s.age_s == null || s.age_s > 150 || !s.bots?.storesupportzone
  const m = s.mode || {}
  const sep = <span style={{ color: '#434651' }}> · </span>
  const on = (v) => <b style={{ color: v ? '#26a69a' : '#787b86' }}>{v ? 'ON' : 'OFF'}</b>

  return (
    <div style={{ borderTop: '1px solid #2a2e39', padding: '4px 10px', fontSize: 12, color: '#b2b5be', background: '#131722', display: 'flex', flexWrap: 'wrap', gap: '2px 14px', alignItems: 'center' }}>
      {stale ? (
        <span style={{ color: '#ef5350' }}>
          🤖 strategy not updating{!s.bots?.storesupportzone ? ' (bot not running)' : s.age_s != null ? ` (last ${Math.round(s.age_s / 60)} min ago)` : ''}
        </span>
      ) : shown.map((ix) => (
        <span key={ix}>🤖 <b style={{ color: '#d1d4dc' }}>{ix}</b> {s.indexes?.[ix]?.text || 'no update yet'}
          <span style={{ color: '#787b86' }}> {s.indexes?.[ix]?.ts?.slice(11, 16)}</span></span>
      ))}
      <span>
        Mode <b style={{ color: m.withmoney ? '#ef5350' : '#f0b90b' }}>{m.withmoney ? 'LIVE' : 'PAPER'}</b>
        {sep}auto {on(m.auto_place_order)}{sep}ask {on(m.confirm_orders)}
        {sep}exit bot {s.bots?.store_exit ? '✓' : <b style={{ color: '#ef5350' }}>✗</b>}
        {sep}open {s.open?.length || 0}
      </span>
      {shown.filter((ix) => s.market?.[ix]).map((ix) => (
        <span key={`m-${ix}`} style={{ color: '#787b86' }} title={(s.market[ix].notes || []).join('\n')}>
          {ix} market {s.market[ix].state}{s.market[ix].notes?.[0] ? ` · ${s.market[ix].notes[0].split(' (')[0]}` : ''}
        </span>
      ))}
    </div>
  )
}
