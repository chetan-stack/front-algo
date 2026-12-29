import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createChart, CandlestickSeries, LineSeries, LineStyle } from 'lightweight-charts'
import { parseContract, normalizeContract } from './contracts'
import AiChat, { candleContext } from './AiChat'
import StrategyStatusBar from './StrategyStatusBar'
import { useAlerts, latestOrderAlert, OrderAlert, ORDER_ALERT_STYLE } from './orderAlerts'
import { API, apiFetch } from './api'
import { CRYPTO_CONTRACT_VALUE, fmtPnl } from './pnl'
import { sideText, pxText, levelText, basisNote, legsOf, legsTitle, marginText } from './StrategyTrades'

const INTERVALS = ['1m', '5m', '15m', '1h', '4h', '1d']
const RESOLUTION = { '1m': '1', '5m': '5', '15m': '15', '1h': '60', '4h': '240', '1d': 'D' }
const INTERVAL_SECONDS = { '1m': 60, '5m': 300, '15m': 900, '1h': 3600, '4h': 14400, '1d': 86400 }
const FIB_LEVELS = [0, 0.236, 0.382, 0.5, 0.618, 0.786, 1]
const EMA_COLORS = ['#2962ff', '#ff6d00', '#00c853', '#e91e63', '#9c27b0', '#00bcd4']
// Same underlyings the ai_order_service.py backend supports (its `fochange` map) —
// placing/exiting an order for anything else will just 400 server-side.
const TRADEABLE_UNDERLYINGS = ['NIFTY', 'BANKNIFTY', 'SENSEX']

// "⏱ 3.8s (price 0.4 · checks 1.1 · place 0.3 · fill 1.6 · SL 0.4)" from ai_order_service's timing
function timingText(t) {
  if (!t?.total_ms) return ''
  const s = (ms) => (ms / 1000).toFixed(1)
  const parts = [['price', t.price_ms], ['checks', t.checks_ms], ['place', t.place_ms], ['fill', t.fill_ms], ['SL', t.sl_ms]]
    .filter(([, v]) => v != null).map(([k, v]) => `${k} ${s(v)}`)
  return ` · ⏱ ${s(t.total_ms)}s${parts.length ? ` (${parts.join(' · ')})` : ''}`
}

function computeEMA(candles, period) {
  const k = 2 / (period + 1)
  let prev
  return candles.map((c, i) => {
    prev = i === 0 ? c.close : c.close * k + prev * (1 - k)
    return { time: c.time, value: prev }
  })
}

function formatCountdown(seconds) {
  const h = Math.floor(seconds / 3600)
  const m = Math.floor((seconds % 3600) / 60)
  const s = seconds % 60
  return h > 0
    ? `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`
    : `${m}:${String(s).padStart(2, '0')}`
}

function profitColor(v) {
  return v > 0 ? '#26a69a' : v < 0 ? '#ef5350' : '#787b86'
}

// Chart overlay that can be dragged by its header and collapsed with ▾, so it
// never permanently covers candles/other tools. Offset is a translate on top
// of the caller's absolute position, so callers keep their own top/left/right.
function FloatPanel({ title, style, children, onClose, storageKey }) {
  const [offset, setOffset] = useState(() => {
    try { return (storageKey && JSON.parse(localStorage.getItem(storageKey))) || { x: 0, y: 0 } } catch { return { x: 0, y: 0 } }
  })
  const [open, setOpen] = useState(true)
  const dragRef = useRef(null)
  const boxRef = useRef(null)
  // The saved drag position is shared by every chart screen; one dragged on a full-width
  // chart can sit outside a smaller split-layout screen (clipped = invisible). Start at
  // the default spot then, without overwriting the saved position.
  useLayoutEffect(() => {
    const el = boxRef.current, host = el?.offsetParent
    if (!el || !host) return
    const r = el.getBoundingClientRect(), h = host.getBoundingClientRect()
    if (r.right < h.left + 60 || r.left > h.right - 60 || r.top < h.top || r.top > h.bottom - 30) setOffset({ x: 0, y: 0 })
  }, [])
  const onPointerDown = (e) => {
    if (e.target.closest('button')) return
    e.currentTarget.setPointerCapture(e.pointerId)
    dragRef.current = { x: e.clientX - offset.x, y: e.clientY - offset.y }
  }
  const onPointerMove = (e) => {
    if (dragRef.current) setOffset({ x: e.clientX - dragRef.current.x, y: e.clientY - dragRef.current.y })
  }
  return (
    <div ref={boxRef} style={{ position: 'absolute', zIndex: 15, ...style, transform: `translate(${offset.x}px, ${offset.y}px)` }}>
      <div
        onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={() => {
          if (dragRef.current && storageKey) try { localStorage.setItem(storageKey, JSON.stringify(offset)) } catch {}
          dragRef.current = null
        }}
        style={{ display: 'flex', alignItems: 'center', gap: 6, background: '#2a2e39', color: '#d1d4dc', fontSize: 12, padding: '3px 6px', borderRadius: open ? '6px 6px 0 0' : 6, cursor: 'move', userSelect: 'none', touchAction: 'none' }}
      >
        <span style={{ color: '#787b86' }}>⠿</span>
        <span style={{ flex: 1, fontWeight: 600 }}>{title}</span>
        <button
          onClick={() => setOpen((o) => !o)} aria-label={open ? 'Collapse' : 'Expand'}
          style={{ background: 'none', border: 'none', color: '#d1d4dc', cursor: 'pointer', padding: 0 }}
        >
          {open ? '▾' : '▸'}
        </button>
        {onClose && (
          <button onClick={onClose} aria-label="Close" style={{ background: 'none', border: 'none', color: '#d1d4dc', cursor: 'pointer', padding: 0 }}>×</button>
        )}
      </div>
      <div hidden={!open}>{children}</div>
    </div>
  )
}

function computeLevels(order) {
  if (order.entryPrice == null) return null
  const entry = order.entryPrice
  const t = Number(order.targetpoint)
  const s = Number(order.stoplosspoint)
  // Direction from the signed qty when there is one (crypto futures shorts are
  // stored with trend 'buy'); an exited order (qty 0) falls back to trend as before.
  const lots = Number(order.lotsize)
  const isBuy = lots ? lots > 0 : order.trend === 'buy'
  return { entry, target: isBuy ? entry + t : entry - t, stoploss: isBuy ? entry - s : entry + s }
}

export default function Chart({ jump, onJumpConsumed, market = 'india', defaultSymbol = 'NSE:NIFTY', defaultLabel = 'NSE:NIFTY', initial, onStateChange }) {
  const containerRef = useRef(null)
  const chartRef = useRef(null)
  const seriesRef = useRef(null)
  const tradingPrefix = market === 'crypto' ? '/api/crypto/trading' : '/api/trading'
  // `initial` restores a saved screen layout; onStateChange reports back so the
  // layout can be saved (App.jsx presets).
  const [symbol, setSymbol] = useState(initial?.symbol ?? defaultSymbol)
  const [label, setLabel] = useState(initial?.label ?? defaultLabel)
  const [interval, setInterval_] = useState(initial?.interval ?? '15m')
  const [price, setPrice] = useState(null)
  const [query, setQuery] = useState('')
  const [results, setResults] = useState([])
  const [optionsOnly, setOptionsOnly] = useState(false)
  const [nextClose, setNextClose] = useState(null)
  // Exchange time minus device time, learned from live ticks, so the candle
  // countdown follows the exchange clock — a device clock running a minute
  // slow used to show 2:00 on a 1m chart. 0 (device clock) until a tick arrives.
  const clockOffsetRef = useRef(0)
  const lastTickTimeRef = useRef(0)
  const [now, setNow] = useState(() => Date.now() / 1000)
  const [chain, setChain] = useState(null)
  const [chainLoading, setChainLoading] = useState(false)
  const [pendingOrders, setPendingOrders] = useState([])
  // "View chart" from a My Strategies paper trade: show THAT trade, not the bot's order on the same contract
  const [paper, setPaper] = useState(null)
  const [orderEdit, setOrderEdit] = useState({ stoplosspoint: '', targetpoint: '' })
  const [orderBusy, setOrderBusy] = useState(false)
  const [tradeBusy, setTradeBusy] = useState(false)
  const [cryptoCfg, setCryptoCfg] = useState(null)  // crypto only: saved Trade in + With money, for the Long/Short buttons
  const priceLinesRef = useRef([])
  const candlesRef = useRef([])
  const [aiOpen, setAiOpen] = useState(false)
  const [predictBusy, setPredictBusy] = useState(false)
  const [alerts, setAlerts] = useState(() => {
    try { return JSON.parse(localStorage.getItem('chartAlerts') || '[]') } catch { return [] }
  })
  const [showAlertForm, setShowAlertForm] = useState(false)
  const [alertForm, setAlertForm] = useState({ price: '', message: '' })
  const [toasts, setToasts] = useState([])
  const alertsRef = useRef(alerts)
  const alertLinesRef = useRef([])
  const lastPriceRef = useRef(null)
  const [tool, setTool] = useState(null)
  const [trendArmed, setTrendArmed] = useState(false)
  const [fibArmed, setFibArmed] = useState(false)
  // Switching tabs away from Charts unmounts this component entirely (App.jsx
  // renders one view at a time), which used to wipe drawings/EMAs on return —
  // persisted the same way chartAlerts already is below, keyed by symbol so
  // each screen gets back only its own lines.
  const [drawings, setDrawings] = useState(() => {
    try { return JSON.parse(localStorage.getItem('chartDrawings') || '[]') } catch { return [] }
  })
  const toolRef = useRef(null)
  const symbolRef = useRef(symbol)
  const fibFirstRef = useRef(null)
  const trendFirstRef = useRef(null)
  const drawLinesRef = useRef([])
  const trendSeriesRef = useRef({})
  const [emas, setEmas] = useState(() => {
    try { return JSON.parse(localStorage.getItem('chartEmas') || '[]') } catch { return [] }
  })
  const [showEmaForm, setShowEmaForm] = useState(false)
  const [emaPeriod, setEmaPeriod] = useState('20')
  const emaSeriesRef = useRef({})
  const [live, setLive] = useState(initial?.live ?? false)
  const [liveConnected, setLiveConnected] = useState(false)
  const hasMatchedOrderRef = useRef(false)
  const alerts_ = useAlerts()

  useEffect(() => {
    onStateChange?.({ symbol, label, interval, live })
    // lets an open Trading panel (this or another screen) refresh its orders / P&L
    window.dispatchEvent(new CustomEvent('tv:chart-changed', { detail: { symbol, interval, live, market } }))
  }, [symbol, label, interval, live])

  useEffect(() => {
    const id = setInterval(() => setNow(Date.now() / 1000), 1000)
    return () => clearInterval(id)
  }, [])

  useEffect(() => {
    toolRef.current = tool
    if (tool !== 'fib') { fibFirstRef.current = null; setFibArmed(false) }
    if (tool !== 'trend') { trendFirstRef.current = null; setTrendArmed(false) }
  }, [tool])
  useEffect(() => { symbolRef.current = symbol }, [symbol])

  useEffect(() => {
    localStorage.setItem('chartAlerts', JSON.stringify(alerts))
    alertsRef.current = alerts
  }, [alerts])

  useEffect(() => {
    // Multi-screen layouts mount several Chart instances at once, each with
    // its own in-memory `drawings` covering every symbol it has visited.
    // Overwriting the whole key from one instance would erase another
    // screen's drawings for whatever symbol IT is on — merge in only this
    // instance's own current symbol instead of clobbering the rest.
    try {
      const stored = JSON.parse(localStorage.getItem('chartDrawings') || '[]')
      const others = stored.filter((d) => d.symbol !== symbol)
      const mine = drawings.filter((d) => d.symbol === symbol)
      localStorage.setItem('chartDrawings', JSON.stringify([...others, ...mine]))
    } catch { localStorage.setItem('chartDrawings', JSON.stringify(drawings)) }
  }, [drawings, symbol])
  useEffect(() => { localStorage.setItem('chartEmas', JSON.stringify(emas)) }, [emas])

  useEffect(() => {
    if (typeof Notification !== 'undefined' && Notification.permission === 'default') {
      Notification.requestPermission()
    }
  }, [])

  function pushToast(text, id = Date.now() + Math.random()) {
    setToasts((t) => [...t, { id, text }])
    setTimeout(() => setToasts((t) => t.filter((x) => x.id !== id)), 6000)
  }

  function checkAlerts(newPrice, sym) {
    const prev = lastPriceRef.current
    lastPriceRef.current = newPrice
    if (prev == null) return
    const hits = alertsRef.current.filter(
      (a) => a.symbol === sym && ((prev < a.price && newPrice >= a.price) || (prev > a.price && newPrice <= a.price))
    )
    if (hits.length === 0) return
    hits.forEach((a) => {
      const text = `${a.symbol} @ ${a.price}${a.message ? ' — ' + a.message : ''}`
      if (typeof Notification !== 'undefined' && Notification.permission === 'granted') {
        new Notification('Price alert', { body: text })
      }
      apiFetch(`/api/telegram/alert`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text: `🔔 Price alert: ${text}` }),
      }).catch(() => {})
      pushToast(text, a.id)
    })
    setAlerts((prevAlerts) => prevAlerts.filter((a) => !hits.some((h) => h.id === a.id)))
  }

  function addAlert() {
    const p = parseFloat(alertForm.price)
    if (!Number.isFinite(p)) return
    setAlerts((a) => [...a, { id: Date.now(), symbol, price: p, message: alertForm.message.trim() }])
    setShowAlertForm(false)
  }

  async function loadPendingOrders() {
    const res = await apiFetch(`${tradingPrefix}/pending-orders`)
    const data = await res.json()
    if (data.status === 'success') setPendingOrders(data.orders)
  }

  useEffect(() => {
    loadPendingOrders()
    const id = setInterval(loadPendingOrders, 3000)
    return () => clearInterval(id)
  }, [])

  useEffect(() => {
    if (!jump) return
    setPaper(jump.paper ? { ...jump.paper, symbol: jump.symbol } : null)
    setSymbol(jump.symbol)
    setLabel(jump.label)
    // Market Analysis "View strategy": draw the AI entry / target / stoploss lines,
    // replacing any older AI plan on this symbol so they don't pile up
    if (jump.trade) setDrawings((d) => [...d.filter((x) => !(x.symbol === jump.symbol && x.type === 'ai-trade')),
      { id: Date.now(), symbol: jump.symbol, type: 'ai-trade', ...jump.trade }])
    onJumpConsumed?.()
  }, [jump])

  useEffect(() => {
    const chart = createChart(containerRef.current, {
      layout: { background: { color: '#131722' }, textColor: '#d1d4dc' },
      grid: { vertLines: { color: '#1e222d' }, horzLines: { color: '#1e222d' } },
      // Bar timestamps are correct UTC epoch seconds, but lightweight-charts
      // renders them in the viewing device's own timezone by default -- wrong
      // for a viewer whose phone/laptop isn't set to IST. Force Asia/Kolkata
      // everywhere so the chart always reads real Indian market time.
      localization: {
        timeFormatter: (time) =>
          new Date(time * 1000).toLocaleString('en-IN', { timeZone: 'Asia/Kolkata', dateStyle: 'medium', timeStyle: 'medium' }),
      },
      timeScale: {
        timeVisible: true,
        borderColor: '#2a2e39',
        tickMarkFormatter: (time) =>
          new Date(time * 1000).toLocaleTimeString('en-IN', { timeZone: 'Asia/Kolkata', hour: '2-digit', minute: '2-digit' }),
      },
      rightPriceScale: { borderColor: '#2a2e39' },
      autoSize: true,
    })
    const series = chart.addSeries(CandlestickSeries, {
      upColor: '#26a69a', downColor: '#ef5350',
      borderVisible: false,
      wickUpColor: '#26a69a', wickDownColor: '#ef5350',
    })
    chartRef.current = chart
    seriesRef.current = series

    chart.subscribeClick((param) => {
      if (!toolRef.current || !param.point) return
      const price = series.coordinateToPrice(param.point.y)
      if (price == null) return
      if (toolRef.current === 'sr') {
        setDrawings((d) => [...d, { id: Date.now(), symbol: symbolRef.current, type: 'sr', price }])
        setTool(null)
      } else if (toolRef.current === 'fib') {
        if (fibFirstRef.current == null) {
          fibFirstRef.current = price
          setFibArmed(true)
        } else {
          const high = Math.max(fibFirstRef.current, price)
          const low = Math.min(fibFirstRef.current, price)
          setDrawings((d) => [...d, { id: Date.now(), symbol: symbolRef.current, type: 'fib', high, low }])
          fibFirstRef.current = null
          setFibArmed(false)
          setTool(null)
        }
      } else if (toolRef.current === 'trend') {
        const time = param.time ?? chart.timeScale().coordinateToTime(param.point.x)
        if (time == null) return
        if (trendFirstRef.current == null) {
          trendFirstRef.current = { time, price }
          setTrendArmed(true)
        } else if (time !== trendFirstRef.current.time) {
          const [p1, p2] = time < trendFirstRef.current.time
            ? [{ time, price }, trendFirstRef.current]
            : [trendFirstRef.current, { time, price }]
          setDrawings((d) => [...d, { id: Date.now(), symbol: symbolRef.current, type: 'trend', p1, p2 }])
          trendFirstRef.current = null
          setTrendArmed(false)
          setTool(null)
        }
      }
    })

    return () => {
      chart.remove()
      // Drawings belong to this chart instance. When React re-creates the chart (tab switch /
      // re-mount), the drawings effect must not try to remove the old ones from the new chart:
      // removeSeries() of a foreign series throws "Value is undefined" and blanks the whole chart.
      drawLinesRef.current = []
      trendSeriesRef.current = {}
    }
  }, [])

  useEffect(() => {
    const series = seriesRef.current
    const chart = chartRef.current
    if (!series || !chart) return
    drawLinesRef.current.forEach((l) => series.removePriceLine(l))
    drawLinesRef.current = []
    Object.values(trendSeriesRef.current).forEach((s) => chart.removeSeries(s))
    trendSeriesRef.current = {}
    drawings.filter((d) => d.symbol === symbol).forEach((d) => {
      try {
        if (d.type === 'sr') {
          drawLinesRef.current.push(series.createPriceLine({
            price: d.price, color: d.color || '#787b86', lineWidth: 1, lineStyle: LineStyle.Solid,
            axisLabelVisible: true, title: d.label || 'S/R',
          }))
        } else if (d.type === 'ai-trade') {
          const lines = [
            d.entry != null && { price: d.entry, color: '#787b86', style: LineStyle.Dotted, title: 'AI Entry' },
            d.target != null && { price: d.target, color: '#26a69a', style: LineStyle.Dashed, title: 'AI Target' },
            d.stoploss != null && { price: d.stoploss, color: '#ef5350', style: LineStyle.Dashed, title: 'AI Stoploss' },
          ].filter(Boolean)
          lines.forEach((l) => drawLinesRef.current.push(series.createPriceLine({
            price: l.price, color: l.color, lineWidth: 1, lineStyle: l.style, axisLabelVisible: true, title: l.title,
          })))
        } else if (d.type === 'ai-predict') {
          const color = d.bias === 'bullish' ? '#26a69a' : d.bias === 'bearish' ? '#ef5350' : '#f0b90b'
          const line = chart.addSeries(LineSeries, {
            color, lineWidth: 2, lineStyle: LineStyle.Dashed, priceLineVisible: false, crosshairMarkerVisible: false,
            title: `🔮 ${d.confidence}`,
          })
          line.setData(d.path)
          trendSeriesRef.current[d.id] = line
          if (d.invalidation != null) drawLinesRef.current.push(series.createPriceLine({
            price: d.invalidation, color: '#ef5350', lineWidth: 1, lineStyle: LineStyle.SparseDotted, axisLabelVisible: true, title: 'Invalid if',
          }))
        } else if (d.type === 'fib') {
          FIB_LEVELS.forEach((lvl) => {
            const price = d.high - (d.high - d.low) * lvl
            drawLinesRef.current.push(series.createPriceLine({
              price, color: '#f0b90b', lineWidth: 1, lineStyle: LineStyle.Dotted,
              axisLabelVisible: true, title: `Fib ${lvl}`,
            }))
          })
        } else if (d.type === 'trend') {
          const line = chart.addSeries(LineSeries, {
            color: d.color || '#2196f3', lineWidth: 2, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false,
          })
          line.setData([{ time: d.p1.time, value: d.p1.price }, { time: d.p2.time, value: d.p2.price }])
          trendSeriesRef.current[d.id] = line
        }
      } catch (err) {
        console.error('Failed to render drawing, skipping', d, err)
      }
    })
  }, [drawings, symbol])

  useEffect(() => {
    const chart = chartRef.current
    if (!chart) return
    const liveIds = new Set(emas.map((e) => e.id))
    Object.keys(emaSeriesRef.current).forEach((id) => {
      if (!liveIds.has(Number(id))) {
        chart.removeSeries(emaSeriesRef.current[id])
        delete emaSeriesRef.current[id]
      }
    })
    const candles = candlesRef.current
    emas.forEach((e) => {
      let line = emaSeriesRef.current[e.id]
      if (!line) {
        line = chart.addSeries(LineSeries, {
          color: e.color, lineWidth: 2, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false,
        })
        emaSeriesRef.current[e.id] = line
      }
      line.setData(computeEMA(candles, e.period))
    })
  }, [emas, symbol, price])

  useEffect(() => {
    if (query.trim().length < 2) { setResults([]); return }
    let cancelled = false
    const id = setTimeout(async () => {
      const type = optionsOnly ? '&type=options' : ''
      const res = await apiFetch(`/api/search?query=${encodeURIComponent(query)}${type}`)
      const data = await res.json()
      if (!cancelled && data.success) setResults(data.results)
    }, 300)
    return () => { cancelled = true; clearTimeout(id) }
  }, [query, optionsOnly])

  useEffect(() => {
    let cancelled = false
    let pollId
    let ws
    let watchdogId
    let lastPendingRefresh = 0

    function startPoll() {
      pollId = setInterval(async () => {
        const r = await apiFetch(`/api/quote?symbol=${encodeURIComponent(symbol)}`)
        const q = await r.json()
        if (cancelled || !q.success) return
        const bar = foldIntoCandle(q.time, q.open, q.high, q.low, q.close)
        setPrice(q.close)
        if (bar) setNextClose(bar.time + INTERVAL_SECONDS[interval])
        checkAlerts(q.close, symbol)
      }, 3000)
    }

    // Fold a price (live tick, or /api/quote's 1-minute bar) into the candle
    // for the SELECTED interval. Both paths used to write into the last loaded
    // candle forever — live mode never rolled over (one ever-growing candle),
    // and polling wrote 1-minute bars onto 5m/15m charts — so the same symbol
    // drew different candles per interval/mode. Buckets step from the last
    // bar's own time so NSE's 09:15-aligned 1h/1d bars stay aligned.
    function foldIntoCandle(t, open, high, low, close) {
      const last = candlesRef.current.at(-1)
      if (cancelled || !last || t < last.time) return null
      const step = INTERVAL_SECONDS[interval]
      const bucket = last.time + Math.floor((t - last.time) / step) * step
      const bar = bucket === last.time
        ? { time: last.time, open: last.open, high: Math.max(last.high, high), low: Math.min(last.low, low), close }
        : { time: bucket, open, high, low, close }
      seriesRef.current.update(bar)
      candlesRef.current = bucket === last.time ? [...candlesRef.current.slice(0, -1), bar] : [...candlesRef.current, bar]
      return bar
    }

    function applyTick(closePrice, t) {
      // Only a newer tick moves the offset — a repeated/stale tick (quiet option
      // contract) would otherwise drag the clock back.
      if (t > lastTickTimeRef.current) {
        lastTickTimeRef.current = t
        clockOffsetRef.current = t - Date.now() / 1000
      }
      const bar = foldIntoCandle(t, closePrice, closePrice, closePrice, closePrice)
      if (!bar) return
      setNextClose(bar.time + INTERVAL_SECONDS[interval])
      setPrice(closePrice)
      checkAlerts(closePrice, symbol)

      // Reuse the dashboard's own P&L calc (don't reimplement lot-size math
      // here) — just ask for it right after a tick instead of waiting for
      // the fixed 3s timer, so the pending-order P&L box tracks live price.
      if (hasMatchedOrderRef.current) {
        const now = Date.now()
        if (now - lastPendingRefresh > 1000) {
          lastPendingRefresh = now
          loadPendingOrders()
        }
      }
    }

    function startLive(retriesLeft = 3) {
      let lastTickAt = Date.now()
      let alerted = false
      ws = new WebSocket(`${API.replace('http', 'ws')}/ws/live?symbol=${encodeURIComponent(symbol)}`)
      ws.onopen = () => setLiveConnected(true)
      ws.onmessage = (e) => {
        lastTickAt = Date.now()
        alerted = false
        const d = JSON.parse(e.data)
        applyTick(d.price, d.time ?? Math.floor(Date.now() / 1000))
      }
      ws.onclose = () => {
        clearInterval(watchdogId)
        setLiveConnected(false)
        if (cancelled) return
        // First few drops (network blip, backend restart) just reconnect —
        // only fall back to polling once retries are exhausted, so a single
        // hiccup doesn't silently strand the chart in slow-poll mode while
        // the "Live" button still shows on.
        if (retriesLeft > 0) {
          setTimeout(() => { if (!cancelled) startLive(retriesLeft - 1) }, 2000)
        } else if (!pollId) {
          pushToast(`Live feed unavailable for ${symbol} — showing polled data`)
          startPoll()
        }
      }
      ws.onerror = () => ws.close()
      watchdogId = setInterval(() => {
        if (cancelled || alerted || Date.now() - lastTickAt <= 15000) return
        alerted = true
        pushToast(`Live feed for ${symbol} hasn't returned data in 15s`)
      }, 5000)
    }

    async function load() {
      lastPriceRef.current = null
      const resolution = RESOLUTION[interval]
      let data
      try {
        const res = await apiFetch(`/api/ohlcv?symbol=${encodeURIComponent(symbol)}&resolution=${resolution}&count=500`)
        data = await res.json()
      } catch {
        data = { success: false }
      }
      if (cancelled) return
      if (!data.success) {
        pushToast(`Couldn't load chart for ${symbol}`)
        return
      }
      const candles = data.bars.map((b) => ({ time: b.time, open: b.open, high: b.high, low: b.low, close: b.close }))
      seriesRef.current.setData(candles)
      candlesRef.current = candles
      setPrice(candles.at(-1)?.close ?? null)
      setNextClose(candles.at(-1) ? candles.at(-1).time + INTERVAL_SECONDS[interval] : null)
      lastPriceRef.current = candles.at(-1)?.close ?? null
      chartRef.current.timeScale().fitContent()

      if (live) startLive()
      else startPoll()
    }

    setLiveConnected(false)
    load()

    return () => {
      cancelled = true
      clearInterval(pollId)
      clearInterval(watchdogId)
      ws?.close()
    }
  }, [symbol, interval, live])

  const rawSymbol = symbol.includes(':') ? symbol.split(':')[1] : symbol
  const chartContract = normalizeContract(parseContract(rawSymbol))
  const isOptionTradeable = !!chartContract && TRADEABLE_UNDERLYINGS.includes(chartContract.underlying)
  const isIndexTradeable = !chartContract && TRADEABLE_UNDERLYINGS.includes(rawSymbol)
  // parseContract drops expiry, so storeorder can hold several matches (an old
  // exited 22SEP 23400CE alongside the open 29SEP one) — prefer the open one,
  // else the newest (storeorder appends). find() used to grab the stale exited
  // one and draw its entry/target/stoploss/P&L instead.
  // ponytail: two OPEN orders on the same strike+right but different expiries would still collide; match expiry if that ever happens.
  // crypto futures: the order's symbol is BTCUSD / ETHUSD; its chart is BINANCE:BTCUSDT /
  // BINANCE:ETHUSDT (View chart) or DELTA:BTCUSD / DELTA:ETHUSD
  const perpetual = market === 'crypto' ? { BTCUSDT: 'BTCUSD', ETHUSDT: 'ETHUSD', BTCUSD: 'BTCUSD', ETHUSD: 'ETHUSD', XAUTUSD: 'XAUTUSD' }[rawSymbol] : undefined
  const strikeMatches = chartContract
    ? pendingOrders.filter((o) => {
        const oc = normalizeContract(parseContract(o.symbol))
        return oc && oc.underlying === chartContract.underlying && oc.strike === chartContract.strike && oc.right === chartContract.right
      })
    : perpetual ? pendingOrders.filter((o) => o.symbol === perpetual) : []
  const isExited = (o) => String(o.orderterm).toLowerCase() === 'exit'  // crypto wrote 'Exit' / 'exit'
  // crypto: open position only. Its order list keeps one entry per symbol forever and
  // futures always use BTCUSD/ETHUSD, so falling back to the last closed one showed a
  // "Pending order" box (and its lines) on every BTC chart after any trade.
  const paperHere = paper && paper.symbol === symbol ? paper : null
  const matchedOrder = paperHere ? null : strikeMatches.findLast((o) => !isExited(o)) ?? (market === 'crypto' ? null : strikeMatches.at(-1)) ?? null

  useEffect(() => { hasMatchedOrderRef.current = !!matchedOrder }, [matchedOrder])
  // Only an OPEN position gets its analyst alert, and only the newest one.
  const matchedAlert = matchedOrder && !isExited(matchedOrder) ? latestOrderAlert(alerts_, matchedOrder.symbol, matchedOrder.createdAt) : null

  // The backend's stored `profit` is a snapshot (0/stale) until the order is
  // actually exited — it isn't recomputed against current LTP while open. So
  // for an open order, derive live rupee P&L the same way the backend does on
  // exit ((ltp - entry) * lotsize) from `price`, which already tracks the
  // live tick feed above; once exited, the backend's final rupee figure is
  // the authoritative number and there's no more live price to derive from.
  // India sells are always hedged: the chart only has the short's price, so show the exit
  // bot's own figure instead (short + hedge, refreshed every bot tick via pending orders).
  const hedgedSell = market !== 'crypto' && matchedOrder?.trend === 'sell'
  const livePnlPoints = matchedOrder && !hedgedSell && !isExited(matchedOrder) && matchedOrder.entryPrice != null && price != null && matchedOrder.lotsize
    ? (market === 'crypto'
        // crypto: signed qty (short < 0) x contract value -> USD for futures, like the bot's P&L
        ? (price - matchedOrder.entryPrice) * matchedOrder.lotsize * (CRYPTO_CONTRACT_VALUE[matchedOrder.symbol] ?? 1)
        // india: a short's lotsize is stored negative (-20); the sell branch already flips the sign,
        // so use the size only — the signed qty flipped it back and showed a loss as profit
        : (matchedOrder.trend === 'buy' ? price - matchedOrder.entryPrice : matchedOrder.entryPrice - price) * Math.abs(matchedOrder.lotsize))
    : null

  useEffect(() => {
    if (matchedOrder) setOrderEdit({ stoplosspoint: matchedOrder.stoplosspoint, targetpoint: matchedOrder.targetpoint })
  }, [matchedOrder?.symbol, matchedOrder?.stoplosspoint, matchedOrder?.targetpoint])

  useEffect(() => {
    if (!paperHere?.id) return
    const load = async () => {
      try {
        const d = await (await apiFetch(`/api/strategy/today?market=${paperHere.market}`)).json()
        const t = d.trades?.find((x) => x.id === paperHere.id)
        if (t) setPaper((p) => (p?.id === t.id ? { ...t, symbol: p.symbol } : p))
      } catch { /* backend restarting */ }
    }
    const id = setInterval(load, 5000)
    return () => clearInterval(id)
  }, [paperHere?.id])

  async function exitPaper() {
    if (!window.confirm(`Exit this ${paperHere.mode === 'live' ? 'LIVE trade (real sell at the broker)' : 'paper trade'} now at the current price?`)) return
    await apiFetch(`/api/strategy/trades/${paperHere.id}/exit`, { method: 'POST' })
  }

  useEffect(() => {
    const series = seriesRef.current
    if (!series) return
    priceLinesRef.current.forEach((l) => series.removePriceLine(l))
    priceLinesRef.current = []

    // paper SL/target on the index chart (basis 'chart') don't belong on the option chart
    const levels = paperHere ? (paperHere.basis !== 'instrument' ? null : { entry: paperHere.entry_px, target: paperHere.target, stoploss: paperHere.sl })
      : matchedOrder && computeLevels(matchedOrder)
    if (!levels) return
    priceLinesRef.current.push(
      series.createPriceLine({ price: levels.entry, color: '#787b86', lineWidth: 1, lineStyle: LineStyle.Dotted, axisLabelVisible: true, title: 'Entry' }),
      series.createPriceLine({ price: levels.target, color: '#26a69a', lineWidth: 1, lineStyle: LineStyle.Dashed, axisLabelVisible: true, title: 'Target' }),
      series.createPriceLine({ price: levels.stoploss, color: '#ef5350', lineWidth: 1, lineStyle: LineStyle.Dashed, axisLabelVisible: true, title: 'Stoploss' }),
    )
  }, [matchedOrder?.symbol, matchedOrder?.entryPrice, matchedOrder?.stoplosspoint, matchedOrder?.targetpoint, matchedOrder?.trend,
    paperHere?.id, paperHere?.sl, paperHere?.target])

  useEffect(() => {
    const series = seriesRef.current
    if (!series) return
    alertLinesRef.current.forEach((l) => series.removePriceLine(l))
    alertLinesRef.current = alerts
      .filter((a) => a.symbol === symbol)
      .map((a) => series.createPriceLine({
        price: a.price, color: '#f0b90b', lineWidth: 1, lineStyle: LineStyle.Dashed,
        axisLabelVisible: true, title: a.message ? `Alert: ${a.message}` : 'Alert',
      }))
  }, [alerts, symbol])

  async function saveOrderEdit() {
    setOrderBusy(true)
    await apiFetch(`${tradingPrefix}/order`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ symbol: matchedOrder.symbol, stoplosspoint: orderEdit.stoplosspoint, targetpoint: orderEdit.targetpoint }),
    })
    await loadPendingOrders()
    setOrderBusy(false)
  }

  async function exitMatchedOrder() {
    setOrderBusy(true)
    try {
      const res = await apiFetch(`${tradingPrefix}/exit-order`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ symbol: matchedOrder.symbol }),
      })
      const d = await res.json()
      // exit-order now actually closes the position synchronously (real or
      // paper) instead of just marking it — it can genuinely fail (e.g. no
      // live price tick available yet for a brand-new contract), and this
      // button previously gave no feedback at all when that happened, so a
      // failed exit looked identical to a successful one: nothing changed.
      // a hedged sell is closed by the exit bot a few seconds later (queued), not in this request
      pushToast(d.status === 'success'
        ? (d.queued ? `⏳ ${d.message}` : `Exited: ${matchedOrder.symbol} @ ${d.exitPrice} (P/L ${fmtPnl(d.profit, market, matchedOrder.symbol)})`)
        : `Exit failed: ${d.message}`)
    } catch {
      pushToast('Exit failed: could not reach order server')
    }
    await loadPendingOrders()
    setOrderBusy(false)
  }

  // Places a real order via ai_order_service.py (same endpoints AiOrderControls
  // uses from the AI chat flow, just fired immediately instead of queued on an
  // entry-price watch). That service's place_order() branches on the bot's
  // "With money" config itself — orderId comes back as 1 for the dummy/paper
  // fill, anything else means it actually hit the broker — so surface that
  // instead of re-deriving it from a second config fetch.
  async function placeOrder(direction) {
    if (tradeBusy) return
    if (sellMode) {
      const sellRight = chartContract ? (chartContract.right === 'C' ? 'CE' : 'PE') : direction === 'buy_ce' ? 'PE' : 'CE'
      const what = chartContract ? `${chartContract.underlying} ${chartContract.strike} ${sellRight}` : `${rawSymbol} ${sellRight}`
      if (!confirm(`Sell mode: SELL ${what} + hedge BUY ${sellRight} 1000 pts further out (like the bot)?\n\n${indiaCfg.withmoney ? '💰 REAL MONEY ("With money" is on)' : '📝 Paper trade ("With money" is off)'}`)) return
    }
    setTradeBusy(true)
    try {
      const isOption = !!chartContract && TRADEABLE_UNDERLYINGS.includes(chartContract.underlying)
      const endpoint = isOption ? '/api/trading/ai-enter-option-order' : '/api/trading/ai-enter-order'
      const body = isOption
        ? { underlying: chartContract.underlying, strike: chartContract.strike, right: chartContract.right === 'C' ? 'CE' : 'PE' }
        : { underlying: rawSymbol, direction, spot: price }  // chart's live index price: skips a backend quote
      pushToast(`⏳ Sending ${isOption ? `${chartContract.underlying} ${chartContract.strike} ${chartContract.right === 'C' ? 'CE' : 'PE'}` : direction.replace('_', ' ').toUpperCase()} order…`)
      const res = await apiFetch(`${endpoint}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
      })
      const d = await res.json()
      pushToast((d.status === 'success'
        ? d.side === 'sell'
          ? `${d.orderId === 1 ? '📝 paper' : '💰 live'} SELL ${d.symbol} x${d.lotsize} @ ${d.ltp} + hedge ${d.hedge} @ ${d.hedge_ltp}`
          : `${d.orderId === 1 ? '📝 paper' : '💰 live'} order placed: ${d.symbol} x${d.lotsize} @ ${d.ltp}`
        : `Order failed: ${d.message}`) + timingText(d.timing))
      if (d.status === 'success') loadPendingOrders()
    } catch {
      pushToast('Order failed: could not reach order server')
    }
    setTradeBusy(false)
  }

  async function exitTrade() {
    if (tradeBusy) return
    const underlying = chartContract ? chartContract.underlying : rawSymbol
    if (!confirm(`Exit the open ${underlying} position now via the broker? This may use real money depending on the bot's "With money" setting.`)) return
    setTradeBusy(true)
    try {
      const res = await apiFetch(`/api/trading/ai-exit-order`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ underlying }),
      })
      const d = await res.json()
      pushToast(d.status === 'success'
        ? d.queued ? `⏳ ${d.message}`
        : `${d.orderId === 1 ? '📝 paper' : '💰 live'} exit: ${d.symbol} @ ${d.exitPrice} (P/L ${fmtPnl(d.profit, market, d.symbol)})`
        : `Exit failed: ${d.message}`)
      if (d.status === 'success') loadPendingOrders()
    } catch {
      pushToast('Exit failed: could not reach order server')
    }
    setTradeBusy(false)
  }

  // Crypto chart Long / Short (crypto/webviewdataapi.py enter_order): futures -> the
  // coin's perpetual (long = buy, short = sell); options -> buy the ATM call / put.
  // Which one follows the saved "Trade in"; paper or real follows "With money".
  useEffect(() => {
    if (market !== 'crypto') return
    apiFetch('/api/crypto/trading/dashboard').then((r) => r.json())
      .then((d) => setCryptoCfg({ instrument: d.instrument || 'options', withmoney: !!d.form_data?.withmoney }))
      .catch(() => setCryptoCfg(null))
  }, [market, symbol])  // re-read on chart change, so a new "Trade in" shows without a reload

  // India: saved "Buy / Sell" mode + With money. SELL -> Buy CE / Buy PE place the bot's hedged
  // sell instead (ai_order_service decides from its own saved config; this only labels/confirms).
  const [indiaCfg, setIndiaCfg] = useState(null)
  useEffect(() => {
    if (market === 'crypto') return
    apiFetch('/api/trading/dashboard').then((r) => r.json())
      .then((d) => setIndiaCfg({ sell: String(d.form_data?.buy_or_sell || '').toUpperCase() === 'SELL', withmoney: !!d.form_data?.withmoney }))
      .catch(() => setIndiaCfg(null))
  }, [market, symbol])
  const sellMode = market !== 'crypto' && !!indiaCfg?.sell
  // bullish button -> sell PE, bearish -> sell CE; on an option chart: sell that contract
  const btnText = (right, onContract) => sellMode
    ? `Sell ${onContract ? right : right === 'CE' ? 'PE' : 'CE'} + hedge`
    : `Buy ${right}`

  async function placeCryptoOrder(coin, direction) {
    if (tradeBusy || !cryptoCfg) return
    const futures = cryptoCfg.instrument === 'futures'
    const what = futures ? `futures ${direction === 'long' ? 'LONG' : 'SHORT'} ${coin}USD perpetual` : `buy ${coin} ATM ${direction === 'long' ? 'call' : 'put'}`
    if (!confirm(`Place ${what} now?\n\n${cryptoCfg.withmoney ? '💰 REAL MONEY ("With money" is on)' : '📝 Paper trade ("With money" is off)'}`)) return
    setTradeBusy(true)
    try {
      const res = await apiFetch('/api/crypto/trading/enter-order', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ coin, direction }),
      })
      const d = await res.json()
      pushToast(d.status === 'success'
        ? `${d.mode === 'live' ? '💰 live' : '📝 paper'} ${d.instrument} order placed: ${d.symbol} x${Math.abs(d.qty)}${d.qty < 0 ? ' short' : ''} @ ${d.price}${d.margin != null ? ` · margin $${d.margin}${d.usd_inr ? ` (₹${Math.round(d.margin * d.usd_inr).toLocaleString('en-IN')})` : ''}` : ''}`
        : `Order failed: ${d.message}`)
      if (d.status === 'success') loadPendingOrders()
    } catch {
      pushToast('Order failed: could not reach order server')
    }
    setTradeBusy(false)
  }

  function pick(r) {
    setSymbol(`${r.exchange}:${r.symbol}`)
    setLabel(`${r.exchange}:${r.symbol} — ${r.description}`)
    setQuery('')
    setResults([])
  }

  async function openChain() {
    const [exchange, underlying] = symbol.split(':')
    setChain(null)
    setChainLoading(true)
    try {
      const res = await apiFetch(`/api/option-chain?underlying=${encodeURIComponent(underlying)}&exchange=${encodeURIComponent(exchange)}`)
      const data = await res.json()
      setChain(data.success ? data : { error: true })
    } catch {
      setChain({ error: true })
    } finally {
      setChainLoading(false)
    }
  }

  function addAiDrawings(data) {
    const sym = symbolRef.current
    const levelDrawings = (data.levels || []).map((l, i) => ({
      id: Date.now() + i, symbol: sym, type: 'sr', price: l.price,
      color: l.type === 'support' ? '#26a69a' : '#ef5350',
      label: `${l.type === 'support' ? 'Support' : 'Resistance'}${l.label ? ': ' + l.label : ''}`,
    }))
    const t = data.trade
    const tradeDrawing = t && (t.entry != null || t.target != null || t.stoploss != null)
      ? [{ id: Date.now() + levelDrawings.length, symbol: sym, type: 'ai-trade', entry: t.entry, target: t.target, stoploss: t.stoploss, direction: t.direction }]
      : []
    setDrawings((d) => [...d, ...levelDrawings, ...tradeDrawing])
  }

  // 🔮 Predict: one Claude call (backend /api/ai/predict), drawn as a dashed path into the
  // future + its levels / trade lines. Replaces this symbol's previous prediction. Advice only.
  async function predict() {
    const candles = candlesRef.current
    if (predictBusy || !candles.length) return
    setPredictBusy(true)
    const sym = symbolRef.current
    try {
      const res = await apiFetch('/api/ai/predict', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          symbol: sym, interval, market, context: candleContext(sym, candles.slice(-100)),
          image: chartRef.current.takeScreenshot().toDataURL('image/png'),
        }),
      })
      const p = await res.json()
      if (!p.success) throw new Error(p.detail || 'prediction failed')
      const last = candles[candles.length - 1]
      const step = INTERVAL_SECONDS[interval] || 60
      const id = Date.now()
      const t = p.trade
      setDrawings((d) => [...d.filter((x) => !(x.symbol === sym && x.fromPredict)),
        { id, symbol: sym, fromPredict: true, type: 'ai-predict', bias: p.bias, confidence: p.confidence, summary: p.summary,
          invalidation: p.invalidation, at: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }),
          path: [{ time: last.time, value: last.close }, ...p.path.map((x) => ({ time: last.time + x.bars_ahead * step, value: x.price }))] },
        ...(p.levels || []).map((l, i) => ({ id: id + 1 + i, symbol: sym, fromPredict: true, type: 'sr', price: l.price,
          color: l.type === 'support' ? '#26a69a' : '#ef5350', label: `🔮 ${l.label || l.type}` })),
        ...(t && t.direction !== 'stay_out' && (t.entry != null || t.target != null || t.stoploss != null)
          ? [{ id: id + 99, symbol: sym, fromPredict: true, type: 'ai-trade', entry: t.entry, target: t.target, stoploss: t.stoploss }] : []),
        // trendlines the backend checked against the candles: from the first anchor, extended
        // (slope per bar) through the prediction window
        ...(p.trendlines || []).map((l, i) => {
          const ahead = Math.max(...p.path.map((x) => x.bars_ahead))
          return { id: id + 200 + i, symbol: sym, fromPredict: true, type: 'trend', p1: l.p1,
            p2: { time: last.time + ahead * step, price: l.now + l.slope * ahead },
            color: l.type === 'support' ? '#26a69a' : '#ef5350',
            label: `🔮 ${l.type} trendline (${l.touches} touches)` }
        }),
      ])
      // show the predicted bars: leave room right of the last candle
      chartRef.current?.timeScale().scrollToPosition(Math.max(...p.path.map((x) => x.bars_ahead)) + 3, false)
    } catch (e) {
      pushToast(`Predict failed: ${e.message}`)
    }
    setPredictBusy(false)
  }

  function pickLeg(exchange, sym) {
    setSymbol(`${exchange}:${sym}`)
    setLabel(`${exchange}:${sym}`)
    setChain(null)
  }

  return (
    <div style={{ height: '100%', minWidth: 0, minHeight: 0, display: 'flex', flexDirection: 'column', background: '#131722', position: 'relative', containerType: 'size' }}>
      <div className="chart-toolbar" style={{ display: 'flex', gap: 12, padding: '8px 12px', alignItems: 'center', borderBottom: '1px solid #2a2e39', position: 'relative' }}>
        <div style={{ position: 'relative' }}>
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder={optionsOnly ? 'e.g. NIFTY 24300 CE' : 'Search stocks, options, crypto...'}
            className="search-input"
            style={{ background: '#1e222d', color: '#d1d4dc', border: '1px solid #2a2e39', borderRadius: 4, padding: '6px 10px' }}
          />
          {results.length > 0 && (
            <div style={{ position: 'absolute', top: '100%', left: 0, width: 360, maxWidth: '90vw', maxHeight: 320, overflowY: 'auto', background: '#1e222d', border: '1px solid #2a2e39', zIndex: 10 }}>
              {results.map((r, i) => (
                <div
                  key={i}
                  onClick={() => pick(r)}
                  style={{ padding: '6px 10px', cursor: 'pointer', color: '#d1d4dc', borderBottom: '1px solid #2a2e39' }}
                  onMouseEnter={(e) => e.currentTarget.style.background = '#2a2e39'}
                  onMouseLeave={(e) => e.currentTarget.style.background = 'transparent'}
                >
                  <div>{r.exchange}:{r.symbol} <span style={{ color: '#787b86', fontSize: 11 }}>{r.type}</span></div>
                  <div style={{ fontSize: 12, color: '#787b86' }}>{r.description}</div>
                </div>
              ))}
            </div>
          )}
        </div>
        {market !== 'crypto' && (
          <>
            <label style={{ color: '#d1d4dc', fontSize: 13, display: 'flex', alignItems: 'center', gap: 4, cursor: 'pointer' }}>
              <input type="checkbox" checked={optionsOnly} onChange={(e) => setOptionsOnly(e.target.checked)} />
              Options
            </label>
            <button
              onClick={openChain}
              style={{ background: 'transparent', color: '#d1d4dc', border: '1px solid #2a2e39', borderRadius: 4, padding: '4px 10px', cursor: 'pointer', fontSize: 13 }}
            >
              Chain
            </button>
          </>
        )}
        <span style={{ color: '#d1d4dc' }}>{label}</span>
        <select value={interval} onChange={(e) => setInterval_(e.target.value)}>
          {INTERVALS.map((i) => <option key={i} value={i}>{i}</option>)}
        </select>
        <button
          onClick={() => setLive((v) => !v)}
          title={live && !liveConnected ? 'Reconnecting to live feed…' : 'Stream ticks via websocket when available; falls back to polling otherwise'}
          style={{ background: liveConnected ? '#26a69a' : live ? '#5d4a1a' : 'transparent', color: liveConnected ? '#131722' : live ? '#f0b90b' : '#d1d4dc', border: '1px solid #2a2e39', borderRadius: 4, padding: '4px 10px', cursor: 'pointer', fontSize: 13, fontWeight: 600 }}
        >
          {liveConnected ? '● Live' : live ? '○ Reconnecting…' : 'Live'}
        </button>
        {nextClose != null && (
          <span style={{ color: '#787b86', fontSize: 12, fontVariantNumeric: 'tabular-nums' }}>
            {formatCountdown(Math.max(0, Math.round(nextClose - (now + clockOffsetRef.current))))}
          </span>
        )}
        <span style={{ color: '#d1d4dc', marginLeft: 'auto', fontVariantNumeric: 'tabular-nums' }}>
          {price != null ? price.toLocaleString() : '...'}
        </span>
        <div style={{ position: 'relative' }}>
          <button
            onClick={() => { setAlertForm({ price: price != null ? String(price) : '', message: '' }); setShowAlertForm((v) => !v) }}
            style={{ background: showAlertForm ? '#2a2e39' : 'transparent', color: '#d1d4dc', border: '1px solid #2a2e39', borderRadius: 4, padding: '4px 10px', cursor: 'pointer', fontSize: 13 }}
          >
            Alert
          </button>
          {showAlertForm && (
            <div style={{ position: 'absolute', top: '100%', right: 0, marginTop: 4, background: '#1e222d', border: '1px solid #2a2e39', borderRadius: 6, padding: 10, fontSize: 12, color: '#d1d4dc', zIndex: 16, width: 200 }}>
              <div style={{ marginBottom: 6, fontWeight: 600 }}>New alert</div>
              <label style={{ display: 'block', marginBottom: 6 }}>
                Price
                <input
                  value={alertForm.price}
                  onChange={(e) => setAlertForm({ ...alertForm, price: e.target.value })}
                  style={{ width: '100%', boxSizing: 'border-box', background: '#131722', color: '#d1d4dc', border: '1px solid #2a2e39', borderRadius: 4, padding: '4px 6px', marginTop: 2 }}
                />
              </label>
              <label style={{ display: 'block', marginBottom: 8 }}>
                Message
                <input
                  value={alertForm.message}
                  onChange={(e) => setAlertForm({ ...alertForm, message: e.target.value })}
                  placeholder="optional"
                  style={{ width: '100%', boxSizing: 'border-box', background: '#131722', color: '#d1d4dc', border: '1px solid #2a2e39', borderRadius: 4, padding: '4px 6px', marginTop: 2 }}
                />
              </label>
              <div style={{ display: 'flex', gap: 6 }}>
                <button onClick={addAlert} disabled={!alertForm.price} style={{ flex: 1, background: '#2a2e39', color: '#d1d4dc', border: '1px solid #2a2e39', borderRadius: 4, padding: '4px 0', cursor: 'pointer' }}>
                  Add
                </button>
                <button onClick={() => setShowAlertForm(false)} style={{ flex: 1, background: 'transparent', color: '#787b86', border: '1px solid #2a2e39', borderRadius: 4, padding: '4px 0', cursor: 'pointer' }}>
                  Cancel
                </button>
              </div>
            </div>
          )}
        </div>
        <button
          onClick={() => setTool((t) => t === 'sr' ? null : 'sr')}
          title="Click chart to place a support/resistance line"
          style={{ background: tool === 'sr' ? '#2a2e39' : 'transparent', color: '#d1d4dc', border: '1px solid #2a2e39', borderRadius: 4, padding: '4px 10px', cursor: 'pointer', fontSize: 13 }}
        >
          S/R
        </button>
        <button
          onClick={() => setTool((t) => t === 'fib' ? null : 'fib')}
          title="Click two points on the chart (swing high, swing low)"
          style={{ background: tool === 'fib' ? '#2a2e39' : 'transparent', color: '#d1d4dc', border: '1px solid #2a2e39', borderRadius: 4, padding: '4px 10px', cursor: 'pointer', fontSize: 13 }}
        >
          Fib
        </button>
        <button
          onClick={() => setTool((t) => t === 'trend' ? null : 'trend')}
          title="Click two points on the chart to draw a trendline"
          style={{ background: tool === 'trend' ? '#2a2e39' : 'transparent', color: '#d1d4dc', border: '1px solid #2a2e39', borderRadius: 4, padding: '4px 10px', cursor: 'pointer', fontSize: 13 }}
        >
          Trend
        </button>
        <div style={{ position: 'relative' }}>
          <button
            onClick={() => setShowEmaForm((v) => !v)}
            style={{ background: showEmaForm ? '#2a2e39' : 'transparent', color: '#d1d4dc', border: '1px solid #2a2e39', borderRadius: 4, padding: '4px 10px', cursor: 'pointer', fontSize: 13 }}
          >
            EMA
          </button>
          {showEmaForm && (
            <div style={{ position: 'absolute', top: '100%', left: 0, marginTop: 4, background: '#1e222d', border: '1px solid #2a2e39', borderRadius: 6, padding: 10, fontSize: 12, color: '#d1d4dc', zIndex: 16, width: 180 }}>
              <div style={{ marginBottom: 6, fontWeight: 600 }}>EMAs</div>
              {emas.map((e) => (
                <div key={e.id} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, marginBottom: 4 }}>
                  <span style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                    <span style={{ width: 10, height: 10, borderRadius: '50%', background: e.color, display: 'inline-block' }} />
                    EMA {e.period}
                  </span>
                  <span onClick={() => setEmas((all) => all.filter((x) => x.id !== e.id))} style={{ cursor: 'pointer', color: '#787b86' }}>✕</span>
                </div>
              ))}
              <div style={{ display: 'flex', gap: 6, marginTop: 8 }}>
                <input
                  type="number"
                  value={emaPeriod}
                  onChange={(e) => setEmaPeriod(e.target.value)}
                  style={{ width: 60, boxSizing: 'border-box', background: '#131722', color: '#d1d4dc', border: '1px solid #2a2e39', borderRadius: 4, padding: '4px 6px' }}
                />
                <button
                  onClick={() => {
                    const period = parseInt(emaPeriod, 10)
                    if (!Number.isFinite(period) || period < 1) return
                    const color = EMA_COLORS[emas.length % EMA_COLORS.length]
                    setEmas((all) => [...all, { id: Date.now(), period, color }])
                  }}
                  style={{ flex: 1, background: '#2a2e39', color: '#d1d4dc', border: '1px solid #2a2e39', borderRadius: 4, padding: '4px 0', cursor: 'pointer' }}
                >
                  Add
                </button>
              </div>
            </div>
          )}
        </div>
        <button
          onClick={() => setAiOpen((v) => !v)}
          style={{ background: aiOpen ? '#2a2e39' : 'transparent', color: '#d1d4dc', border: '1px solid #2a2e39', borderRadius: 4, padding: '4px 10px', cursor: 'pointer', fontSize: 13 }}
        >
          AI
        </button>
        <button
          onClick={predict}
          disabled={predictBusy}
          title="Ask Claude for the likely next move (advice only, places no order)"
          style={{ background: 'transparent', color: '#d1d4dc', border: '1px solid #2a2e39', borderRadius: 4, padding: '4px 10px', cursor: 'pointer', fontSize: 13 }}
        >
          {predictBusy ? 'Predicting…' : '🔮 Predict'}
        </button>
        {market !== 'crypto' && (isOptionTradeable || isIndexTradeable) && (
          <div style={{ display: 'flex', gap: 6 }} title='Places a real order through the bot (or a paper fill if "With money" is off)'>
            {isOptionTradeable && (
              <button
                onClick={() => placeOrder(chartContract.right === 'C' ? 'buy_ce' : 'buy_pe')}
                disabled={tradeBusy}
                style={{ background: '#26a69a', color: '#fff', border: '1px solid #26a69a', borderRadius: 4, padding: '4px 10px', cursor: 'pointer', fontSize: 13, fontWeight: 600 }}
              >
                {tradeBusy ? 'Sending…' : btnText(chartContract.right === 'C' ? 'CE' : 'PE', true)}
              </button>
            )}
            {isIndexTradeable && (
              <>
                <button
                  onClick={() => placeOrder('buy_ce')}
                  disabled={tradeBusy}
                  style={{ background: '#26a69a', color: '#fff', border: '1px solid #26a69a', borderRadius: 4, padding: '4px 10px', cursor: 'pointer', fontSize: 13, fontWeight: 600 }}
                >
                  {tradeBusy ? 'Sending…' : btnText('CE')}
                </button>
                <button
                  onClick={() => placeOrder('buy_pe')}
                  disabled={tradeBusy}
                  style={{ background: '#26a69a', color: '#fff', border: '1px solid #26a69a', borderRadius: 4, padding: '4px 10px', cursor: 'pointer', fontSize: 13, fontWeight: 600 }}
                >
                  {tradeBusy ? 'Sending…' : btnText('PE')}
                </button>
              </>
            )}
            <button
              onClick={exitTrade}
              disabled={tradeBusy}
              style={{ background: 'transparent', color: '#ef5350', border: '1px solid #ef5350', borderRadius: 4, padding: '4px 10px', cursor: 'pointer', fontSize: 13, fontWeight: 600 }}
            >
              {tradeBusy ? '…' : 'Exit'}
            </button>
          </div>
        )}
        {market === 'crypto' && cryptoCfg && /BTC|ETH/.test(rawSymbol) && (() => {
          const coin = rawSymbol.includes('ETH') ? 'ETH' : 'BTC'
          const futures = cryptoCfg.instrument === 'futures'
          const btn = (bg) => ({ background: bg, color: '#fff', border: `1px solid ${bg}`, borderRadius: 4, padding: '4px 10px', cursor: 'pointer', fontSize: 13, fontWeight: 600 })
          return (
            <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}
              title={`Trade in: ${futures ? 'Futures' : 'Options'} (change it in the crypto Trading panel). Exit from the order box on the chart or the Trading panel.`}>
              <span style={{ fontSize: 11, color: '#787b86' }}>{futures ? 'Futures' : 'Options'}{cryptoCfg.withmoney ? ' 💰' : ' 📝'}</span>
              <button onClick={() => placeCryptoOrder(coin, 'long')} disabled={tradeBusy} style={btn('#26a69a')}>
                {tradeBusy ? '…' : futures ? `Long ${coin}` : `Buy ${coin} Call`}
              </button>
              <button onClick={() => placeCryptoOrder(coin, 'short')} disabled={tradeBusy} style={btn('#ef5350')}>
                {tradeBusy ? '…' : futures ? `Short ${coin}` : `Buy ${coin} Put`}
              </button>
            </div>
          )
        })()}
      </div>
      <div ref={containerRef} style={{ flex: 1, minWidth: 0, minHeight: 0 }} />
      {market !== 'crypto' && (
        <StrategyStatusBar index={TRADEABLE_UNDERLYINGS.includes(rawSymbol) ? rawSymbol : chartContract?.underlying ?? null} />
      )}

      {tool && (
        <div style={{ position: 'absolute', top: 44, left: '50%', transform: 'translateX(-50%)', zIndex: 15, background: '#f0b90b', color: '#131722', padding: '4px 10px', borderRadius: 6, fontSize: 12, fontWeight: 600 }}>
          {tool === 'sr'
            ? 'Click chart to place S/R line'
            : tool === 'fib'
              ? (fibArmed ? 'Click the other point' : 'Click swing high or low')
              : (trendArmed ? 'Click the trendline end' : 'Click the trendline start')}
        </div>
      )}

      {(drawings.some((d) => d.symbol === symbol) || alerts.some((a) => a.symbol === symbol)) && (
        <FloatPanel title="Drawings & alerts" style={{ top: 44, left: 8 }}>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          {drawings.some((d) => d.symbol === symbol) && (
            <div style={{ background: '#1e222d', border: '1px solid #2a2e39', borderRadius: 6, padding: 8, fontSize: 12, color: '#d1d4dc', minWidth: 160 }}>
              <div style={{ fontWeight: 600, marginBottom: 4 }}>Drawings</div>
              {drawings.filter((d) => d.symbol === symbol).map((d) => (
                <div key={d.id} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, marginBottom: 4 }}>
                  <span>
                    {d.type === 'sr' ? `${d.label || 'S/R'} ${d.price.toFixed(2)}`
                      : d.type === 'ai-trade' ? `AI trade: ${d.direction}`
                      : d.type === 'fib' ? `Fib ${d.low.toFixed(2)}–${d.high.toFixed(2)}`
                      : d.type === 'ai-predict' ? `🔮 ${d.bias} (${d.confidence}) ${d.at}`
                      : `${d.label || 'Trend'} ${d.p1.price.toFixed(2)}→${d.p2.price.toFixed(2)}`}
                  </span>
                  <span
                    onClick={() => setDrawings((all) => all.filter((x) => x.id !== d.id))}
                    style={{ cursor: 'pointer', color: '#787b86' }}
                  >
                    ✕
                  </span>
                </div>
              ))}
            </div>
          )}
          {alerts.some((a) => a.symbol === symbol) && (
            <div style={{ background: '#1e222d', border: '1px solid #2a2e39', borderRadius: 6, padding: 8, fontSize: 12, color: '#d1d4dc', minWidth: 160 }}>
              <div style={{ fontWeight: 600, marginBottom: 4 }}>Alerts</div>
              {alerts.filter((a) => a.symbol === symbol).map((a) => (
                <div key={a.id} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, marginBottom: 4 }}>
                  <span>{a.price}{a.message ? ` — ${a.message}` : ''}</span>
                  <span
                    onClick={() => setAlerts((all) => all.filter((x) => x.id !== a.id))}
                    style={{ cursor: 'pointer', color: '#787b86' }}
                  >
                    ✕
                  </span>
                </div>
              ))}
            </div>
          )}
          </div>
        </FloatPanel>
      )}

      {toasts.length > 0 && (
        <div style={{ position: 'absolute', top: 8, left: '50%', transform: 'translateX(-50%)', zIndex: 30, display: 'flex', flexDirection: 'column', gap: 6 }}>
          {toasts.map((t) => (
            <div key={t.id} style={{ background: '#f0b90b', color: '#131722', padding: '8px 14px', borderRadius: 6, fontSize: 13, fontWeight: 600, boxShadow: '0 2px 8px rgba(0,0,0,0.3)' }}>
              🔔 {t.text}
            </div>
          ))}
        </div>
      )}

      {paperHere && (() => {
        const open = paperHere.status === 'open'
        const pnl = open ? (paperHere.last_px - paperHere.entry_px) * paperHere.units * paperHere.inst : paperHere.pnl
        const row = { display: 'flex', justifyContent: 'space-between', marginBottom: 6 }
        return <FloatPanel title={paperHere.mode === 'live' ? '💰 Live strategy trade' : 'Paper trade'} style={{ top: 44, right: 8, width: 240 }}>
          <div style={{ background: '#1e222d', border: '1px solid #2a2e39', borderRadius: '0 0 6px 6px', padding: 10, fontSize: 12, color: '#d1d4dc' }}>
            <div style={row}><b>{paperHere.strategy_name}</b><span style={{ color: paperHere.inst > 0 ? '#26a69a' : '#ef5350' }}>{sideText(paperHere).toLowerCase()} ×{paperHere.qty}</span></div>
            <div style={row}><span style={{ color: '#787b86' }}>P&amp;L {open ? '(live)' : ''}</span>
              <b style={{ color: profitColor(pnl) }}>{fmtPnl(pnl, market, paperHere.symbol)}</b></div>
            <div style={{ color: '#787b86', marginBottom: 6 }}>Entry {pxText(paperHere, paperHere.entry_px)} · Now {pxText(paperHere, open ? paperHere.last_px : paperHere.exit_px)}</div>
            {legsOf(paperHere) && <div style={{ color: '#787b86', marginBottom: 6, whiteSpace: 'pre-line', fontSize: 11 }}>{legsTitle(paperHere)}</div>}
            <div style={{ color: '#787b86', marginBottom: 6 }}>SL {levelText(paperHere, paperHere.sl)} · Target {levelText(paperHere, paperHere.target)}{paperHere.basis === 'chart' ? ' (index)' : basisNote(paperHere)}</div>
            <div style={{ color: '#787b86', marginBottom: 8 }}>Margin {marginText(paperHere)}</div>
            <button onClick={exitPaper} disabled={!open} style={{ width: '100%', background: 'transparent', color: '#ef5350', border: '1px solid #ef5350', borderRadius: 4, padding: '4px 0', cursor: 'pointer' }}>
              {open ? 'Exit' : `Exited (${paperHere.exit_reason || ''})`}
            </button>
          </div>
        </FloatPanel>
      })()}

      {matchedOrder && (
        <FloatPanel title="Pending order" style={{ top: 44, right: 8, width: 240 }}>
        <div style={{ background: '#1e222d', border: `1px solid ${matchedAlert ? ORDER_ALERT_STYLE[matchedAlert.kind].color : '#2a2e39'}`, borderRadius: '0 0 6px 6px', padding: 10, fontSize: 12, color: '#d1d4dc' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 6 }}>
            <b>Pending order</b>
            <span style={{ color: matchedOrder.trend === 'buy' ? '#26a69a' : '#ef5350' }}>{matchedOrder.trend}</span>
          </div>
          <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 6 }}>
            <span style={{ color: '#787b86' }}>P&amp;L {hedgedSell ? '(short + hedge)' : livePnlPoints != null ? '(live)' : ''}</span>
            <b style={{ color: profitColor(livePnlPoints ?? matchedOrder.profit) }}>
              {fmtPnl(livePnlPoints ?? matchedOrder.profit, market, matchedOrder.symbol)}
            </b>
          </div>
          {hedgedSell && matchedOrder.legs?.length > 0 && (
            // each leg of the hedged sell (from the exit bot, every tick): what makes up the combined P&L above
            <div style={{ marginBottom: 8, borderTop: '1px solid #2a2e39', paddingTop: 6 }}>
              {matchedOrder.legs.map((l) => (
                <div key={l.symbol} style={{ marginBottom: 4 }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                    <span style={{ color: l.side === 'SELL' ? '#ef5350' : '#26a69a', fontSize: 11 }}>{l.side} ×{Math.abs(l.qty)}</span>
                    <b style={{ color: profitColor(l.pnl) }}>{l.pnl == null ? 'selling…' : fmtPnl(l.pnl, market, l.symbol)}</b>
                  </div>
                  <div style={{ display: 'flex', justifyContent: 'space-between', color: '#787b86', fontSize: 11 }}>
                    <span>{l.symbol}</span>
                    <span>{l.entry} → {l.ltp ?? '—'}</span>
                  </div>
                </div>
              ))}
            </div>
          )}
          {matchedAlert && <div style={{ marginBottom: 8 }}><OrderAlert alert={matchedAlert} /></div>}
          {matchedOrder.entryPrice == null ? (
            <div style={{ color: '#787b86' }}>No entry price found for this order.</div>
          ) : (
            <>
              <div style={{ color: '#787b86', marginBottom: 6 }}>Entry {matchedOrder.entryPrice}</div>
              <label style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 4 }}>
                Target pt
                <input
                  value={orderEdit.targetpoint}
                  onChange={(e) => setOrderEdit({ ...orderEdit, targetpoint: e.target.value })}
                  style={{ width: 50, background: '#131722', color: '#d1d4dc', border: '1px solid #2a2e39', borderRadius: 4, padding: '2px 4px' }}
                />
              </label>
              <label style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
                Stoploss pt
                <input
                  value={orderEdit.stoplosspoint}
                  onChange={(e) => setOrderEdit({ ...orderEdit, stoplosspoint: e.target.value })}
                  style={{ width: 50, background: '#131722', color: '#d1d4dc', border: '1px solid #2a2e39', borderRadius: 4, padding: '2px 4px' }}
                />
              </label>
            </>
          )}
          <div style={{ display: 'flex', gap: 6 }}>
            <button onClick={saveOrderEdit} disabled={orderBusy} style={{ flex: 1, background: '#2a2e39', color: '#d1d4dc', border: '1px solid #2a2e39', borderRadius: 4, padding: '4px 0', cursor: 'pointer' }}>
              {orderBusy ? '…' : 'Save'}
            </button>
            <button onClick={exitMatchedOrder} disabled={orderBusy || isExited(matchedOrder)} style={{ flex: 1, background: 'transparent', color: '#ef5350', border: '1px solid #ef5350', borderRadius: 4, padding: '4px 0', cursor: 'pointer' }}>
              {isExited(matchedOrder) ? 'Exited' : 'Exit'}
            </button>
          </div>
        </div>
        </FloatPanel>
      )}

      {(() => {
        const pr = drawings.find((d) => d.symbol === symbol && d.type === 'ai-predict')
        return pr && (
          <div style={{ position: 'absolute', left: 8, bottom: 40, zIndex: 15, maxWidth: 'min(360px, 70%)', background: 'rgba(30,34,45,0.92)', border: '1px solid #2a2e39', borderRadius: 4, padding: '6px 28px 6px 8px', fontSize: 12, color: '#d1d4dc' }}>
            <b style={{ color: pr.bias === 'bullish' ? '#26a69a' : pr.bias === 'bearish' ? '#ef5350' : '#f0b90b' }}>
              🔮 {pr.bias.toUpperCase()}</b> · {pr.confidence} confidence · {pr.at}
            {pr.invalidation != null && <> · invalid if {pr.invalidation}</>}
            <div style={{ marginTop: 3 }}>{pr.summary}</div>
            <button onClick={() => setDrawings((d) => d.filter((x) => !(x.symbol === symbol && x.fromPredict)))} title="Clear prediction"
              style={{ position: 'absolute', top: 4, right: 4, background: 'transparent', color: '#787b86', border: 'none', cursor: 'pointer', fontSize: 14 }}>✕</button>
          </div>
        )
      })()}

      {aiOpen && (
        <FloatPanel title="AI Assistant" style={{ top: 44, right: 8, zIndex: 25 }} onClose={() => setAiOpen(false)} storageKey="aiChatPos">
        <AiChat
          symbol={symbol}
          getCandles={() => candlesRef.current}
          takeScreenshot={() => chartRef.current.takeScreenshot().toDataURL('image/png')}
          onAnalysis={addAiDrawings}
          getPrediction={() => drawings.filter((d) => d.symbol === symbol && d.fromPredict)}
          market={market}
          interval={interval}
        />
        </FloatPanel>
      )}

      {(chainLoading || chain) && (
        <div
          onClick={() => { setChain(null); setChainLoading(false) }}
          style={{ position: 'absolute', inset: 0, background: 'rgba(0,0,0,0.6)', display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 20 }}
        >
          <div onClick={(e) => e.stopPropagation()} style={{ background: '#1e222d', border: '1px solid #2a2e39', borderRadius: 6, maxHeight: '85%', maxWidth: '95vw', overflow: 'auto', minWidth: 360 }}>
            {chainLoading && <div style={{ padding: 24, color: '#d1d4dc' }}>Loading chain… (~10-20s, fetching each strike live)</div>}
            {chain?.error && <div style={{ padding: 24, color: '#ef5350' }}>No option chain found for this symbol.</div>}
            {chain && !chain.error && (
              <table style={{ borderCollapse: 'collapse', color: '#d1d4dc', fontSize: 13 }}>
                <thead>
                  <tr style={{ borderBottom: '1px solid #2a2e39' }}>
                    <th style={{ padding: '8px 12px' }} colSpan={2}>CALL</th>
                    <th style={{ padding: '8px 12px' }}>Strike</th>
                    <th style={{ padding: '8px 12px' }} colSpan={2}>PUT</th>
                  </tr>
                </thead>
                <tbody>
                  {chain.chain.map((row) => (
                    <tr key={row.strike} style={{ background: row.strike === chain.atm ? '#2a2e39' : 'transparent' }}>
                      <td
                        onClick={() => pickLeg(symbol.split(':')[0], row.ce.symbol)}
                        style={{ padding: '6px 12px', cursor: 'pointer', textAlign: 'right' }}
                      >
                        {row.ce.ltp != null ? row.ce.ltp.toLocaleString() : '—'}
                      </td>
                      <td style={{ padding: '6px 4px', color: '#787b86', fontSize: 11 }}>{row.ce.volume != null ? `vol ${Math.round(row.ce.volume)}` : ''}</td>
                      <td style={{ padding: '6px 12px', textAlign: 'center', fontWeight: 600 }}>{row.strike}</td>
                      <td style={{ padding: '6px 4px', color: '#787b86', fontSize: 11 }}>{row.pe.volume != null ? `vol ${Math.round(row.pe.volume)}` : ''}</td>
                      <td
                        onClick={() => pickLeg(symbol.split(':')[0], row.pe.symbol)}
                        style={{ padding: '6px 12px', cursor: 'pointer', textAlign: 'left' }}
                      >
                        {row.pe.ltp != null ? row.pe.ltp.toLocaleString() : '—'}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </div>
      )}
    </div>
  )
}
