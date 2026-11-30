import { useEffect, useState } from 'react'
import { apiFetch } from './api'
import { chartTarget } from './chartTarget'

// "My Strategies (paper)" box inside the Trading / Crypto Trading tabs: this account's custom strategies for that
// market, their open + today's paper trades, View chart / Exit. Backend: /api/strategy/today (strategy_builder.py).
const C = { up: '#26a69a', down: '#ef5350', info: '#4fc3f7', dim: '#787b86', text: '#d1d4dc', line: '#2a2e39' }
const btn = { background: '#2a2e39', color: C.text, border: '1px solid #363a45', borderRadius: 4, padding: '3px 8px', cursor: 'pointer', fontSize: 11 }
const money = (v, cur) => (v == null ? '' : `${v < 0 ? '−' : v > 0 ? '+' : ''}${cur === 'USD' ? '$' : '₹'}${Math.abs(v).toLocaleString('en-IN', { maximumFractionDigits: cur === 'USD' ? 4 : 2 })}`)
const col = (v) => (v > 0 ? C.up : v < 0 ? C.down : C.text)
export const contractOf = (t) => { try { return JSON.parse(t.contract) } catch { return {} } }
export const livePnl = (t) => (t.status === 'open' ? (t.last_px - t.entry_px) * t.units * t.inst : t.pnl)

export async function openTradeChart(t, onViewOnChart) {
  const c = contractOf(t)
  const target = await chartTarget(c.tradingsymbol || c.symbol, t.market)
  onViewOnChart({ ...target, market: t.market, paper: t })
}

export default function StrategyTrades({ market, onViewOnChart, onOpenStrategies }) {
  const [d, setD] = useState(null)
  const [msg, setMsg] = useState('')

  async function load() {
    try { setD(await (await apiFetch(`/api/strategy/today?market=${market}`)).json()) } catch { /* backend restarting */ }
  }
  useEffect(() => { load() }, [market])
  const live = d && (d.strategies.some((s) => s.status === 'running') || d.trades.some((t) => t.status === 'open'))
  useEffect(() => {
    if (!live) return
    const id = setInterval(load, 10000)
    return () => clearInterval(id)
  }, [live, market])

  if (!d || !d.strategies?.length) return null
  async function exit(t) {
    if (!window.confirm(`Exit paper trade ${contractOf(t).label} now at the current price?`)) return
    const r = await apiFetch(`/api/strategy/trades/${t.id}/exit`, { method: 'POST' })
    const j = await r.json().catch(() => ({}))
    setMsg(r.ok ? j.message : j.detail || 'Exit failed')
    setTimeout(load, 6000)
  }
  async function chart(t) {
    try { await openTradeChart(t, onViewOnChart) } catch (e) { setMsg(e.message) }
  }
  const cur = market === 'india' ? 'INR' : 'USD'
  const total = d.trades.reduce((a, t) => a + (livePnl(t) || 0), 0)
  return (
    <div style={{ background: '#1e222d', border: '1px solid #2a2e39', borderRadius: 6, padding: 12 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
        <span style={{ fontSize: 16 }}>🧩</span><b style={{ fontSize: 15, color: '#fff' }}>My Strategies (paper)</b>
        <span style={{ color: C.dim, fontSize: 12 }}>today <b style={{ color: col(total) }}>{money(total, cur)}</b></span>
        {onOpenStrategies && <button style={{ ...btn, marginLeft: 'auto' }} onClick={onOpenStrategies}>Open My Strategies →</button>}
      </div>
      <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', margin: '8px 0' }}>
        {d.strategies.map((s) => (
          <span key={s.id} title={s.engine?.error || s.engine?.note || ''} style={{ fontSize: 11, border: `1px solid ${s.status === 'running' ? C.up : C.line}`, borderRadius: 12, padding: '2px 8px', color: s.status === 'running' ? C.text : C.dim }}>
            {s.status === 'running' ? '● ' : '○ '}{s.name} · {s.status}{s.today.trades ? ` · ${s.today.trades} trade(s) ${money(s.today.pnl, cur)}` : ''}{s.engine?.error ? ' ⚠' : ''}
          </span>))}
      </div>
      {msg && <div style={{ color: C.info, fontSize: 12, marginBottom: 6 }} role="status">{msg}</div>}
      {d.trades.length === 0 ? <div style={{ color: C.dim, fontSize: 12 }}>No paper trades today.</div> : (
        <div style={{ overflowX: 'auto' }}><table style={{ width: '100%', fontSize: 12, borderCollapse: 'collapse' }}>
          <thead><tr style={{ color: C.dim, textAlign: 'left' }}><th>Time</th><th>Strategy</th><th>Contract</th><th>Buy/Sell</th><th>Entry</th><th>Now / Exit</th><th>SL · Target</th><th>Status</th><th style={{ textAlign: 'right' }}>P&L</th><th /></tr></thead>
          <tbody>{d.trades.map((t) => {
            const c = contractOf(t)
            const pnl = livePnl(t)
            return <tr key={t.id} style={{ borderTop: `1px solid ${C.line}`, opacity: t.status === 'open' ? 1 : 0.75 }}>
              <td>{t.entry_time.slice(11, 16)}{t.exit_time ? `–${t.exit_time.slice(11, 16)}` : ''}</td>
              <td>{t.strategy_name}</td><td>{c.label}</td><td>{t.inst > 0 ? 'BUY' : 'SELL'} ×{t.qty}</td>
              <td>{t.entry_px}</td><td>{t.status === 'open' ? t.last_px : t.exit_px}</td>
              <td style={{ color: C.dim }}>{Number(t.sl).toFixed(2)} · {t.target != null ? Number(t.target).toFixed(2) : '—'}{t.basis === 'chart' ? ' (chart)' : ''}</td>
              <td>{t.status === 'open' ? <b style={{ color: C.info }}>OPEN</b> : t.exit_reason}</td>
              <td style={{ textAlign: 'right', color: col(pnl), fontWeight: 700 }}>{money(pnl, cur)}</td>
              <td style={{ whiteSpace: 'nowrap', textAlign: 'right' }}>
                <button style={btn} onClick={() => chart(t)}>View chart</button>
                {t.status === 'open' && <button style={{ ...btn, color: C.down, marginLeft: 4 }} onClick={() => exit(t)}>Exit</button>}
              </td></tr>
          })}</tbody>
        </table></div>)}
    </div>
  )
}
