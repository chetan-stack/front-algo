import { Fragment, useEffect, useRef, useState } from 'react'
import { apiFetch } from './api'
import StrategyTrades from './StrategyTrades'
import { configPayload } from './tradingConfig'
import { ConfirmHistory } from './OrderConfirm'
import { chartTarget } from './chartTarget'
import { fmtPnl, parseProfit } from './pnl'
import { useAlerts, latestOrderAlert, OrderAlert, ORDER_ALERT_STYLE, useMarketState, IndexStatus } from './orderAlerts'

const box = { background: '#1e222d', border: '1px solid #2a2e39', borderRadius: 6, padding: 12 }
const input = { background: '#131722', color: '#d1d4dc', border: '1px solid #2a2e39', borderRadius: 4, padding: '4px 8px', width: 90 }
const th = { textAlign: 'left', padding: '6px 10px', color: '#787b86', fontWeight: 500, fontSize: 12, borderBottom: '1px solid #2a2e39' }
const td = { padding: '6px 10px', borderBottom: '1px solid #1e222d' }
// storeorder 'orderterm' in lower case — the crypto bot wrote 'Hold' / 'Exit' for longs,
// which hid View chart / Exit for them
const term = (o) => String(o?.orderterm ?? '').toLowerCase()

function profitColor(v) {
  const n = typeof v === 'string' ? parseFloat(v) : v
  return n > 0 ? '#26a69a' : n < 0 ? '#ef5350' : '#d1d4dc'
}

// Section heading: icon + title, optional right-side content.
function Title({ icon, children, right }) {
  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', marginBottom: 2 }}>
      <span style={{ fontSize: 16 }}>{icon}</span>
      <b style={{ fontSize: 15, color: '#fff' }}>{children}</b>
      {right && <span style={{ marginLeft: 'auto', display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>{right}</span>}
    </div>
  )
}

// Month P&L as a calendar: one cell per day, colour strength = size of the day's profit / loss.
function MonthCalendar({ month, breakdown, fmt }) {
  const [y, m] = month.split('-').map(Number)
  if (!y || !m) return null
  const days = new Date(y, m, 0).getDate()
  const lead = (new Date(y, m - 1, 1).getDay() + 6) % 7  // Monday first
  const max = Math.max(1, ...Object.values(breakdown).map((v) => Math.abs(Number(v.profit) || 0)))
  const cells = [...Array(lead).fill(null), ...Array.from({ length: days }, (_, i) => i + 1)]
  return (
    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(7, minmax(0, 1fr))', gap: 4, marginTop: 10 }}>
      {['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'].map((d) => <div key={d} style={{ color: '#787b86', fontSize: 11, textAlign: 'center' }}>{d}</div>)}
      {cells.map((day, i) => {
        if (!day) return <div key={`x${i}`} />
        const v = breakdown[`${month}-${String(day).padStart(2, '0')}`]
        const p = Number(v?.profit) || 0
        const a = v ? 0.12 + 0.6 * Math.abs(p) / max : 0
        return (
          <div key={day} title={v ? `${v.day} ${day}: ${fmt(p)} · ${v.orders} orders · ${v.stoplosses} losing` : 'no trades'}
            style={{ minHeight: 52, borderRadius: 6, padding: '4px 6px', border: '1px solid #2a2e39', overflow: 'hidden',
              background: v ? (p >= 0 ? `rgba(38,166,154,${a})` : `rgba(239,83,80,${a})`) : 'transparent' }}>
            <div style={{ fontSize: 11, color: v ? '#fff' : '#4a4f5c' }}>{day}</div>
            {v && <div style={{ fontSize: 12, fontWeight: 700, color: '#fff', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{fmt(p)}</div>}
            {v && <div style={{ fontSize: 10, color: 'rgba(255,255,255,.75)' }}>{v.orders} ord · {v.stoplosses} L</div>}
          </div>)
      })}
    </div>
  )
}

export default function TradingPanel({ onViewOnChart, market = 'india', onOpenStrategies }) {
  const prefix = market === 'crypto' ? '/api/crypto/trading' : '/api/trading'
  const [data, setData] = useState(null)
  const alerts = useAlerts()
  const marketState = useMarketState(market)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)
  const [date, setDate] = useState(() => new Date().toISOString().slice(0, 10))
  const [stratPnl, setStratPnl] = useState(null)  // My Strategies P&L today (paper + live), reported by <StrategyTrades>
  const [month, setMonth] = useState(() => new Date().toISOString().slice(0, 7))
  const [config, setConfig] = useState(null)
  const [savingConfig, setSavingConfig] = useState(false)
  const [orderEdits, setOrderEdits] = useState({})
  const [savingOrder, setSavingOrder] = useState(null)
  const [chartLoading, setChartLoading] = useState(null)
  const [expandedSignal, setExpandedSignal] = useState(null)
  const [cryptoQuery, setCryptoQuery] = useState('')
  const [cryptoUnderlying, setCryptoUnderlying] = useState('BTC')
  // withmoney (india): the broker is the source of truth for what's held and
  // what executed — positions (qty, avg price, LTP, P&L) and the order book —
  // not the bot's own database, which can't see partial fills, rejected exits
  // or trades placed in the AngelOne app. Uses the SAVED setting, not an
  // unsaved checkbox tick.
  const brokerMode = market === 'india' && !!data?.form_data?.withmoney
  const [broker, setBroker] = useState({ positions: [], orders: [], error: null, loaded: false })
  useEffect(() => {
    if (!brokerMode) return
    let cancelled = false
    async function poll() {
      try {
        const [p, o] = await Promise.all([
          apiFetch(`${prefix}/positions`).then((r) => r.json()),
          apiFetch(`${prefix}/orderbook`).then((r) => r.json()),
        ])
        if (cancelled) return
        const err = [p, o].find((x) => x.status !== 'success')
        setBroker({ positions: p.positions || [], orders: o.orders || [], error: err ? (err.message || 'broker request failed') : null, loaded: true })
      } catch (e) {
        if (!cancelled) setBroker((b) => ({ ...b, error: e.message, loaded: true }))
      }
    }
    // AngelOne allows 1 getPosition + 1 getOrderBook per second for the WHOLE
    // account (bots included); a hidden tab needn't spend any of it.
    poll()
    const id = setInterval(() => { if (!document.hidden) poll() }, 15000)
    const onVisible = () => { if (!document.hidden) poll() }
    document.addEventListener('visibilitychange', onVisible)
    return () => { cancelled = true; clearInterval(id); document.removeEventListener('visibilitychange', onVisible) }
  }, [brokerMode, prefix])
  // "Margin needed per order (now)": the dashboard prices the next order the strategy
  // would place (India: CE/PE premium x qty; crypto: futures notional / leverage, or
  // the ATM call/put premium). Loaded once per page load (refresh the page for new
  // prices) and after Save config; no timer, to keep the browser and bots light.
  const [margin, setMargin] = useState(null)
  async function loadMargin() {
    try {
      const d = await (await apiFetch(`${prefix}/margin-estimate`)).json()
      setMargin(d.status === 'success' ? d : null)
    } catch { setMargin(null) }
  }
  useEffect(() => { loadMargin() }, [prefix])
  const inr = (v) => `₹${Number(v).toLocaleString('en-IN', { maximumFractionDigits: 0 })}`
  // crypto: USD and, when a USD→INR rate is known (setting or live market rate), rupees too
  const money = (v) => v == null ? '—'
    : market !== 'crypto' ? inr(v)
    : `$${Number(v).toLocaleString('en-US', { maximumFractionDigits: 2 })}${margin?.usd_inr ? ` (${inr(v * margin.usd_inr)})` : ''}`
  const [cryptoResults, setCryptoResults] = useState(null)
  const [cryptoSearchBusy, setCryptoSearchBusy] = useState(false)

  // Adds closed My Strategies trades (by exit day) into the bot's month data, so the month card, win rate and calendar
  // count both. Strategy endpoint down -> bot numbers only.
  async function withStrategyMonth(d) {
    const mw = d.monthwisedata
    if (!mw?.dailyBreakdown) return d
    let days = {}
    try { days = (await (await apiFetch(`/api/strategy/month?market=${market}&month=${month}`)).json()).days || {} } catch { return d }
    const br = { ...mw.dailyBreakdown }
    let sp = 0, so = 0, sl = 0
    for (const [day, v] of Object.entries(days)) {
      const b = br[day] || { day: new Date(`${day}T00:00:00`).toLocaleDateString('en-US', { weekday: 'long' }), orders: 0, stoplosses: 0, profit: 0 }
      br[day] = { ...b, orders: b.orders + v.orders, stoplosses: b.stoplosses + v.losses, profit: +((Number(b.profit) || 0) + v.profit).toFixed(2) }
      sp += v.profit; so += v.orders; sl += v.losses
    }
    const sorted = Object.fromEntries(Object.entries(br).sort(([a], [b]) => a.localeCompare(b)))
    return { ...d, monthwisedata: { ...mw, dailyBreakdown: sorted, botProfit: Number(mw.totalProfit) || 0, strategyProfit: so ? +sp.toFixed(2) : null,
      totalOrder: mw.totalOrder + so, stoplossOrder: mw.stoplossOrder + sl, totalProfit: +((Number(mw.totalProfit) || 0) + sp).toFixed(2) } }
  }

  const loadSeq = useRef(0)  // only the newest load may update the page (month/date clicked quickly)
  async function load() {
    const seq = ++loadSeq.current
    setLoading(true)
    setError(null)
    try {
      const client = data?.selectclient?.[0]
      const params = new URLSearchParams({ date, month, ...(client ? { selectclient: client } : {}) })
      const res = await apiFetch(`${prefix}/dashboard?${params}`)
      const d = await withStrategyMonth(await res.json())
      if (seq !== loadSeq.current) return
      if (d.status !== 'success') throw new Error(d.message || 'failed to load')
      setData(d)
      setConfig(d.form_data)
    } catch (e) {
      if (seq !== loadSeq.current) return
      setError(e.message)
    }
    setLoading(false)
  }

  useEffect(() => { load() }, [date, month])

  // Crypto: open positions' P&L keeps moving, so refresh orders / trades / totals
  // every 10s while something is open and this tab is visible. Only `data` is
  // replaced — the settings form (`config`) is not, so an edit in progress stays.
  // Needs the crypto dashboard whose page load no longer rewrites the settings
  // file (its reply carries `instrument`); the older one did, and repeated loads
  // could wipe the settings. India's page load still saves its settings, so India
  // is left on manual refresh (a timed save could undo a change the bot just made).
  const autoRefresh = market === 'crypto' && data?.instrument !== undefined &&
    (data?.storeorder || []).some((o) => term(o) === 'hold')

  // Orders / trades / totals only — the settings form (`config`) is left alone.
  async function refreshOrders() {
    try {
      const client = data?.selectclient?.[0]
      const params = new URLSearchParams({ date, month, ...(client ? { selectclient: client } : {}) })
      const d = await withStrategyMonth(await (await apiFetch(`${prefix}/dashboard?${params}`)).json())
      if (d.status === 'success') setData(d)
    } catch { /* backend restarting — next refresh */ }
  }
  const refreshRef = useRef(refreshOrders)
  refreshRef.current = refreshOrders

  useEffect(() => {
    if (!autoRefresh) return
    const id = setInterval(() => { if (!document.hidden) refreshRef.current() }, 10000)
    return () => clearInterval(id)
  }, [autoRefresh])

  // One-off refresh (India and crypto) when coming back to this browser tab or
  // window, or when any chart changes symbol / interval / Live (Chart.jsx fires
  // 'tv:chart-changed', also from another screen of a multi-screen layout) — used
  // to need a manual refresh. Debounced so a burst of changes is one request.
  useEffect(() => {
    let t
    const soon = () => { clearTimeout(t); t = setTimeout(() => { if (!document.hidden) refreshRef.current() }, 400) }
    document.addEventListener('visibilitychange', soon)
    window.addEventListener('focus', soon)
    window.addEventListener('tv:chart-changed', soon)
    return () => {
      clearTimeout(t)
      document.removeEventListener('visibilitychange', soon)
      window.removeEventListener('focus', soon)
      window.removeEventListener('tv:chart-changed', soon)
    }
  }, [])

  async function saveConfig() {
    setSavingConfig(true)
    const payload = configPayload(config, data.selectclient?.[0], market)
    const res = await apiFetch(`${prefix}/config`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
    })
    const d = await res.json()
    setSavingConfig(false)
    if (d.status === 'success') {
      setConfig(d.form_data)
      setData((x) => ({ ...x, form_data: d.form_data }))  // saved copy: unsaved badge, LIVE/PAPER badge
      loadMargin()  // lot size / OTM offset / leverage may have changed
      // crypto: the dashboard lists only the saved "Trade in" instrument — reload
      // so switching Options <-> Futures shows the right orders/totals at once
      if (market === 'crypto') load()
    }
    else setError(d.message)
  }

  async function searchCryptoOptions() {
    setCryptoSearchBusy(true)
    try {
      const params = new URLSearchParams({ underlying: cryptoUnderlying, ...(cryptoQuery ? { query: cryptoQuery } : {}) })
      const res = await apiFetch(`/api/crypto/search?${params}`)
      const d = await res.json()
      setCryptoResults(d.success ? d.results : [])
    } catch (e) {
      setCryptoResults([])
    }
    setCryptoSearchBusy(false)
  }

  async function saveOrder(symbol) {
    setSavingOrder(symbol)
    const edit = orderEdits[symbol] || {}
    const payload = {
      symbol,
      selectclient: data.selectclient?.[0],
      stoplosspoint: edit.stoplosspoint,
      targetpoint: edit.targetpoint,
    }
    const res = await apiFetch(`${prefix}/order`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
    })
    const d = await res.json()
    setSavingOrder(null)
    if (d.status === 'success') load()
    else setError(d.message)
  }

  async function exitOrder(symbol) {
    setSavingOrder(symbol)
    const res = await apiFetch(`${prefix}/exit-order`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ symbol, selectclient: data.selectclient?.[0] }),
    })
    const d = await res.json()
    setSavingOrder(null)
    if (d.status === 'success') load()
    else setError(d.message)
  }

  // A position placed manually in the AngelOne app -> managed by the bot
  // (broker stoploss order, target/SL exit, Exit button, chart box, alerts).
  async function adoptPosition(p) {
    const sl = data.form_data?.loss_points, tgt = data.form_data?.target_points
    const intraday = (p.producttype || 'INTRADAY') === 'INTRADAY'
    if (!confirm(`Let the bot manage ${p.tradingsymbol} (${p.netqty} qty, ${p.producttype})?\n\n` +
      `• A stoploss order is placed at AngelOne ${sl} pts below your average price\n` +
      `• The bot exits it at +${tgt} / -${sl} pts${intraday ? ' and at 15:10' : ''}, selling the broker's actual quantity`)) return
    setSavingOrder(p.tradingsymbol)
    try {
      const res = await apiFetch(`${prefix}/adopt-position`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ symbol: p.tradingsymbol, product: p.producttype }),
      })
      const d = await res.json()
      if (d.status === 'success') load()
      else setError(d.message)
    } catch (e) {
      setError(e.message)
    }
    setSavingOrder(null)
  }

  async function deleteOrder(symbol) {
    if (!confirm(`Remove ${symbol} from the tracked order list? This only affects local tracking data, not any live broker position.`)) return
    setSavingOrder(symbol)
    const res = await apiFetch(`${prefix}/delete-order`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ symbol, selectclient: data.selectclient?.[0] }),
    })
    const d = await res.json()
    setSavingOrder(null)
    if (d.status === 'success') load()
    else setError(d.message)
  }

  async function deleteAllOrders() {
    const symbols = data.storeorder.map((o) => o.symbol)
    if (!confirm(`Remove all ${symbols.length} tracked orders from this list? This only affects local tracking data, not any live broker position or open position — delete only positions you've confirmed are actually closed.`)) return
    setSavingOrder('__all__')
    for (const symbol of symbols) {
      const res = await apiFetch(`${prefix}/delete-order`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ symbol, selectclient: data.selectclient?.[0] }),
      })
      const d = await res.json()
      if (d.status !== 'success') setError(d.message)
    }
    setSavingOrder(null)
    load()
  }

  // Resolves via TradingView search (underlying+strike+right) rather than
  // reconstructing the exact date, since we deliberately don't decode the
  // broker's two different expiry encodings (see contracts.js). Takes the
  // nearest-expiry match — usually right for a weekly-options bot, but not
  // guaranteed to be the *exact* expiry of the held position if multiple exist.
  // TradingView's search interleaves calls and puts regardless of the CE/PE in
  // the query text, so results must be filtered by parsed right, not just [0].
  async function viewOnChart(symbol) {
    setChartLoading(symbol)
    try {
      onViewOnChart(await chartTarget(symbol, market))
    } catch (e) {
      setError(e.message)
    }
    setChartLoading(null)
  }

  if (loading && !data) return <div style={{ padding: 24, color: '#d1d4dc' }}>Loading trading dashboard…</div>
  if (error && !data) return <div style={{ padding: 24, color: '#ef5350' }}>Error: {error} — is the trading bot running on localhost:{market === 'crypto' ? 4101 : 4100}?</div>
  if (!data) return null

  return (
    <div style={{ height: '100%', overflowY: 'auto', color: '#d1d4dc', padding: 16, display: 'flex', flexDirection: 'column', gap: 16 }}>
      {(() => {
        const live = !!data.form_data?.withmoney
        const auto = !!data.form_data?.auto_place_order
        const today = parseProfit(data.allprofit)
        // My Strategies P&L (paper + live) only exists for today; added into Today's card with a breakdown
        const strat = date === new Date().toISOString().slice(0, 10) ? stratPnl : null
        const total = parseProfit(data.totalProfit)
        const mw = data.monthwisedata
        const winRate = mw?.totalOrder ? Math.round(((mw.totalOrder - mw.stoplossOrder) / mw.totalOrder) * 100) : null
        const open = (data.storeorder || []).filter((o) => term(o) === 'hold').length
        const cur = market === 'crypto' ? '' : '₹'
        const monthName = new Date(`${month}-01T00:00:00`).toLocaleDateString('en-IN', { month: 'short', year: 'numeric' })
        const fmt = (v) => { const a = Math.abs(v); return `${v >= 0 ? '+' : '−'}${cur}${a >= 1000 ? Math.round(a).toLocaleString('en-IN') : a.toFixed(2)}` }
        const card = (label, value, sub, color = '#fff', glow) => (
          <div style={{ background: '#1e222d', border: `1px solid ${glow ? `${glow}66` : '#2a2e39'}`, borderRadius: 10, padding: '10px 14px', minWidth: 0,
            boxShadow: glow ? `0 0 24px ${glow}22` : 'none' }}>
            <div style={{ color: '#787b86', fontSize: 11, textTransform: 'uppercase', letterSpacing: 0.6 }}>{label}</div>
            <div style={{ fontSize: 22, fontWeight: 800, color, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{value}</div>
            {sub && <div style={{ fontSize: 12, color: '#787b86', marginTop: 2 }}>{sub}</div>}
          </div>)
        return (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }} className="fade-up">
            <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
              <b style={{ fontSize: 19, color: '#fff' }}>{market === 'crypto' ? '⚡ Crypto trading' : '🤖 India trading'}</b>
              <span title={live ? '"With money" is on: orders go to your broker' : '"With money" is off: simulated orders on live prices'}
                style={{ padding: '3px 12px', borderRadius: 14, fontSize: 12, fontWeight: 800, letterSpacing: 0.5,
                  color: live ? '#fff' : '#4fc3f7', background: live ? 'linear-gradient(135deg,#ef5350,#ff7043)' : 'rgba(79,195,247,.12)', border: live ? 0 : '1px solid #4fc3f7' }}>
                {live ? '💰 LIVE MONEY' : '📝 PAPER MODE'}
              </span>
              <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 12, color: auto ? '#26a69a' : '#787b86' }}>
                <span className={auto ? 'pulse-dot' : ''} style={{ width: 8, height: 8, borderRadius: 4, background: auto ? '#26a69a' : '#4a4f5c' }} />
                {auto ? 'Auto strategy running' : 'Auto strategy off'}
              </span>
              <span style={{ marginLeft: 'auto', display: 'flex', gap: 8, alignItems: 'center' }}>
                <input type="date" value={date} onChange={(e) => { if (!e.target.value) return; setDate(e.target.value); setMonth(e.target.value.slice(0, 7)) }} style={{ ...input, width: 'auto' }} aria-label="Day" />
                <button onClick={load} style={{ ...input, cursor: 'pointer', width: 'auto' }}>{loading ? 'Refreshing…' : '⟳ Refresh'}</button>
              </span>
            </div>
            {error && <span style={{ color: '#ef5350', fontSize: 12 }}>{error}</span>}
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 170px), 1fr))', gap: 10 }}>
              {today ? (() => { const pnl = today.pnl + (strat ?? 0); return card(date === new Date().toISOString().slice(0, 10) ? "Today's P&L" : `P&L ${date}`, fmt(pnl), `${today.orders} orders · ${today.losses} SL${today.brokerage != null ? ` · brokerage ${Math.round(today.brokerage)}` : ''}${strat != null ? ` · bot ${fmt(today.pnl)} + My Strategies ${fmt(strat)}` : ''}`, pnl >= 0 ? '#26a69a' : '#ef5350', pnl >= 0 ? '#26a69a' : '#ef5350') })()
                : card('Today', data.allprofit ?? '—')}
              {card('Open positions', open, open ? 'managed by the exit bot' : 'nothing open', open ? '#ffb74d' : '#fff')}
              {mw && card(`${monthName} P&L`, fmt(Number(mw.totalProfit) || 0), `${mw.totalOrder} orders · ${mw.stoplossOrder} losing${mw.strategyProfit != null ? ` · bot ${fmt(mw.botProfit)} + My Strategies ${fmt(mw.strategyProfit)}` : ''}`,(Number(mw.totalProfit) || 0) >= 0 ? '#26a69a' : '#ef5350')}
              {winRate != null && (
                <div style={{ background: '#1e222d', border: '1px solid #2a2e39', borderRadius: 10, padding: '10px 14px', display: 'flex', alignItems: 'center', gap: 12 }}>
                  <div style={{ width: 52, height: 52, borderRadius: 26, flexShrink: 0, background: `conic-gradient(${winRate >= 50 ? '#26a69a' : '#ef5350'} ${winRate * 3.6}deg, #2a2e39 0)`, display: 'grid', placeItems: 'center' }}>
                    <div style={{ width: 40, height: 40, borderRadius: 20, background: '#1e222d', display: 'grid', placeItems: 'center', fontSize: 13, fontWeight: 800 }}>{winRate}%</div>
                  </div>
                  <div><div style={{ color: '#787b86', fontSize: 11, textTransform: 'uppercase', letterSpacing: 0.6 }}>Win rate</div><div style={{ fontSize: 12, color: '#787b86' }}>{mw.totalOrder - mw.stoplossOrder} of {mw.totalOrder} trades in {monthName} closed in profit</div></div>
                </div>)}
              {total ? card('Last 300 days', fmt(total.pnl), `${total.orders} orders · ${total.losses} SL`, total.pnl >= 0 ? '#26a69a' : '#ef5350') : card('Last 300 days', data.totalProfit ?? '—')}
            </div>
          </div>)
      })()}

      <div style={box} className="tp-config">
        <div style={{ marginBottom: 12 }}>
          <Title icon="⚙️" right={<>
            {JSON.stringify(config) !== JSON.stringify(data.form_data) && <span style={{ color: '#ffb74d', fontSize: 12 }}>● unsaved changes</span>}
            <button onClick={saveConfig} disabled={savingConfig}
              style={{ border: 0, borderRadius: 8, padding: '7px 16px', fontWeight: 700, color: '#fff', cursor: 'pointer', background: 'linear-gradient(135deg, #2962ff, #7c4dff)', boxShadow: '0 3px 12px rgba(41,98,255,.35)' }}>
              {savingConfig ? 'Saving…' : '💾 Save config'}
            </button>
          </>}>Bot settings</Title>
          <div style={{ color: '#787b86', fontSize: 12 }}>Switch markets on or off, set size and risk. Changes apply after Save.</div>
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(180px, 1fr))', gap: 10, fontSize: 13 }}>
          <label style={{ display: 'flex', alignItems: 'center', gap: 6, border: '1px solid #ef5350', borderRadius: 4, padding: '4px 8px' }}>
            <input type="checkbox" checked={!!config.auto_place_order} onChange={(e) => setConfig({ ...config, auto_place_order: e.target.checked })} />
            Auto place order (real money)
          </label>
          <label style={{ display: 'flex', alignItems: 'center', gap: 6 }}
            title="On: every new entry the strategy bot wants to place pops up on screen first - you Place or Reject it (no answer in 60s = skipped). Off: bot places entries automatically. Exits are never asked.">
            <input type="checkbox" checked={!!config.confirm_orders} onChange={(e) => setConfig({ ...config, confirm_orders: e.target.checked })} />
            Ask me before each order
          </label>
          <label style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            <input type="checkbox" checked={!!config.withmoney} onChange={(e) => setConfig({ ...config, withmoney: e.target.checked })} />
            With money
          </label>
          {/* Live-money guards (SmartApi live_trade.py): checked before every live
              entry; exits of open live positions are never blocked. */}
          {market === 'india' && config.withmoney && (
            <>
              <label style={{ display: 'flex', alignItems: 'center', gap: 6, border: '1px solid #ef5350', borderRadius: 4, padding: '4px 8px', color: config.live_halt ? '#ef5350' : undefined }}
                title="Blocks every new live entry (auto, chart, AI). Open positions keep their broker stoploss and normal exits.">
                <input type="checkbox" checked={!!config.live_halt} onChange={(e) => setConfig({ ...config, live_halt: e.target.checked })} />
                Stop new live trades
              </label>
              <label title="Blocks new live entries once today's broker P&L (all positions) reaches this loss. Blank = no cap.">
                Max daily loss ₹ <input style={input} value={config.live_max_daily_loss ?? ''} onChange={(e) => setConfig({ ...config, live_max_daily_loss: e.target.value })} placeholder="no cap" />
              </label>
            </>
          )}
          {market === 'india' && (
            <>
              <label style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                <input type="checkbox" checked={!!config.check_all_level} onChange={(e) => setConfig({ ...config, check_all_level: e.target.checked })} />
                Check all level
              </label>
              <label style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                <input type="checkbox" checked={!!config.confirmwithai} onChange={(e) => setConfig({ ...config, confirmwithai: e.target.checked })} />
                Confirm with AI
              </label>
              <label style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                <input type="checkbox" checked={!!config.send_alert} onChange={(e) => setConfig({ ...config, send_alert: e.target.checked })} />
                Send alert
              </label>
              <label style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                <input type="checkbox" checked={!!config.NIFTY} onChange={(e) => setConfig({ ...config, NIFTY: e.target.checked })} />
                Trade NIFTY <IndexStatus name="NIFTY" state={marketState} alerts={alerts} />
              </label>
              <label style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                <input type="checkbox" checked={!!config.BANKNIFTY} onChange={(e) => setConfig({ ...config, BANKNIFTY: e.target.checked })} />
                Trade BANKNIFTY <IndexStatus name="BANKNIFTY" state={marketState} alerts={alerts} />
              </label>
              <label style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                <input type="checkbox" checked={!!config.SENSEX} onChange={(e) => setConfig({ ...config, SENSEX: e.target.checked })} />
                Trade SENSEX <IndexStatus name="SENSEX" state={marketState} alerts={alerts} />
              </label>
            </>
          )}
          {market === 'crypto' && (
            <>
              <label style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                <input type="checkbox" checked={!!config.BTCUSD} onChange={(e) => setConfig({ ...config, BTCUSD: e.target.checked })} />
                Trade BTC <IndexStatus name="BTC" state={marketState} alerts={alerts} />
              </label>
              <label style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                <input type="checkbox" checked={!!config.ETHUSD} onChange={(e) => setConfig({ ...config, ETHUSD: e.target.checked })} />
                Trade ETH <IndexStatus name="ETH" state={marketState} alerts={alerts} />
              </label>
              <label style={{ display: 'flex', alignItems: 'center', gap: 6 , flexWrap: 'wrap' }}
                title="Gold (Tether Gold) perpetual on Delta Exchange. Trades only when Trade in = Futures.">
                <input type="checkbox" checked={!!config.XAUTUSD} onChange={(e) => setConfig({ ...config, XAUTUSD: e.target.checked })} />
                Trade Gold (XAUT, futures only) <IndexStatus name="XAUT" state={marketState} alerts={alerts} />
              </label>
              {/* Same strategy and signals; only the instrument changes. Futures: a
                  bullish signal buys (long) the coin's perpetual (BTCUSD / ETHUSD), a
                  bearish one sells it (short); exits and P&L use the futures settings. */}
              <label>Trade in
                <select style={{ ...input, width: '100%' }} value={config.instrument || 'options'}
                  onChange={(e) => setConfig({ ...config, instrument: e.target.value })}>
                  <option value="options">Options</option>
                  <option value="futures">Futures (perpetual)</option>
                </select>
                {(config.instrument || 'options') !== (data.instrument || 'options') && (
                  <span style={{ fontSize: 11, color: '#f0b90b' }}>Save to switch trading and the dashboard</span>
                )}
              </label>
              {(config.instrument || 'options') === 'futures' && (
                <>
                  <label title="Contracts per entry. BTCUSD = 0.001 BTC, ETHUSD = 0.01 ETH, XAUTUSD = 0.001 XAUT (gold) per contract.">
                    Futures contracts <input style={input} value={config.futures_qty ?? ''} placeholder="1"
                      onChange={(e) => setConfig({ ...config, futures_qty: e.target.value })} />
                  </label>
                  <label title="Target: USD move in the coin's price from entry (up for a long, down for a short). Blank = Target pts.">
                    Futures target $ <input style={input} value={config.futures_target_points ?? ''} placeholder={config.target_points ?? ''}
                      onChange={(e) => setConfig({ ...config, futures_target_points: e.target.value })} />
                  </label>
                  <label title="Stoploss: USD move against the position. Blank = Loss pts.">
                    Futures stoploss $ <input style={input} value={config.futures_loss_points ?? ''} placeholder={config.loss_points ?? ''}
                      onChange={(e) => setConfig({ ...config, futures_loss_points: e.target.value })} />
                  </label>
                  <label title="The leverage set in your DeltaEx account, used only to show futures margin (notional / leverage). Not sent to DeltaEx. Blank = 200x, DeltaEx's default.">
                    Leverage (x) <input style={input} value={config.futures_leverage ?? ''} placeholder="200"
                      onChange={(e) => setConfig({ ...config, futures_leverage: e.target.value })} />
                  </label>
                </>
              )}
            </>
          )}
          {market === 'crypto' ? (
            // stop_loss = the DAILY STOPLOSS LIMIT: the crypto strategy stops new entries once
            // today's losing trades reach it (stetergy.stetergy). Not a price stoploss.
            <label title="Max losing trades per day. When today's losing trades reach this number, the crypto strategy places no new entries until tomorrow. Open positions are still managed.">
              Daily stoploss limit <input style={input} value={config.stop_loss ?? ''} onChange={(e) => setConfig({ ...config, stop_loss: e.target.value })} />
              {data.today && (
                <span style={{ fontSize: 11, color: Number(data.today.stoplossOrder) >= Number(config.stop_loss) ? '#ef5350' : '#787b86' }}>
                  {' '}used today: {data.today.stoplossOrder} / {config.stop_loss || '—'}
                  {Number(data.today.stoplossOrder) >= Number(config.stop_loss) ? ' (limit reached, no new entries)' : ''}
                </span>
              )}
            </label>
          ) : (
            <label>Stop loss <input style={input} value={config.stop_loss ?? ''} onChange={(e) => setConfig({ ...config, stop_loss: e.target.value })} /></label>
          )}
          {market === 'crypto' && (
            <label title="Used only to show crypto margin in rupees. Blank = live market rate. Set DeltaEx's own conversion rate here if you want its numbers.">
              USD→INR rate <input style={input} value={config.usd_inr ?? ''} placeholder={margin?.usd_inr ? Number(margin.usd_inr).toFixed(2) : 'live'}
                onChange={(e) => setConfig({ ...config, usd_inr: e.target.value })} />
            </label>
          )}
          {market === 'india' && (
            <label>OTM offset <input style={input} value={config.set_otm ?? ''} onChange={(e) => setConfig({ ...config, set_otm: e.target.value })} /></label>
          )}
          {/* Chart.jsx's Buy CE/PE buttons read lotsize from the backend's saved
              config, not from this input directly — typing here only updated
              local state, so a click on the chart still fired with whatever
              was last saved (the "10" default) until "Save config" was
              clicked separately on this page. Saving on blur closes that gap
              without turning every field here into an autosave. */}
          <label>Lot size <input style={input} value={config.lotsize ?? ''} onChange={(e) => setConfig({ ...config, lotsize: e.target.value })} onBlur={saveConfig} /></label>
          {/* crypto futures mode uses its own Futures target/stoploss $ instead */}
          {!(market === 'crypto' && (config.instrument || 'options') === 'futures') && (
            <>
              <label>Target pts <input style={input} value={config.target_points ?? ''} onChange={(e) => setConfig({ ...config, target_points: e.target.value })} /></label>
              <label>Loss pts <input style={input} value={config.loss_points ?? ''} onChange={(e) => setConfig({ ...config, loss_points: e.target.value })} /></label>
            </>
          )}
          {market === 'india' && (
            // Per-index target/stoploss (index_points.py). Blank = the global Target/Loss pts.
            // Stamped on each order at entry; open positions keep the points they entered with.
            <div style={{ gridColumn: '1 / -1', display: 'flex', flexDirection: 'column', gap: 4 }}>
              <span style={{ fontSize: 12, color: '#787b86' }}>Per-index target / stoploss pts (blank = global above)</span>
              {['NIFTY', 'BANKNIFTY', 'SENSEX'].map((idx) => {
                const ip = config.index_points || {}
                const own = ip[idx] || {}
                const set = (k, v) => setConfig({ ...config, index_points: { ...ip, [idx]: { ...own, [k]: v } } })
                const sug = marketState?.[idx]?.suggest
                return (
                  <div key={idx} style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6 }}>
                    <span style={{ width: 84 }}>{idx}</span>
                    <label>Target <input style={{ ...input, width: 60 }} value={own.target ?? ''} placeholder={config.target_points ?? ''}
                      onChange={(e) => set('target', e.target.value)} /></label>
                    <label>Stoploss <input style={{ ...input, width: 60 }} value={own.loss ?? ''} placeholder={config.loss_points ?? ''}
                      onChange={(e) => set('loss', e.target.value)} /></label>
                    {sug && (
                      <span title={sug.why} style={{ fontSize: 11, color: '#f0b90b' }}>
                        Suggested now: target {sug.target} / stoploss {sug.loss}{' '}
                        <button style={{ ...input, width: 'auto', padding: '1px 6px', cursor: 'pointer' }}
                          onClick={() => setConfig({ ...config, index_points: { ...ip, [idx]: { target: String(sug.target), loss: String(sug.loss) } } })}>
                          Use
                        </button>
                      </span>
                    )}
                  </div>
                )
              })}
            </div>
          )}
          {market === 'crypto' && (() => {
            // Per-coin target/stoploss (crypto/coin_points.py). Blank = the global points above.
            // Shows the fields of the active "Trade in" mode: option premium pts or futures USD.
            const fut = (config.instrument || 'options') === 'futures'
            const [tk, lk] = fut ? ['futures_target', 'futures_loss'] : ['target', 'loss']
            const gt = fut ? (config.futures_target_points ?? config.target_points) : config.target_points
            const gl = fut ? (config.futures_loss_points ?? config.loss_points) : config.loss_points
            return (
              <div style={{ gridColumn: '1 / -1', display: 'flex', flexDirection: 'column', gap: 4 }}>
                <span style={{ fontSize: 12, color: '#787b86' }}>
                  Per-coin target / stoploss {fut ? '$ (futures)' : 'pts (options)'} (blank = global above)
                </span>
                {(fut ? ['BTC', 'ETH', 'XAUT'] : ['BTC', 'ETH']).map((coin) => {
                  const cp = config.coin_points || {}
                  const own = cp[coin] || {}
                  const set = (k, v) => setConfig({ ...config, coin_points: { ...cp, [coin]: { ...own, [k]: v } } })
                  // analyst.py: option premium pts (suggest) or futures USD (suggest_futures), like india's per-index rows
                  const sug = marketState?.[coin]?.[fut ? 'suggest_futures' : 'suggest']
                  return (
                    <div key={coin} style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6 }}>
                      <span style={{ width: 84 }}>{coin}</span>
                      <label>Target <input style={{ ...input, width: 60 }} value={own[tk] ?? ''} placeholder={gt ?? ''}
                        onChange={(e) => set(tk, e.target.value)} /></label>
                      <label>Stoploss <input style={{ ...input, width: 60 }} value={own[lk] ?? ''} placeholder={gl ?? ''}
                        onChange={(e) => set(lk, e.target.value)} /></label>
                      {sug && (
                        <span title={sug.why} style={{ fontSize: 11, color: '#f0b90b' }}>
                          Suggested now: target {sug.target} / stoploss {sug.loss}{' '}
                          <button style={{ ...input, width: 'auto', padding: '1px 6px', cursor: 'pointer' }}
                            onClick={() => setConfig({ ...config, coin_points: { ...cp, [coin]: { ...own, [tk]: String(sug.target), [lk]: String(sug.loss) } } })}>
                            Use
                          </button>
                        </span>
                      )}
                    </div>
                  )
                })}
              </div>
            )
          })()}
          {market === 'crypto' && (
            // Entry rules (crypto/stetergy.py setting()): sized by each coin's 5-minute ATR. Blank = default.
            <>
              <label title="The nearest support/resistance must be at least this many ATRs away in the trade's direction. Lower = more trades. Default 2.">
                Room to next level (× ATR) <input style={input} value={config.room_atr ?? ''} placeholder="2"
                  onChange={(e) => setConfig({ ...config, room_atr: e.target.value })} />
              </label>
              <label title="Price counts as touching EMA 9/20 when within this many ATRs of it. Higher = more signals. Default 0.5.">
                EMA touch (× ATR) <input style={input} value={config.touch_atr ?? ''} placeholder="0.5"
                  onChange={(e) => setConfig({ ...config, touch_atr: e.target.value })} />
              </label>
              <label title="Strict = only in a trending market. Relaxed = trending or mixed (skips sideways). Off = no trend check.">
                Trend filter
                <select style={{ ...input, width: '100%' }} value={config.trend_filter || 'relaxed'}
                  onChange={(e) => setConfig({ ...config, trend_filter: e.target.value })}>
                  <option value="relaxed">Relaxed: trending or mixed</option>
                  <option value="strict">Strict: trending only</option>
                  <option value="off">Off</option>
                </select>
              </label>
            </>
          )}
          <label>Range min <input style={input} value={config.trade_range_min ?? ''} onChange={(e) => setConfig({ ...config, trade_range_min: e.target.value })} /></label>
          <label>Range max <input style={input} value={config.trade_range_max ?? ''} onChange={(e) => setConfig({ ...config, trade_range_max: e.target.value })} /></label>
          {market === 'crypto' && (config.instrument || 'options') === 'futures' ? (
            // Futures: which directions to trade. BOTH = long on bullish + short on bearish signals.
            <label>Buy/Sell
              <select style={{ ...input, width: '100%' }} value={config.buy_or_sell || 'BUY'} onChange={(e) => setConfig({ ...config, buy_or_sell: e.target.value })}>
                <option value="BUY">BUY — longs only</option>
                <option value="SELL">SELL — shorts only</option>
                <option value="BOTH">BOTH — long + short</option>
              </select>
            </label>
          ) : (
            <label>Buy/Sell
              {/* options have no BOTH; a BOTH saved while in futures shows (and saves) as BUY here */}
              <select style={{ ...input, width: '100%' }} value={config.buy_or_sell === 'BOTH' ? 'BUY' : (config.buy_or_sell ?? 'BUY')} onChange={(e) => setConfig({ ...config, buy_or_sell: e.target.value })}>
                <option>BUY</option><option>SELL</option>
              </select>
            </label>
          )}
          {market === 'india' && (
            <label>Side
              <select style={{ ...input, width: '100%' }} value={config.buy_or_sell_side ?? 'BOTH'} onChange={(e) => setConfig({ ...config, buy_or_sell_side: e.target.value })}>
                <option>BOTH</option><option>CALL</option><option>PUT</option>
              </select>
            </label>
          )}
        </div>
        {(config.confirm_orders || data.form_data?.confirm_orders) && <ConfirmHistory market={market} />}
      </div>

      {market === 'crypto' && data.hidden_open?.length > 0 && (
        <div style={{ ...box, borderColor: '#f0b90b', fontSize: 13 }}>
          <div style={{ color: '#f0b90b' }}>
            Still open from {data.instrument === 'futures' ? 'options' : 'futures'} trading (this page lists {data.instrument || 'options'} only).
            The exit bot keeps managing {data.hidden_open.length === 1 ? 'it' : 'them'} to target/stoploss:
          </div>
          {data.hidden_open.map((h) => (
            <div key={`${h.symbol}-${h.createddate}`} style={{ color: '#d1d4dc', marginTop: 4 }}>
              {h.symbol} · {h.lotsize > 0 ? 'long' : 'short'} {Math.abs(h.lotsize)} · entry {h.entry} · since {String(h.createddate).slice(0, 16)}
            </div>
          ))}
        </div>
      )}

      {brokerMode && (
        <div style={box}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <Title icon="📍">Positions — from broker (live money)</Title>
            <span style={{ fontSize: 12, color: '#787b86' }}>AngelOne · refreshes every 8s</span>
          </div>
          {broker.error && <div style={{ color: '#ef5350', fontSize: 12, marginTop: 6 }}>Broker: {broker.error}</div>}
          {!broker.loaded ? <div style={{ color: '#787b86', marginTop: 8 }}>Loading…</div> : broker.positions.length === 0 ? (
            <div style={{ color: '#787b86', marginTop: 8 }}>No positions at the broker today.</div>
          ) : (
            <div style={{ overflowX: 'auto', marginTop: 8 }}>
              <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 13 }}>
                <thead><tr>
                  <th style={th}>Symbol</th><th style={th}>Status</th><th style={th}>Net qty</th><th style={th}>Lots</th>
                  <th style={th}>Buy avg</th><th style={th}>Sell avg</th><th style={th}>LTP</th><th style={th}>P&amp;L</th>
                  <th style={th}>Target / SL pt</th><th style={th} colSpan={2}></th>
                </tr></thead>
                <tbody>
                  {broker.positions.map((p) => {
                    const netqty = Number(p.netqty) || 0
                    const open = netqty !== 0
                    const pnl = Number(p.pnl ?? (Number(p.realised || 0) + Number(p.unrealised || 0)))
                    const tracked = (data.storeorder || []).find((o) => o.symbol === p.tradingsymbol)
                    const since = (data.fetchdata || []).filter((t) => t.script === p.tradingsymbol).map((t) => t.createddate).sort().at(-1)
                    const pAlert = open ? latestOrderAlert(alerts, p.tradingsymbol, since) : null
                    const hi = pAlert ? ORDER_ALERT_STYLE[pAlert.kind].color : null
                    const busy = savingOrder === p.tradingsymbol
                    return (
                      <Fragment key={`${p.tradingsymbol}-${p.producttype}`}>
                        <tr style={hi ? { background: `${hi}1f`, boxShadow: `inset 3px 0 0 ${hi}` } : undefined}>
                          <td style={td}>{p.tradingsymbol}</td>
                          <td style={{ ...td, color: open ? '#26a69a' : '#787b86' }}>{open ? (netqty > 0 ? 'Open (long)' : 'Open (short)') : 'Closed'}</td>
                          <td style={td}>{netqty}</td>
                          <td style={td}>{Number(p.lotsize) ? Math.abs(netqty) / Number(p.lotsize) : '—'}</td>
                          <td style={td}>{p.buyavgprice}</td>
                          <td style={td}>{p.sellavgprice}</td>
                          <td style={td}>{p.ltp}</td>
                          <td style={{ ...td, color: profitColor(pnl) }}>{Number.isFinite(pnl) ? pnl.toFixed(2) : '—'}</td>
                          <td style={td}>{tracked ? `${tracked.targetpoint} / ${tracked.stoplosspoint}` : '—'}</td>
                          <td style={td}>
                            {open && (
                              <button onClick={() => viewOnChart(p.tradingsymbol)} disabled={chartLoading === p.tradingsymbol} style={{ ...input, cursor: 'pointer', width: 'auto' }}>
                                {chartLoading === p.tradingsymbol ? '…' : 'View chart'}
                              </button>
                            )}
                          </td>
                          <td style={td}>
                            {open && tracked && term(tracked) === 'hold' && (
                              <button onClick={() => exitOrder(p.tradingsymbol)} disabled={busy} style={{ ...input, cursor: 'pointer', width: 'auto' }}>
                                {busy ? '…' : 'Exit'}
                              </button>
                            )}
                            {open && netqty > 0 && !(tracked && term(tracked) === 'hold') && (
                              <button onClick={() => adoptPosition(p)} disabled={busy} title="Placed manually in the AngelOne app — let the bot manage it"
                                style={{ ...input, cursor: 'pointer', width: 'auto', borderColor: '#2962ff', color: '#2962ff' }}>
                                {busy ? '…' : 'Manage'}
                              </button>
                            )}
                          </td>
                        </tr>
                        {pAlert && (
                          <tr style={{ background: `${hi}14` }}>
                            <td style={td} colSpan={11}><OrderAlert alert={pAlert} /></td>
                          </tr>
                        )}
                      </Fragment>
                    )
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {brokerMode && broker.orders.length > 0 && (
        <div style={box}>
          <Title icon="🧾">Trade history — from broker order book (today)</Title>
          <div style={{ overflowX: 'auto', marginTop: 8 }}>
            <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 13 }}>
              <thead><tr>
                <th style={th}>Time</th><th style={th}>Symbol</th><th style={th}>Side</th><th style={th}>Qty</th>
                <th style={th}>Filled</th><th style={th}>Avg price</th><th style={th}>Status</th><th style={th}>Broker message</th>
              </tr></thead>
              <tbody>
                {[...broker.orders].sort((a, b) => String(b.updatetime || '').localeCompare(String(a.updatetime || ''))).map((o) => {
                  const st = (o.status || o.orderstatus || '').toLowerCase()
                  return (
                    <tr key={o.orderid || `${o.tradingsymbol}-${o.updatetime}`}>
                      <td style={td}>{o.updatetime || o.exchtime || '—'}</td>
                      <td style={td}>{o.tradingsymbol}</td>
                      <td style={{ ...td, color: o.transactiontype === 'BUY' ? '#26a69a' : '#ef5350' }}>{o.transactiontype}</td>
                      <td style={td}>{o.quantity}</td>
                      <td style={td}>{o.filledshares ?? '—'}</td>
                      <td style={td}>{o.averageprice}</td>
                      <td style={{ ...td, color: st === 'complete' ? '#26a69a' : st === 'rejected' || st === 'cancelled' ? '#ef5350' : '#d1d4dc' }}>{o.status || o.orderstatus}</td>
                      <td style={{ ...td, color: '#787b86' }}>{o.text || ''}</td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {margin && market !== 'crypto' && (
        // India: NIFTY / BANKNIFTY / SENSEX always, ATM CE/PE at the current spot,
        // qty = lots x lot size, margin = premium x qty (webviewdataapi.margin_estimate).
        <div style={box}>
          <Title icon="💳" right={<span style={{ fontSize: 11, color: '#787b86' }}>prices at {margin.at} · refresh the page for new prices</span>}>Margin required per order</Title>
          <div style={{ overflowX: 'auto', marginTop: 8 }}>
            <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 13 }}>
              <thead><tr>
                <th style={th}>Index</th><th style={th}>Spot</th><th style={th}>ATM strike</th>
                <th style={th}>CE premium</th><th style={th}>PE premium</th><th style={th}>Quantity</th>
                <th style={th}>Margin min – max (ATM)</th>
                {margin.set_otm ? <th style={th}>Margin at {margin.set_otm} pts OTM (what the strategy buys)</th> : null}
              </tr></thead>
              <tbody>
                {Object.entries(margin.indices || {}).map(([name, m]) => (
                  <tr key={name} style={{ opacity: m.enabled ? 1 : 0.55 }}>
                    <td style={td}><b>{name}</b>{!m.enabled && <span style={{ fontSize: 11, color: '#787b86' }}> (not traded)</span>}</td>
                    {m.error ? (
                      <td style={{ ...td, color: '#787b86' }} colSpan={margin.set_otm ? 7 : 6}>price unavailable ({m.error})</td>
                    ) : (
                      <>
                        <td style={td}>{m.spot.toLocaleString('en-IN', { maximumFractionDigits: 2 })}</td>
                        <td style={td} title={`${m.atm.ce.symbol} / ${m.atm.pe.symbol}`}>{m.atm.ce.strike}</td>
                        <td style={td} title={`${m.atm.ce.premium} x ${m.qty} = ${money(m.atm.ce.margin)}`}>{m.atm.ce.premium} → {money(m.atm.ce.margin)}</td>
                        <td style={td} title={`${m.atm.pe.premium} x ${m.qty} = ${money(m.atm.pe.margin)}`}>{m.atm.pe.premium} → {money(m.atm.pe.margin)}</td>
                        <td style={td}>{m.lots} lot{m.lots === 1 ? '' : 's'} x {m.lot_size} = <b>{m.qty}</b></td>
                        <td style={td}><b>{money(m.min)} – {money(m.max)}</b></td>
                        {margin.set_otm ? (
                          <td style={td} title={m.otm ? `CE ${m.otm.ce.symbol} ${m.otm.ce.premium} · PE ${m.otm.pe.symbol} ${m.otm.pe.premium}` : ''}>
                            {m.otm ? `${money(m.otm.min)} – ${money(m.otm.max)}` : '—'}
                          </td>
                        ) : null}
                      </>
                    )}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div style={{ fontSize: 11, color: '#787b86', marginTop: 4 }}>
            {margin.buy_or_sell === 'SELL'
              ? 'Buy/Sell is SELL: option selling (hedged) needs the broker margin, which is higher and not shown here. These are option-buying amounts.'
              : 'Option buying: margin = premium x quantity (the full premium is paid). Quantity = your lot size setting x the index lot size.'}
          </div>
        </div>
      )}

      {margin && market === 'crypto' && (
        <div style={box}>
          <Title icon="💳" right={<span style={{ fontSize: 11, color: '#787b86' }}>prices at {margin.at} · refresh the page for new prices</span>}>Margin required per order</Title>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 16, marginTop: 6, fontSize: 13 }}>
            {Object.entries(margin.coins || {}).map(([name, m]) => (
              <span key={name} title={m.legs ? m.legs.map((l) => `${l.symbol}: ${l.premium} x ${l.qty} = ${money(l.margin)}`).join('\n') : m.error || ''}>
                <b>{name}</b>{' '}
                {m.error ? <span style={{ color: '#787b86' }}>n/a ({m.error})</span>
                  : m.min === m.max ? money(m.min) : `${money(m.min)} – ${money(m.max)}`}
                {!m.error && m.qty ? <span style={{ fontSize: 11, color: '#787b86' }}> ({m.price} x {m.qty})</span> : null}
              </span>
            ))}
          </div>
          <div style={{ fontSize: 11, color: '#787b86', marginTop: 4 }}>
            {margin.usd_inr ? `₹ at 1 USD = ₹${Number(margin.usd_inr).toFixed(2)} (${margin.usd_inr_source}). ` : 'No USD→INR rate available, set one in "USD→INR rate". '}
            {margin.instrument === 'futures'
              ? `Futures: price x contracts x contract size / ${margin.leverage}x leverage${margin.leverage_is_default ? ' (DeltaEx default; set Leverage to match your account)' : ''}.`
              : 'Options: premium of the ATM call / put x 5 contracts x contract size (the bot buys 5).'}
          </div>
        </div>
      )}

      <StrategyTrades market={market} onTodayPnl={setStratPnl} onViewOnChart={onViewOnChart} onOpenStrategies={onOpenStrategies} />

      {!brokerMode && data.storeorder?.length > 0 && (
        <div style={box}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <Title icon="📂">Open / recent orders</Title>
            <button
              onClick={deleteAllOrders} disabled={savingOrder === '__all__'}
              style={{ ...input, cursor: 'pointer', width: 'auto', borderColor: '#ef5350', color: '#ef5350' }}
            >
              {savingOrder === '__all__' ? 'Deleting…' : 'Delete all'}
            </button>
          </div>
          <div style={{ overflowX: 'auto', marginTop: 8 }}>
            <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 13 }}>
              <thead><tr>
                <th style={th}>Symbol</th><th style={th}>Status</th><th style={th}>Term</th><th style={th}>Trend</th>
                <th style={th}>Profit</th><th style={th}>Stoploss pt</th><th style={th}>Target pt</th><th style={th} colSpan={4}></th>
              </tr></thead>
              <tbody>
                {[...data.storeorder].sort((a, b) => (term(b) === 'hold') - (term(a) === 'hold')).map((o) => {
                  const edit = orderEdits[o.symbol] || { stoplosspoint: o.stoplosspoint, targetpoint: o.targetpoint }
                  const busy = savingOrder === o.symbol || savingOrder === '__all__'
                  // Entry time of this symbol's newest trade in today's history, so
                  // alerts from an earlier position on the same symbol don't show.
                  const since = (data.fetchdata || []).filter((t) => t.script === o.symbol).map((t) => t.createddate).sort().at(-1)
                  // Only open positions, and only the newest alert.
                  const oAlert = term(o) === 'hold' ? latestOrderAlert(alerts, o.symbol, since) : null
                  const hi = oAlert ? ORDER_ALERT_STYLE[oAlert.kind].color : null
                  return (
                    <Fragment key={o.symbol}>
                    <tr style={hi ? { background: `${hi}1f`, boxShadow: `inset 3px 0 0 ${hi}` } : term(o) === 'hold' ? { boxShadow: 'inset 3px 0 0 #26a69a' } : { opacity: 0.72 }}>
                      <td style={{ ...td, fontWeight: 600 }}>{o.symbol}</td>
                      <td style={td}>{o.orderstatus}</td>
                      <td style={td}>{term(o) === 'hold'
                        ? <span style={{ padding: '1px 9px', borderRadius: 10, fontSize: 11, fontWeight: 800, color: '#26a69a', background: 'rgba(38,166,154,.15)', boxShadow: '0 0 10px rgba(38,166,154,.35)' }}>● OPEN</span>
                        : <span style={{ padding: '1px 9px', borderRadius: 10, fontSize: 11, color: '#787b86', background: '#2a2e39' }}>{o.orderterm || '—'}</span>}</td>
                      <td style={td}>{o.trend}</td>
                      <td style={td}><span style={{ padding: '2px 8px', borderRadius: 6, fontWeight: 700, color: profitColor(o.profit),
                        background: Number(o.profit) > 0 ? 'rgba(38,166,154,.12)' : Number(o.profit) < 0 ? 'rgba(239,83,80,.12)' : 'transparent' }}>{fmtPnl(o.profit, market, o.symbol)}</span></td>
                      <td style={td}>
                        <input style={input} value={edit.stoplosspoint} onChange={(e) => setOrderEdits({ ...orderEdits, [o.symbol]: { ...edit, stoplosspoint: e.target.value } })} />
                      </td>
                      <td style={td}>
                        <input style={input} value={edit.targetpoint} onChange={(e) => setOrderEdits({ ...orderEdits, [o.symbol]: { ...edit, targetpoint: e.target.value } })} />
                      </td>
                      <td style={td}>
                        {term(o) === 'hold' && (
                          <button onClick={() => viewOnChart(o.symbol)} disabled={chartLoading === o.symbol} style={{ ...input, cursor: 'pointer', width: 'auto' }}>
                            {chartLoading === o.symbol ? '…' : 'View chart'}
                          </button>
                        )}
                      </td>
                      <td style={td}>
                        <button onClick={() => saveOrder(o.symbol)} disabled={busy} style={{ ...input, cursor: 'pointer', width: 'auto' }}>
                          {busy ? '…' : 'Save'}
                        </button>
                      </td>
                      <td style={td}>
                        <button onClick={() => exitOrder(o.symbol)} disabled={busy || term(o) === 'exit'} style={{ ...input, cursor: 'pointer', width: 'auto' }}>
                          {term(o) === 'exit' ? 'Exited' : 'Exit'}
                        </button>
                      </td>
                      <td style={td}>
                        <button onClick={() => deleteOrder(o.symbol)} disabled={busy} style={{ ...input, cursor: 'pointer', width: 'auto', borderColor: '#ef5350', color: '#ef5350' }}>
                          Delete
                        </button>
                      </td>
                    </tr>
                    {oAlert && (
                      <tr style={{ background: `${hi}14` }}>
                        <td style={td} colSpan={11}><OrderAlert alert={oAlert} /></td>
                      </tr>
                    )}
                    </Fragment>
                  )
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {market === 'crypto' && data.instrument !== 'futures' && (
        <div style={box}>
          <Title icon="🔎">Search options contracts</Title>
          <div style={{ color: '#787b86', fontSize: 11, marginTop: 2, marginBottom: 8 }}>
            Real, currently-live DeltaEx contracts — not TradingView (it only lists CME's unrelated bitcoin options).
          </div>
          <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
            <select style={{ ...input, width: 90 }} value={cryptoUnderlying} onChange={(e) => setCryptoUnderlying(e.target.value)}>
              <option value="BTC">BTC</option>
              <option value="ETH">ETH</option>
            </select>
            <input
              style={{ ...input, width: 160 }} placeholder="strike or symbol"
              value={cryptoQuery} onChange={(e) => setCryptoQuery(e.target.value)}
              onKeyDown={(e) => e.key === 'Enter' && searchCryptoOptions()}
            />
            <button onClick={searchCryptoOptions} disabled={cryptoSearchBusy} style={{ ...input, cursor: 'pointer', width: 'auto', background: '#2a2e39' }}>
              {cryptoSearchBusy ? 'Searching…' : 'Search'}
            </button>
          </div>
          {cryptoResults && (
            <div style={{ overflowX: 'auto', marginTop: 10, maxHeight: 260, overflowY: 'auto' }}>
              <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 13 }}>
                <thead><tr>
                  <th style={th}>Symbol</th><th style={th}>Type</th><th style={th}>Strike</th><th style={th}>Expiry</th><th style={th}></th>
                </tr></thead>
                <tbody>
                  {cryptoResults.length === 0 ? (
                    <tr><td colSpan={5} style={{ ...td, color: '#787b86' }}>No live contracts matched.</td></tr>
                  ) : cryptoResults.map((r) => (
                    <tr key={r.symbol}>
                      <td style={td}>{r.symbol}</td>
                      <td style={{ ...td, color: r.type === 'call' ? '#26a69a' : '#ef5350' }}>{r.type}</td>
                      <td style={td}>{r.strike}</td>
                      <td style={td}>{new Date(r.expiry).toLocaleDateString()}</td>
                      <td style={td}>
                        <button
                          onClick={() => onViewOnChart({ symbol: r.symbol, label: `${r.symbol} — ${r.description}` })}
                          style={{ ...input, cursor: 'pointer', width: 'auto' }}
                        >
                          View chart
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {data.store?.length > 0 && (
        <div style={box}>
          <Title icon="📡" right={<span style={{ fontSize: 11, color: '#787b86' }}>click a row for the reasoning</span>}>Live signals</Title>
          <div style={{ overflowX: 'auto', marginTop: 8 }}>
            <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 13 }}>
              <thead><tr>
                <th style={th}>Symbol</th><th style={th}>Trend</th><th style={th}>Signal</th>
                <th style={th}>Price</th><th style={th}>Support</th><th style={th}>Resistance</th><th style={th}></th>
              </tr></thead>
              <tbody>
                {data.store.map((s) => {
                  const expanded = expandedSignal === s.symbol
                  return (
                    <Fragment key={s.symbol}>
                      <tr
                        onClick={() => setExpandedSignal(expanded ? null : s.symbol)}
                        style={{ cursor: 'pointer' }}
                      >
                        <td style={td}>{s.symbol}</td>
                        <td style={td}><span style={{ padding: '1px 9px', borderRadius: 10, fontSize: 11, fontWeight: 700, textTransform: 'uppercase',
                          color: s.trend === 'buy' ? '#26a69a' : s.trend === 'sell' ? '#ef5350' : '#d1d4dc', background: s.trend === 'buy' ? 'rgba(38,166,154,.15)' : s.trend === 'sell' ? 'rgba(239,83,80,.15)' : '#2a2e39' }}>{s.trend || '—'}</span></td>
                        <td style={td}>{s.mainsignal}</td>
                        <td style={td}>{s.current_price}</td>
                        <td style={td}>{s.support}</td>
                        <td style={td}>{s.resistance}</td>
                        <td style={{ ...td, color: '#787b86' }}>{expanded ? '▲' : '▼'}</td>
                      </tr>
                      {expanded && (
                        <tr>
                          <td colSpan={7} style={{ ...td, background: '#131722' }}>
                            <div style={{ display: 'grid', gap: 10 }}>
                              <div>
                                <div style={{ color: '#787b86', fontSize: 11, marginBottom: 2 }}>Buy conditions</div>
                                <div style={{ whiteSpace: 'pre-wrap' }}>{s.returncorebuy}</div>
                              </div>
                              <div>
                                <div style={{ color: '#787b86', fontSize: 11, marginBottom: 2 }}>Sell conditions</div>
                                <div style={{ whiteSpace: 'pre-wrap' }}>{s.returncoresell}</div>
                              </div>
                              <div>
                                <div style={{ color: '#787b86', fontSize: 11, marginBottom: 2 }}>Trend message</div>
                                <div style={{ whiteSpace: 'pre-wrap' }}>{s.trend_message}</div>
                              </div>
                              <div>
                                <div style={{ color: '#787b86', fontSize: 11, marginBottom: 2 }}>Sideways info</div>
                                <div style={{ whiteSpace: 'pre-wrap' }}>{s.sideways_info}</div>
                              </div>
                              <div>
                                <div style={{ color: '#787b86', fontSize: 11, marginBottom: 2 }}>Fibonacci levels</div>
                                <div style={{ whiteSpace: 'pre-wrap', fontFamily: 'monospace', fontSize: 12 }}>{s.fibonacci_levels}</div>
                              </div>
                            </div>
                          </td>
                        </tr>
                      )}
                    </Fragment>
                  )
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {!brokerMode && data.fetchdata?.length > 0 && (
        <div style={box}>
          <Title icon="🧾">Trade history — {date}</Title>
          <div style={{ overflowX: 'auto', marginTop: 8 }}>
            <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 13 }}>
              <thead><tr>
                <th style={th}>ID</th><th style={th}>Script</th><th style={th}>Token</th><th style={th}>Lot size</th>
                <th style={th}>Buy price</th><th style={th}>Exit price</th><th style={th}>Trailing SL</th>
                <th style={th}>Target price</th><th style={th}>Max price</th><th style={th}>Margin</th><th style={th}>Profit</th><th style={th}>Created</th>
              </tr></thead>
              <tbody>
                {data.fetchdata.map((t) => (
                  <tr key={t.id}>
                    <td style={td}>{t.id}</td>
                    <td style={td}>{t.script}</td>
                    <td style={td}>{t.token}</td>
                    <td style={td}>{t.lotsize}</td>
                    <td style={td}>{t.buyPrice}</td>
                    <td style={td}>{t.nltp}</td>
                    <td style={td}>{t.trailing_stoploss_price}</td>
                    <td style={td}>{t.target_price}</td>
                    <td style={td}>{t.max_price_achieved}</td>
                    <td style={td} title={market === 'crypto' ? 'Open positions only (a closed row keeps no quantity)' : 'Premium x quantity'}>{money(t.margin)}</td>
                    <td style={{ ...td, color: profitColor(t.profit) }}>{typeof t.profit === 'number' ? (market === 'crypto' ? fmtPnl(t.profit, market, t.script) : t.profit.toFixed(2)) : t.profit}</td>
                    <td style={td}>{t.createddate}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {data.monthwisedata?.dailyBreakdown && (
        <div style={box}>
          <Title icon="📅" right={<>
            {(() => {
              const shift = (n) => { const [y, m] = month.split('-').map(Number); const d = new Date(y, m - 1 + n, 1); setMonth(`${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`) }
              const thisMonth = new Date().toISOString().slice(0, 7)
              return <>
                <button onClick={() => shift(-1)} style={{ ...input, width: 'auto', cursor: 'pointer' }} title="Previous month" aria-label="Previous month">‹ Prev</button>
                <input type="month" value={month} max={thisMonth} onChange={(e) => e.target.value && setMonth(e.target.value)} style={{ ...input, width: 'auto' }} aria-label="Month" />
                <button onClick={() => shift(1)} disabled={month >= thisMonth} style={{ ...input, width: 'auto', cursor: 'pointer' }} title="Next month" aria-label="Next month">Next ›</button>
                {month !== thisMonth && <button onClick={() => setMonth(thisMonth)} style={{ ...input, width: 'auto', cursor: 'pointer', color: '#2962ff' }}>This month</button>}
                {loading && <span style={{ color: '#787b86', fontSize: 12 }}>loading…</span>}
              </>
            })()}
          </>}>
            Month calendar — {data.monthwisedata.totalOrder} orders, {data.monthwisedata.stoplossOrder} losing, total <span style={{ color: profitColor(data.monthwisedata.totalProfit) }}>{data.monthwisedata.totalProfit}</span>
          </Title>
          <MonthCalendar month={month} breakdown={data.monthwisedata.dailyBreakdown}
            fmt={(v) => { const a = Math.abs(v); return `${v >= 0 ? '+' : '−'}${market === 'crypto' ? '' : '₹'}${a >= 1000 ? `${(a / 1000).toFixed(1)}k` : a.toFixed(0)}` }} />
          <details style={{ marginTop: 10 }}><summary style={{ color: '#787b86', fontSize: 12 }}>Show as table</summary>
          <div style={{ overflowX: 'auto', marginTop: 8 }}>
            <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 13 }}>
              <thead><tr><th style={th}>Date</th><th style={th}>Day</th><th style={th}>Orders</th><th style={th}>Stoplosses</th><th style={th}>Profit</th></tr></thead>
              <tbody>
                {Object.entries(data.monthwisedata.dailyBreakdown).map(([d, v]) => (
                  <tr key={d}>
                    <td style={td}>{d}</td><td style={td}>{v.day}</td><td style={td}>{v.orders}</td>
                    <td style={td}>{v.stoplosses}</td>
                    <td style={{ ...td, color: profitColor(v.profit) }}>{v.profit}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          </details>
        </div>
      )}
    </div>
  )
}
