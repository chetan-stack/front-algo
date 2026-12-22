import { useEffect, useRef, useState } from 'react'
import { apiFetch } from './api'
import { contractOf, livePnl, openTradeChart, sideText, pxText, levelText, basisNote, legsTitle, marginText } from './StrategyTrades'

// "My Strategies" tab: describe a strategy in plain words, the AI asks for anything missing
// and builds a strategy spec (backend strategy_builder.py, checked by SmartApi/custom_spec.py).
// Every user can backtest a strategy and run saved ones (strategy_engine.py): PAPER, or REAL MONEY when the strategy's
// own Live switch AND the account's With money (Trading tab) are both on — the account's bot service places the order.
const C = { up: '#26a69a', down: '#ef5350', warn: '#ffb74d', info: '#4fc3f7', dim: '#787b86', text: '#d1d4dc', line: '#2a2e39', card: '#1e222d' }
const btn = { background: '#2a2e39', color: C.text, border: '1px solid #363a45', borderRadius: 4, padding: '6px 12px', cursor: 'pointer', fontSize: 12 }
const primary = { ...btn, background: '#2962ff', borderColor: '#2962ff', color: '#fff', fontWeight: 700 }
const card = { background: C.card, border: `1px solid ${C.line}`, borderRadius: 8, padding: 14 }
const EXAMPLES = [
  'NIFTY 5 min: when EMA 9 crosses above EMA 21 and RSI > 55, buy ATM call. SL 20 points, target 40.',
  'BTC futures 15 min: sell when price breaks below yesterday low, stoploss 1.5 ATR, target 1:2',
  'Gold: buy when supertrend turns green on 1 hour, trail stoploss 10 after 15 profit',
  'BANKNIFTY opening range breakout of first 15 minutes, both sides, 1 lot',
  'NIFTY 5 min bear put spread when price breaks below yesterday low: buy ATM put, sell 4 strikes lower, next week expiry, SL ₹2000, target ₹4000',
]
const IND = {
  close: 'close', open: 'open', high: 'high', low: 'low', volume: 'volume', prev_high: 'previous candle high',
  prev_low: 'previous candle low', prev_close: 'previous close', day_open: "today's open", prev_day_high: "yesterday's high",
  prev_day_low: "yesterday's low", prev_day_close: "yesterday's close", vwap: 'VWAP', support: 'support', resistance: 'resistance',
  macd: 'MACD', macd_signal: 'MACD signal', volume_avg: 'avg volume',
}
const OPS = { '>': '>', '<': '<', '>=': '≥', '<=': '≤', crosses_above: 'crosses above', crosses_below: 'crosses below' }
const operand = (o) => (o.ind === 'value' ? String(o.value)
  : IND[o.ind] ? `${IND[o.ind]}${o.ind === 'volume_avg' ? `(${o.period})` : ''}`
    : `${o.ind.replace('_', ' ').toUpperCase()}(${[o.period, o.mult].filter((x) => x != null).join(', ')})`)
const rules = (r) => r.conditions.map((c) => `${operand(c.left)} ${OPS[c.op]} ${operand(c.right)}`).join(r.mode === 'all' ? '  AND  ' : '  OR  ')
const risk = (x, cur = '₹') => (!x ? '—' : x.type === 'none' ? 'none' : x.type === 'money' ? `${cur}${x.value} net P&L of the whole position`
  : x.type === 'rr' ? `1:${x.value} risk:reward` : x.type === 'atr' ? `${x.value}× ATR(14)`
    : x.type === 'candle' ? `beyond signal candle${x.value ? ` + ${x.value} pts` : ''}` : x.type === 'percent' ? `${x.value}%` : `${x.value} points`)
const storeKey = () => `strategyChat:${localStorage.getItem('actingAs') || ''}`

const legRight = (l, s) => ((l.right === 'signal') === (s === 'long') ? 'CE' : 'PE')

const specSide = (spec, s) => (spec.legs ? spec.legs.map((l) => `${l.action.toUpperCase()} ${l.strike} ${legRight(l, s)}`).join(' + ')
  : spec.instrument !== 'option' ? (s === 'long' ? 'BUY' : 'SELL')
  : spec.option_action === 'sell' ? (s === 'long' ? `SELL ${spec.strike} PE` : `SELL ${spec.strike} CE`) : (s === 'long' ? `BUY ${spec.strike} CE` : `BUY ${spec.strike} PE`))

// One-line "what it does" for the strategy cards, built from the saved spec (works for every strategy, no AI call).
export const specSummary = (spec) => {
  const cur = spec.market === 'india' ? '₹' : '$'
  const sides = ['long', 'short'].filter((x) => spec[`entry_${x}`])
    .map((x) => `${specSide(spec, x)} when ${rules(spec[`entry_${x}`])}`).join('; ')
  return `${sides}. SL ${risk(spec.stoploss, cur)}, target ${risk(spec.target, cur)}${spec.trailing ? ', trailing SL' : ''}` +
    `${spec.exit_on_opposite ? ', exits on opposite signal' : ''}. Max ${spec.max_trades_per_day} trades/day.`
}

function SpecView({ spec }) {
  const cur = spec.market === 'india' ? '₹' : '$'
  const pnlBasis = spec.legs && spec.stoploss?.type === 'money'
  const side = (s) => (spec.instrument === 'future' && !spec.legs ? `${specSide(spec, s)} future` : specSide(spec, s))
  const row = (k, v) => <div style={{ display: 'grid', gridTemplateColumns: '120px 1fr', gap: 8, padding: '5px 0', borderBottom: `1px solid ${C.line}`, fontSize: 13 }}>
    <span style={{ color: C.dim }}>{k}</span><span>{v}</span></div>
  return <div>
    {row('Market', `${spec.symbol} ${spec.instrument} · ${spec.market === 'india' ? 'India' : 'Crypto'} · ${spec.timeframe} candles`)}
    {['long', 'short'].filter((s) => spec[`entry_${s}`]).map((s) => <div key={s}>{row(s === 'long' ? 'Bullish entry' : 'Bearish entry',
      <span><b style={{ color: s === 'long' ? C.up : C.down }}>{side(s)}</b> when {rules(spec[`entry_${s}`])}</span>)}</div>)}
    {spec.instrument === 'option' && row('Expiry', spec.expiry === 'next' ? 'next expiry (next week)' : 'nearest expiry')}
    {spec.legs && row('Legs', `${spec.legs.length}-leg position · every sold option is hedged by a bought one (max loss is capped)`)}
    {row('Quantity', `${spec.quantity} ${spec.market === 'india' ? 'lot(s)' : 'contract(s)'}${spec.legs ? ' per leg' : ''}`)}
    {row('Stoploss', risk(spec.stoploss, cur))}
    {row('Target', risk(spec.target, cur))}
    {row('Trailing SL', spec.trailing ? (pnlBasis ? `after +${cur}${spec.trailing.activate_after} net, trail by ${cur}${spec.trailing.trail_by}`
      : `after +${spec.trailing.activate_after} pts, trail by ${spec.trailing.trail_by}`) : 'off')}
    {row('Opposite signal', spec.exit_on_opposite ? 'exits the position' : 'ignored')}
    {row('Entry window', `${spec.start_time}–${spec.end_time} IST · ${spec.days.join(', ')}`)}
    {row('Square-off', spec.squareoff_time || 'none')}
    {row('Daily limits', `max ${spec.max_trades_per_day} trades${spec.max_loss_per_day ? `, stop after ${spec.market === 'india' ? '₹' : '$'}${spec.max_loss_per_day} loss` : ''}`)}
  </div>
}

const fmt = (v, cur) => (v == null ? '—' : `${v < 0 ? '−' : v > 0 ? '+' : ''}${cur === 'USD' ? '$' : '₹'}${Math.abs(v).toLocaleString('en-IN', { maximumFractionDigits: cur === 'USD' ? 4 : 2 })}`)
const pnlColor = (v) => (v > 0 ? C.up : v < 0 ? C.down : C.text)
const hhmm = (iso) => (iso ? iso.replace('T', ' ').slice(5, 16) : '')

function Tile({ label, value, color }) {
  return <div style={{ background: '#131722', border: `1px solid ${C.line}`, borderRadius: 6, padding: '6px 10px', minWidth: 80 }}>
    <div style={{ color: C.dim, fontSize: 10 }}>{label}</div><div style={{ fontWeight: 700, fontSize: 14, color }}>{value}</div></div>
}

function BacktestView({ bt, onClose }) {
  const [showTrades, setShowTrades] = useState(false)
  const r = bt.result
  return <div style={{ marginTop: 10, borderTop: `1px solid ${C.line}`, paddingTop: 10 }}>
    <div style={{ display: 'flex', alignItems: 'center', marginBottom: 8 }}>
      <b style={{ fontSize: 13 }}>Backtest · last {bt.days} days</b>
      <span style={{ color: C.dim, fontSize: 11, marginLeft: 8 }}>{hhmm(r.from)} → {hhmm(r.to)}</span>
      <button style={{ ...btn, marginLeft: 'auto', padding: '2px 8px' }} onClick={onClose} aria-label="Close backtest">×</button>
    </div>
    <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
      <Tile label="Trades" value={r.trades} />
      <Tile label="Win rate" value={`${r.win_rate}%`} color={r.win_rate >= 50 ? C.up : C.warn} />
      <Tile label="Total P&L" value={fmt(r.pnl, r.currency)} color={pnlColor(r.pnl)} />
      <Tile label="Max drawdown" value={fmt(-r.max_drawdown, r.currency)} color={C.down} />
      <Tile label="Avg win / loss" value={`${fmt(r.avg_win, r.currency)} / ${fmt(r.avg_loss, r.currency)}`} />
    </div>
    {r.estimated && <div style={{ color: C.warn, fontSize: 11, marginTop: 6 }}>Option P&L is an estimate: past option prices aren't available, so the premium is modelled from the index move (delta only, no time decay). Futures and the entry/exit timing are exact.</div>}
    {r.trades === 0 && <div style={{ color: C.dim, fontSize: 12, marginTop: 6 }}>No trades: the entry rules never matched in this period.</div>}
    {r.by_day.length > 0 && <table style={{ width: '100%', fontSize: 12, marginTop: 8, borderCollapse: 'collapse' }}>
      <thead><tr style={{ color: C.dim, textAlign: 'left' }}><th>Day</th><th>Trades</th><th style={{ textAlign: 'right' }}>P&L</th></tr></thead>
      <tbody>{r.by_day.map((d) => <tr key={d.day}><td>{d.day}</td><td>{d.trades}</td><td style={{ textAlign: 'right', color: pnlColor(d.pnl) }}>{fmt(d.pnl, r.currency)}</td></tr>)}</tbody>
    </table>}
    {r.list.length > 0 && <button style={{ ...btn, marginTop: 8 }} onClick={() => setShowTrades((x) => !x)}>{showTrades ? 'Hide' : 'Show'} {r.list.length} trades</button>}
    {showTrades && <TradeTable rows={r.list.map((t) => ({ ...t, contract: t.right || t.side }))} currency={r.currency} />}
  </div>
}

// Money one entry needs right now (per signal side): contracts it would trade, net premium, broker margin.
// Saved strategy: GET /api/strategy/{id}/margin; draft: POST /api/strategy/margin. Backend caches 60s.
function MarginBox({ spec, sid }) {
  const [m, setM] = useState(null)
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  async function load() {
    setBusy(true); setErr('')
    try {
      const r = sid ? await apiFetch(`/api/strategy/${sid}/margin`)
        : await apiFetch('/api/strategy/margin', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ spec }) })
      const d = await r.json()
      if (!r.ok) throw new Error(d.detail || `HTTP ${r.status}`)
      setM(d)
    } catch (e) { setErr(e.message) }
    setBusy(false)
  }
  useEffect(() => { load() }, [sid, JSON.stringify(spec || null)])
  const cur = m?.currency === 'USD' ? '$' : '₹'
  return <div style={{ background: '#131722', border: `1px solid ${C.line}`, borderRadius: 6, padding: '6px 10px', marginTop: 8, fontSize: 12 }}>
    <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
      <b>Margin needed per entry</b><span style={{ color: C.dim, fontSize: 11 }}>{m ? `prices at ${m.at}` : ''}</span>
      <button style={{ ...btn, padding: '1px 8px', marginLeft: 'auto', fontSize: 11 }} onClick={load} disabled={busy}>{busy ? '…' : '↻'}</button>
    </div>
    {err && <div style={{ color: C.warn, fontSize: 11 }}>{err}</div>}
    {m?.sides.map((x) => <div key={x.side} style={{ marginTop: 4 }}>
      <span style={{ color: x.side === 'long' ? C.up : C.down }}>{x.side === 'long' ? 'Bullish' : 'Bearish'}:</span>{' '}
      <b>{x.margin != null ? `${cur}${Math.round(x.margin).toLocaleString('en-IN')}` : '—'}</b>
      <span style={{ color: C.dim }}> · {x.note}{x.net_premium != null ? ` · net ${x.net_premium >= 0 ? 'debit' : 'credit'} ${cur}${Math.abs(x.net_premium)}/unit` : ''}</span>
      <div style={{ color: C.dim, fontSize: 11 }}>{x.contracts.join('  ·  ')}</div>
    </div>)}
  </div>
}

function TradeTable({ rows, currency }) {
  const withMargin = rows.some((t) => 'margin' in t)
  return <div style={{ overflowX: 'auto', marginTop: 6 }}><table style={{ width: '100%', fontSize: 11, borderCollapse: 'collapse' }}>
    <thead><tr style={{ color: C.dim, textAlign: 'left' }}><th>Entry</th><th>Trade</th><th>In</th><th>Exit</th><th>Out</th><th>Why</th>{withMargin && <th>Margin</th>}<th style={{ textAlign: 'right' }}>P&L</th></tr></thead>
    <tbody>{rows.map((t, i) => <tr key={i} style={{ borderTop: `1px solid ${C.line}` }}>
      <td>{hhmm(t.entry_time)}</td><td title={withMargin ? legsTitle(t) : ''}>{t.mode === 'live' ? '💰 ' : ''}{t.side}{withMargin ? ` ${sideText(t)}` : ''} {t.contract}</td>
      <td>{withMargin ? pxText(t, t.entry_px) : t.entry_px}</td><td>{t.exit_time ? hhmm(t.exit_time) : 'open'}</td>
      <td>{withMargin ? pxText(t, t.exit_px ?? t.last_px) : t.exit_px ?? t.last_px ?? ''}</td><td>{t.exit_reason || ''}</td>
      {withMargin && <td style={{ color: t.margin != null ? C.text : C.dim }}>{marginText(t)}</td>}
      <td style={{ textAlign: 'right', color: pnlColor(t.pnl) }}>{t.pnl == null ? '' : fmt(t.pnl, currency)}</td></tr>)}</tbody>
  </table></div>
}

function LogView({ sid, asUser }) {
  const [lines, setLines] = useState(null)
  async function load() {
    try { setLines((await (await apiFetch(`/api/strategy/${sid}/log?n=150`, asUser !== undefined ? { asUser } : {})).json()).lines || []) } catch { setLines([]) }
  }
  useEffect(() => { load(); const id = setInterval(load, 10000); return () => clearInterval(id) }, [sid])
  if (!lines) return <div style={{ color: C.dim, fontSize: 11, marginTop: 6 }}>Loading log…</div>
  return <pre style={{ background: '#131722', border: `1px solid ${C.line}`, borderRadius: 4, padding: 8, marginTop: 6, maxHeight: 220, overflow: 'auto', fontSize: 11, whiteSpace: 'pre-wrap', color: C.text }}>
    {lines.length ? [...lines].reverse().map((l) => {
      const color = /ERROR/.test(l) ? C.down : /ENTRY/.test(l) ? C.up : /EXIT/.test(l) ? C.warn : C.text
      return <div key={l} style={{ color }}>{l.replace(/\s\[[^\]]*#[0-9a-f]+\]/, '')}</div>
    }) : 'No log lines yet — they appear once the strategy runs.'}
  </pre>
}

function AdminAll({ onViewOnChart }) {
  const [rows, setRows] = useState(null)
  const [openLog, setOpenLog] = useState(null)
  const [msg, setMsg] = useState('')
  async function load() {
    try { setRows((await (await apiFetch('/api/admin/strategies', { asUser: '' })).json()).strategies || []) } catch { setRows([]) }
  }
  useEffect(() => { load(); const id = setInterval(load, 15000); return () => clearInterval(id) }, [])
  async function stop(s) {
    if (!window.confirm(`Stop ${s.username}'s strategy "${s.name}"?${s.open ? ' Its open paper trade will be closed.' : ''}`)) return
    const r = await apiFetch(`/api/strategy/${s.id}/stop`, { method: 'POST', asUser: s.username })
    setMsg(r.ok ? `Stopped ${s.username} · ${s.name}` : 'Stop failed'); load()
  }
  if (!rows) return null
  return <section style={card} aria-label="All users' strategies">
    <div style={{ display: 'flex', alignItems: 'center', marginBottom: 8 }}>
      <b>All users' strategies</b><span style={{ color: C.dim, fontSize: 11, marginLeft: 8 }}>admin · {rows.filter((r) => r.status === 'running').length} running</span>
    </div>
    {msg && <div style={{ color: C.info, fontSize: 12 }} role="status">{msg}</div>}
    {rows.length === 0 ? <div style={{ color: C.dim, fontSize: 13 }}>Nobody has saved a strategy yet.</div> :
      <div style={{ overflowX: 'auto' }}><table style={{ width: '100%', fontSize: 12, borderCollapse: 'collapse' }}>
        <thead><tr style={{ color: C.dim, textAlign: 'left' }}><th>User</th><th>Strategy</th><th>Status</th><th>Today</th><th>Open trade</th><th /></tr></thead>
        <tbody>{rows.map((s) => {
          const cur = s.spec.market === 'india' ? 'INR' : 'USD'
          return [<tr key={s.id} style={{ borderTop: `1px solid ${C.line}` }}>
            <td><b>{s.username}</b></td>
            <td>{s.name}<div style={{ color: C.dim, fontSize: 10 }}>{s.spec.symbol} {s.spec.instrument} · {s.spec.timeframe}</div></td>
            <td style={{ color: s.status === 'running' ? C.up : C.dim }}>{s.status}{s.engine?.error ? <div style={{ color: C.down, fontSize: 10 }}>⚠ {s.engine.error}</div> : s.status === 'running' && s.engine?.note ? <div style={{ color: C.info, fontSize: 10 }}>{s.engine.note}</div> : null}</td>
            <td>{s.today.trades} · <span style={{ color: pnlColor(s.today.pnl) }}>{fmt(s.today.pnl, cur)}</span></td>
            <td>{s.open ? <span title={legsTitle(s.open)}>{contractOf(s.open).label} <b style={{ color: pnlColor(livePnl(s.open)) }}>{fmt(livePnl(s.open), cur)}</b>
              <span style={{ color: C.dim, fontSize: 10 }}> · margin {marginText(s.open)}</span></span> : '—'}</td>
            <td style={{ whiteSpace: 'nowrap', textAlign: 'right' }}>
              {s.open && <button style={{ ...btn, padding: '3px 8px' }} onClick={() => openTradeChart(s.open, onViewOnChart).catch((e) => setMsg(e.message))}>Chart</button>}
              <button style={{ ...btn, padding: '3px 8px', marginLeft: 4 }} onClick={() => setOpenLog(openLog === s.id ? null : s.id)}>Log</button>
              {s.status === 'running' && <button style={{ ...btn, padding: '3px 8px', marginLeft: 4, color: C.down }} onClick={() => stop(s)}>Stop</button>}
            </td></tr>,
          openLog === s.id && <tr key={`${s.id}-log`}><td colSpan={6}><LogView sid={s.id} asUser={s.username} /></td></tr>]
        })}</tbody>
      </table></div>}
  </section>
}

const BADGE = { running: ['RUNNING · PAPER', C.up], stopped: ['STOPPED', C.dim], draft: ['DRAFT', C.warn] }

function StrategyCard({ s, busy, onEdit, onDelete, onStart, onStop, onLive, onBacktest, bt, onCloseBt, testing, onViewOnChart, onMsg }) {
  const [trades, setTrades] = useState(null)
  const [showLog, setShowLog] = useState(s.status === 'running')
  async function exitOpen() {
    if (!window.confirm(`Exit the open ${o.mode === 'live' ? 'LIVE trade (real sell at the broker)' : 'paper trade'} ${contractOf(o).label} at the current price? The strategy keeps running.`)) return
    const r = await apiFetch(`/api/strategy/trades/${o.id}/exit`, { method: 'POST' })
    const j = await r.json().catch(() => ({}))
    onMsg(r.ok ? j.message : j.detail || 'Exit failed')
  }
  const cur = s.spec.market === 'india' ? 'INR' : 'USD'
  const [label, col] = BADGE[s.status] || [s.status, C.dim]
  const o = s.open
  const live = o ? (o.last_px - o.entry_px) * o.units * o.inst : null
  async function toggleTrades() {
    if (trades) { setTrades(null); return }
    const d = await (await apiFetch(`/api/strategy/${s.id}/trades?limit=50`)).json()
    setTrades((d.trades || []).map((t) => ({ ...t, contract: JSON.parse(t.contract).label })))
  }
  return <div style={{ padding: '10px 0', borderTop: `1px solid ${C.line}`, fontSize: 13 }}>
    <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ fontWeight: 700, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{s.name}</div>
        <div style={{ color: C.dim, fontSize: 11 }}>{s.spec.symbol} {s.spec.instrument} · {s.spec.timeframe} · updated {s.updated}</div>
        <div style={{ color: C.text, fontSize: 12, marginTop: 3, lineHeight: 1.35 }}>{specSummary(s.spec)}</div>
      </div>
      <span style={{ fontSize: 10, fontWeight: 700, color: col, border: `1px solid ${col}`, borderRadius: 10, padding: '1px 8px', whiteSpace: 'nowrap' }}>
        {s.status === 'running' && <span className="pulse-dot" style={{ display: 'inline-block', width: 6, height: 6, borderRadius: 3, background: C.up, marginRight: 4 }} />}{s.live ? label.replace(' · PAPER', '') : label}</span>
      {!!s.live && <span title="Real orders while the account's With money is on" style={{ fontSize: 10, fontWeight: 800, color: '#fff', background: 'linear-gradient(135deg,#ef5350,#ff7043)', borderRadius: 10, padding: '1px 8px', whiteSpace: 'nowrap' }}>💰 LIVE</span>}
    </div>
    {s.status === 'running' && s.engine?.note && <div style={{ color: C.info, fontSize: 11, marginTop: 4 }}>● {s.engine.note}{s.engine.checked ? ` · ${s.engine.checked}` : ''}</div>}
    {s.engine?.error && <div style={{ color: C.down, fontSize: 11, marginTop: 4 }} role="alert">⚠ {s.engine.error}</div>}
    {(s.today.trades > 0 || o) && <div style={{ display: 'flex', gap: 12, fontSize: 12, marginTop: 6, flexWrap: 'wrap' }}>
      <span style={{ color: C.dim }}>Today: {s.today.trades} trade(s) <b style={{ color: pnlColor(s.today.pnl) }}>{fmt(s.today.pnl, cur)}</b></span>
      {o && <span title={legsTitle(o)}>Open{o.mode === 'live' ? <b style={{ color: C.down }}> 💰 LIVE</b> : ' (paper)'}: <b>{o.side}</b> {JSON.parse(o.contract).label} @ {pxText(o, o.entry_px)} → {o.last_px} <b style={{ color: pnlColor(live) }}>{fmt(live, cur)}</b>
        <span style={{ color: C.dim }}> · SL {levelText(o, o.sl)}{o.target != null ? ` · T ${levelText(o, o.target)}` : ''}{basisNote(o)} · margin {marginText(o)}</span>
        <button style={{ ...btn, padding: '2px 8px', marginLeft: 6 }} onClick={() => openTradeChart(o, onViewOnChart).catch((e) => onMsg(e.message))}>View chart</button>
        <button style={{ ...btn, padding: '2px 8px', marginLeft: 4, color: C.down }} onClick={exitOpen}>Exit</button></span>}
    </div>}
    <div style={{ display: 'flex', gap: 6, marginTop: 8, flexWrap: 'wrap' }}>
      {s.status === 'running'
        ? <button style={{ ...btn, color: C.down, borderColor: C.down }} onClick={() => onStop(s)} disabled={busy}>■ Stop</button>
        : <button style={{ ...btn, color: C.up, borderColor: C.up }} onClick={() => onStart(s)} disabled={busy || testing}>▶ Run{s.live ? '' : ' (paper)'}</button>}
      <button style={{ ...btn, ...(s.live ? { color: '#fff', background: '#c62828', borderColor: '#ef5350' } : {}) }} onClick={() => onLive(s, !s.live)} disabled={busy}
        title="Real money needs this AND your account's With money on">{s.live ? '💰 Live: ON' : 'Live: OFF'}</button>
      <button style={btn} onClick={() => onBacktest(s.spec, s.id)} disabled={busy || testing}>{testing ? 'Testing…' : 'Backtest'}</button>
      <button style={btn} onClick={toggleTrades}>{trades ? 'Hide trades' : 'Trades'}</button>
      <button style={btn} onClick={() => setShowLog((x) => !x)}>{showLog ? 'Hide log' : 'Log'}</button>
      <button style={btn} onClick={() => onEdit(s)} disabled={busy}>Edit</button>
      <button style={{ ...btn, color: C.down }} onClick={() => onDelete(s)} disabled={busy || s.status === 'running'} title={s.status === 'running' ? 'Stop it first' : ''}>Delete</button>
    </div>
    <MarginBox sid={s.id} key={s.updated} />
    {bt && <BacktestView bt={bt} onClose={onCloseBt} />}
    {trades && (trades.length ? <TradeTable rows={trades} currency={cur} /> : <div style={{ color: C.dim, fontSize: 12, marginTop: 6 }}>No trades yet.</div>)}
    {showLog && <LogView sid={s.id} />}
  </div>
}

export default function StrategyBuilder({ isAdmin, onViewOnChart }) {
  const saved = (() => { try { return JSON.parse(localStorage.getItem(storeKey())) || {} } catch { return {} } })()
  const [messages, setMessages] = useState(saved.messages || [])
  const [draft, setDraft] = useState(saved.draft || null) // spec from the last "ready" answer
  const [editId, setEditId] = useState(saved.editId || null) // saved strategy being edited
  const [input, setInput] = useState('')
  const [busy, setBusy] = useState(false)
  const [status, setStatus] = useState('')
  const [err, setErr] = useState('')
  const [quota, setQuota] = useState(null)
  const [list, setList] = useState([])
  const [max, setMax] = useState(5)
  const [note, setNote] = useState('')
  const [bts, setBts] = useState({}) // backtest results: strategy id (or 'draft') -> result
  const [testing, setTesting] = useState(null)
  const end = useRef(null)

  useEffect(() => { localStorage.setItem(storeKey(), JSON.stringify({ messages: messages.slice(-40), draft, editId })) }, [messages, draft, editId])
  useEffect(() => { end.current?.scrollIntoView({ behavior: 'smooth' }) }, [messages, status])
  useEffect(() => { load() }, [])
  const anyRunning = list.some((s) => s.status === 'running')
  useEffect(() => { // live status / P&L while something runs
    if (!anyRunning) return
    const id = setInterval(load, 10000)
    return () => clearInterval(id)
  }, [anyRunning])

  async function load() {
    try {
      const d = await (await apiFetch('/api/strategy')).json()
      setList(d.strategies || []); setMax(d.max || 5)
    } catch { setErr('Could not load your strategies.') }
  }

  async function send(text) {
    const q = (text ?? input).trim()
    if (!q || busy) return
    const next = [...messages, { role: 'user', content: q }]
    setMessages(next); setInput(''); setBusy(true); setErr(''); setNote(''); setStatus('Sending…')
    try {
      const res = await apiFetch('/api/strategy/chat', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ messages: next.map(({ role, content }) => ({ role, content })), draft }),
      })
      if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || `HTTP ${res.status}`)
      const reader = res.body.getReader()
      const decoder = new TextDecoder()
      let buf = ''
      for (;;) {
        const { done, value } = await reader.read()
        if (done) break
        buf += decoder.decode(value, { stream: true })
        const lines = buf.split('\n')
        buf = lines.pop()
        for (const ln of lines.filter(Boolean)) {
          const { t, v } = JSON.parse(ln)
          if (t === 'status') setStatus(v)
          else if (t === 'quota') setQuota(v)
          else if (t === 'error') setErr(v)
          else if (t === 'answer') {
            setMessages((m) => [...m, { role: 'assistant', content: v.message, status: v.status }])
            if (v.status === 'ready' && v.spec) setDraft(v.spec)
          }
        }
      }
    } catch (e) { setErr(e.message || 'Could not reach the AI server.') }
    setBusy(false); setStatus('')
  }

  // asNew: always a new strategy. Only the Edit button sets editId, and every save ends editing and starts a
  // fresh chat, so a strategy built afterwards can never overwrite the one saved before it.
  async function save(asNew) {
    setErr(''); setNote('')
    try {
      const res = await apiFetch('/api/strategy', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ spec: draft, id: asNew ? null : editId }),
      })
      const d = await res.json()
      if (!res.ok) throw new Error(d.detail || `HTTP ${res.status}`)
      const saved = `${editId && !asNew ? 'Updated' : 'Saved new strategy'} "${d.strategy.name}".`
      newChat()
      setNote(saved)
      load()
    } catch (e) { setErr(e.message) }
  }
  const editing = editId && list.find((s) => s.id === editId)

  async function act(path, okNote) {
    setErr(''); setNote('')
    try {
      const res = await apiFetch(path, { method: 'POST' })
      const d = await res.json()
      if (!res.ok) throw new Error(d.detail || `HTTP ${res.status}`)
      if (okNote) setNote(okNote)
      load()
    } catch (e) { setErr(e.message) }
  }
  const start = (s) => window.confirm(s.live
    ? `Run "${s.name}" with the Live switch ON?\nWhile your account's "With money" is on, every entry places a REAL order at your broker. With money off = paper.`
    : `Run "${s.name}" in PAPER mode?\nIt trades simulated money on live prices; no real orders are placed.`)
    && act(`/api/strategy/${s.id}/start`, `"${s.name}" is running${s.live ? '' : ' (paper)'}. It waits for the next candle.`)
  const stop = (s) => window.confirm(`Stop "${s.name}"?${s.open ? `\nIts open ${s.open.mode === 'live' ? 'LIVE trade will be sold at the broker' : 'paper trade will be closed'} at the current price.` : ''}`) && act(`/api/strategy/${s.id}/stop`)
  async function setLive(s, on) {
    if (on && !window.confirm(`Turn on REAL MONEY for "${s.name}"?\n\nNew entries will place real orders at your broker (${s.spec.market === 'india' ? 'AngelOne' : 'DeltaEx'}) whenever your account's "With money" is ON (Trading tab). With money off = still paper.\n${s.spec.market === 'india' ? 'Broker stoploss order, daily loss cap, kill switch and funds check apply. Option selling is hedged automatically.' : 'No exchange-side stoploss for crypto: the engine exits on its 5-second check. Futures use the leverage set in your DeltaEx account.'}\n\nA trade already open keeps its mode.`)) return
    setErr(''); setNote('')
    try {
      const res = await apiFetch(`/api/strategy/${s.id}/live`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ on }) })
      const d = await res.json()
      if (!res.ok) throw new Error(d.detail || `HTTP ${res.status}`)
      setNote(on ? `💰 Live switch ON for "${s.name}" — real orders while With money is on.` : `Live switch OFF for "${s.name}" — new entries are paper.`)
      load()
    } catch (e) { setErr(e.message) }
  }

  async function runBacktest(spec, key) {
    setErr(''); setTesting(key)
    try {
      const res = await apiFetch('/api/strategy/backtest', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ spec }) })
      const d = await res.json()
      if (!res.ok) throw new Error(d.detail || `HTTP ${res.status}`)
      setBts((b) => ({ ...b, [key]: d }))
    } catch (e) { setErr(`Backtest failed: ${e.message}`) }
    setTesting(null)
  }
  const closeBt = (key) => setBts((b) => { const n = { ...b }; delete n[key]; return n })

  async function remove(s) {
    if (!window.confirm(`Delete strategy "${s.name}"?`)) return
    const res = await apiFetch(`/api/strategy/${s.id}`, { method: 'DELETE' })
    if (!res.ok) { setErr((await res.json().catch(() => ({}))).detail || 'Delete failed'); return }
    if (editId === s.id) newChat()
    load()
  }

  function newChat() {
    setMessages([]); setDraft(null); setEditId(null); setErr(''); setNote('')
  }

  function edit(s) {
    setDraft(s.spec); setEditId(s.id); setErr(''); setNote('')
    setMessages([{ role: 'assistant', content: `Editing "${s.name}". Tell me what to change (e.g. "make stoploss 30 points" or "add RSI above 50").`
      + (s.status === 'running' ? '\nIt is running: stop it before saving changes, or use "Save as new".' : '') }])
  }

  const tag = (st) => ({ need_info: ['needs info', C.warn], ready: ['ready', C.up], unsupported: ['not supported', C.down] })[st]
  return (
    <div style={{ display: 'flex', gap: 14, height: '100%', padding: 14, boxSizing: 'border-box', flexWrap: 'wrap', overflow: 'auto' }}>
      <section style={{ ...card, flex: '1 1 420px', display: 'flex', flexDirection: 'column', minHeight: 420, maxHeight: '100%' }} aria-label="Strategy chat">
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 10 }}>
          <b style={{ fontSize: 15 }}>🧩 Build a strategy</b>
          <span style={{ color: editId ? C.warn : C.dim, fontSize: 12 }}>{editId ? `editing "${editing?.name || 'saved strategy'}" — ＋ New for a new one` : 'describe it in your own words'}</span>
          <span style={{ marginLeft: 'auto', color: C.dim, fontSize: 12 }}>{quota && quota.left != null ? `${quota.left}/${quota.limit} AI messages left today` : ''}</span>
          <button style={btn} onClick={newChat} disabled={busy}>＋ New</button>
        </div>
        <div style={{ flex: 1, overflow: 'auto', display: 'flex', flexDirection: 'column', gap: 8, paddingRight: 4 }}>
          {messages.length === 0 && <div style={{ color: C.dim, fontSize: 13 }}>
            <p style={{ marginTop: 0 }}>Write what you want to trade: which market, when to enter, stoploss and target. If something is missing, the AI will ask. Supported: NIFTY / BANKNIFTY / SENSEX options (also hedged spreads up to 4 legs, this or next week's expiry), BTC / ETH options or futures, gold (XAUT futures).</p>
            {EXAMPLES.map((x) => <button key={x} style={{ ...btn, display: 'block', textAlign: 'left', marginBottom: 6, width: '100%' }} onClick={() => send(x)}>{x}</button>)}
          </div>}
          {messages.map((m, i) => (
            <div key={i} style={{ alignSelf: m.role === 'user' ? 'flex-end' : 'flex-start', maxWidth: '85%', background: m.role === 'user' ? '#2962ff33' : '#2a2e39',
              border: `1px solid ${m.role === 'user' ? '#2962ff66' : C.line}`, borderRadius: 8, padding: '8px 10px', fontSize: 13, whiteSpace: 'pre-wrap' }}>
              {m.status && tag(m.status) && <div style={{ color: tag(m.status)[1], fontSize: 11, fontWeight: 700, marginBottom: 4 }}>{tag(m.status)[0].toUpperCase()}</div>}
              {m.content}
            </div>))}
          {busy && <div style={{ color: C.info, fontSize: 12 }} role="status">{status || 'Working…'}</div>}
          <div ref={end} />
        </div>
        {err && <div style={{ color: C.down, fontSize: 12, marginTop: 8 }} role="alert">{err}</div>}
        <form onSubmit={(e) => { e.preventDefault(); send() }} style={{ display: 'flex', gap: 8, marginTop: 10 }}>
          <textarea value={input} onChange={(e) => setInput(e.target.value)} rows={2} placeholder="e.g. NIFTY 5 min, buy call when EMA 9 crosses EMA 21, SL 20 points, target 40"
            onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send() } }} aria-label="Describe your strategy"
            style={{ flex: 1, background: '#131722', color: C.text, border: `1px solid ${C.line}`, borderRadius: 4, padding: 8, fontSize: 13, resize: 'vertical', boxSizing: 'border-box' }} />
          <button type="submit" style={primary} disabled={busy || !input.trim()}>Send</button>
        </form>
      </section>

      <aside style={{ flex: '1 1 360px', display: 'flex', flexDirection: 'column', gap: 14, minWidth: 300 }}>
        <section style={card} aria-label="Strategy preview">
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8 }}>
            <b>{draft ? draft.name : 'Strategy preview'}</b>
            {draft && <span style={{ fontSize: 11, color: C.warn, border: `1px solid ${C.warn}`, borderRadius: 10, padding: '1px 8px' }}>DRAFT · not trading</span>}
          </div>
          {draft ? <>
            <SpecView spec={draft} />
            <MarginBox spec={draft} />
            <div style={{ display: 'flex', gap: 8, marginTop: 12, alignItems: 'center' }}>
              <button style={primary} onClick={() => save(false)} disabled={busy}>{editId ? `Save changes to "${editing?.name || 'strategy'}"` : 'Save strategy'}</button>
              {editId && <button style={btn} onClick={() => save(true)} disabled={busy}>Save as new</button>}
              <button style={btn} onClick={() => runBacktest(draft, 'draft')} disabled={busy || !!testing}>{testing === 'draft' ? 'Testing…' : 'Backtest first'}</button>
            </div>
            {bts.draft && <BacktestView bt={bts.draft} onClose={() => closeBt('draft')} />}
          </> : <div style={{ color: C.dim, fontSize: 13 }}>When the AI has everything it needs, the full strategy shows here for you to check and save.</div>}
        </section>

        <section style={card} aria-label="My strategies">
          <div style={{ display: 'flex', alignItems: 'center', marginBottom: 8 }}>
            <b>My strategies</b><span style={{ marginLeft: 'auto', color: C.dim, fontSize: 12 }}>{list.length}/{max}</span>
          </div>
          {list.length === 0 && <div style={{ color: C.dim, fontSize: 13 }}>No saved strategies yet.</div>}
          {list.map((s) => <StrategyCard key={s.id} s={s} busy={busy} testing={testing === s.id} bt={bts[s.id]} onCloseBt={() => closeBt(s.id)}
            onEdit={edit} onDelete={remove} onStart={start} onStop={stop} onLive={setLive} onBacktest={runBacktest} onViewOnChart={onViewOnChart} onMsg={(m) => { setNote(m); setTimeout(load, 6000) }} />)}
          {note && <div style={{ color: C.up, fontSize: 12, marginTop: 8 }} role="status">{note}</div>}
          <div style={{ color: C.dim, fontSize: 11, marginTop: 8 }}>Paper by default: simulated trades on live prices. 💰 Live = real orders, only while the strategy's Live switch AND your account's With money are both on. India positions square off at 15:10. Trades also show in the Trading / Crypto Trading tab; entries, exits and errors also go to Notifications.</div>
        </section>
        {isAdmin && <AdminAll onViewOnChart={onViewOnChart} />}
      </aside>
    </div>
  )
}
