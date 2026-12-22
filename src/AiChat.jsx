import { useEffect, useState } from 'react'
import AiOrderControls from './AiOrderControls'
import { apiFetch } from './api'

export function candleContext(symbol, candles) {
  return candles.length
    ? `\n\nSymbol: ${symbol}\nLast ${candles.length} candles (time,open,high,low,close):\n` +
      candles.map((c) => `${c.time},${c.open},${c.high},${c.low},${c.close}`).join(';')
    : ''
}

// The chart's 🔮 Predict drawings for this symbol (type ai-predict / sr / ai-trade, fromPredict) as
// text, so Analyze/Ask see the prediction as exact numbers and not only as lines in the screenshot.
export function predictionContext(drawings) {
  const p = drawings.find((d) => d.type === 'ai-predict')
  if (!p) return ''
  const levels = drawings.filter((d) => d.type === 'sr').map((d) => `${d.label.replace('🔮 ', '')} ${d.price}`)
  const t = drawings.find((d) => d.type === 'ai-trade')
  return `\n\nEarlier 🔮 prediction on this chart (made ${p.at}; the dashed line right of the last candle in the screenshot):` +
    `\nBias: ${p.bias}, confidence: ${p.confidence}` + (p.summary ? `\nSummary: ${p.summary}` : '') +
    `\nPredicted path (time,price): ${p.path.slice(1).map((x) => `${x.time},${x.value}`).join(';')}` +
    (p.invalidation != null ? `\nInvalid if price reaches: ${p.invalidation}` : '') +
    (levels.length ? `\nPredicted levels: ${levels.join('; ')}` : '') +
    (t ? `\nPredicted trade: entry ${t.entry ?? '-'}, target ${t.target ?? '-'}, stoploss ${t.stoploss ?? '-'}` : '') +
    `\nCompare the latest candles with this prediction: say whether price is following it, and whether you agree.`
}

// One message for /api/strategy/chat asking the AI to decide every parameter itself from the chart's
// prediction (or, without one, from the candles). Instructions first: the endpoint keeps only 2000 chars.
export function strategyRequest(market, symbol, interval, prediction, candles) {
  return `Build a complete strategy from this chart's AI view and decide ALL parameters yourself. Do not ask me ` +
    `questions: return status "ready" with the full spec. Market: ${market}, chart symbol: ${symbol} (map it to the ` +
    `supported symbol). Chart timeframe ${interval} (use the nearest supported one). Direction from the prediction's bias ` +
    `(bullish = long, bearish = short, neutral = both). Entry rules: concrete indicator conditions that catch the predicted ` +
    `move (e.g. close crossing the predicted entry/levels, EMA or supertrend in the predicted direction). Options: buy ATM, ` +
    `current expiry, quantity 1. Stoploss and target from the predicted stoploss/target (or ATR / rr if none), ` +
    `max_trades_per_day 2. Name it "AI ${symbol.split(':').pop()} ${prediction ? 'prediction' : 'chart'}".` +
    (prediction || '\n\nNo 🔮 prediction on the chart: base it on the candles below.') + candles
}

function formatAnalysis(data) {
  const levels = (data.levels || [])
    .slice().sort((a, b) => b.price - a.price)
    .map((l) => `  ${l.type === 'support' ? 'Support' : 'Resistance'}  ${l.price}${l.label ? ' — ' + l.label : ''}`)
    .join('\n')
  const t = data.trade || {}
  const tradeLine = t.direction
    ? `\n\nTrade idea: ${t.direction.replace(/_/g, ' ').toUpperCase()}` +
      (t.entry != null || t.target != null || t.stoploss != null
        ? '\n  ' + [t.entry != null && `Entry ${t.entry}`, t.target != null && `Target ${t.target}`, t.stoploss != null && `Stoploss ${t.stoploss}`].filter(Boolean).join(' | ')
        : '') +
      (t.reason ? `\n  ${t.reason}` : '')
    : ''
  return `${(data.bias || '').toUpperCase()} — ${data.summary || ''}\n\n${levels ? 'Levels:\n' + levels : ''}${tradeLine}`
}

// Chart chat is kept for the current day (per browser, per acted-as user); a new day starts empty.
function storeKey() {
  try { return `aiChartChat:${localStorage.getItem('actingAs') || ''}` } catch { return 'aiChartChat:' }
}
function loadToday() {
  try {
    const d = JSON.parse(localStorage.getItem(storeKey()))
    if (d?.date === new Date().toDateString()) return d
  } catch { /* storage blocked / bad JSON */ }
  return {}
}

export default function AiChat({ symbol, getCandles, takeScreenshot, onAnalysis, getPrediction = () => [], market = 'india', interval = '15m' }) {
  const [messages, setMessages] = useState(() => loadToday().messages || [])
  const [input, setInput] = useState('')
  const [busy, setBusy] = useState(false)
  const [lastTrade, setLastTrade] = useState(() => loadToday().lastTrade || null)

  useEffect(() => {
    try {
      localStorage.setItem(storeKey(), JSON.stringify({ date: new Date().toDateString(), messages: messages.slice(-60), lastTrade }))
    } catch { /* storage blocked/full */ }
  }, [messages, lastTrade])

  async function analyze() {
    if (busy) return
    const shown = [...messages, { role: 'user', content: '🎯 Professional chart analysis' }]
    setMessages(shown)
    setBusy(true)
    const image = takeScreenshot()
    const context = candleContext(symbol, getCandles().slice(-50)) + predictionContext(getPrediction())
    try {
      const res = await apiFetch(`/api/ai/analyze`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ image, context }),
      })
      const data = await res.json()
      if (data.success) {
        onAnalysis?.(data)
        setLastTrade(data.trade || null)
        setMessages([...shown, { role: 'assistant', content: formatAnalysis(data) }])
      } else {
        setMessages([...shown, { role: 'assistant', content: `Error: ${data.detail || 'analysis failed'}` }])
      }
    } catch {
      setMessages([...shown, { role: 'assistant', content: 'Error: could not reach server.' }])
    }
    setBusy(false)
  }

  // 🧩 AI picks every parameter, the strategy builder validates it, and it is saved (stopped, paper) in My Strategies.
  async function createStrategy() {
    if (busy) return
    const say = (content) => setMessages((m) => [...m, { role: 'assistant', content }])
    setMessages((m) => [...m, { role: 'user', content: '🧩 Create strategy from ' + (getPrediction().length ? 'the 🔮 prediction' : 'this chart') }])
    setBusy(true)
    try {
      const content = strategyRequest(market, symbol, interval, predictionContext(getPrediction()),
        candleContext(symbol, getCandles().slice(-15)))
      const res = await apiFetch('/api/strategy/chat', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ messages: [{ role: 'user', content }] }),
      })
      if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || `HTTP ${res.status}`)
      const text = await res.text()  // ndjson; only the final answer/error matters here
      let answer = null, err = null
      for (const ln of text.split('\n').filter(Boolean)) {
        const { t, v } = JSON.parse(ln)
        if (t === 'answer') answer = v
        else if (t === 'error') err = v
      }
      if (err || !answer) throw new Error(err || 'AI returned no answer')
      if (answer.status !== 'ready' || !answer.spec) { say(`Strategy not created: ${answer.message}`); return }
      const saveRes = await apiFetch('/api/strategy', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ spec: answer.spec }),
      })
      const d = await saveRes.json()
      if (!saveRes.ok) throw new Error(d.detail || `HTTP ${saveRes.status}`)
      say(`✅ Saved "${d.strategy.name}" in My Strategies (stopped). Check it there, then press Start; ` +
        `it runs in paper mode unless you turn its Live switch on.\n\n${answer.message}`)
    } catch (e) {
      say(`Strategy not created: ${e.message || 'could not reach server'}`)
    } finally {
      setBusy(false)
    }
  }

  async function send(withScreenshot) {
    const text = input.trim() || (withScreenshot ? 'Analyze this chart and suggest a strategy with entry, target and stoploss levels.' : '')
    if (!text || busy) return
    const shown = [...messages, { role: 'user', content: text }]
    setMessages(shown)
    setInput('')
    setBusy(true)

    const image = withScreenshot ? takeScreenshot() : null
    const context = candleContext(symbol, getCandles().slice(-50)) + predictionContext(getPrediction())

    try {
      const res = await apiFetch(`/api/ai/chat`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          image,
          messages: [...shown.slice(0, -1), { role: 'user', content: text + context }],
        }),
      })
      const data = await res.json()
      setMessages([...shown, { role: 'assistant', content: data.success ? data.reply : `Error: ${data.detail || 'request failed'}` }])
    } catch {
      setMessages([...shown, { role: 'assistant', content: 'Error: could not reach server.' }])
    }
    setBusy(false)
  }

  return (
    <div style={{ width: 320, height: 480, maxWidth: 'min(92vw, calc(100cqw - 16px))', maxHeight: 'min(75vh, calc(100cqh - 60px))', minWidth: 240, minHeight: 200, resize: 'both', overflow: 'hidden', background: '#1e222d', border: '1px solid #2a2e39', borderTop: 'none', borderRadius: '0 0 6px 6px', display: 'flex', flexDirection: 'column' }}>
      <div style={{ flex: 1, overflowY: 'auto', padding: 10, display: 'flex', flexDirection: 'column', gap: 8 }}>
        {messages.length > 0 && (
          <button
            onClick={() => { if (window.confirm('Start a new chat? Today\'s chat will be deleted.')) { setMessages([]); setLastTrade(null) } }}
            disabled={busy}
            style={{ position: 'sticky', top: 0, zIndex: 1, alignSelf: 'flex-end', background: '#1e222d', color: '#787b86', border: '1px solid #2a2e39', borderRadius: 4, padding: '2px 8px', cursor: 'pointer', fontSize: 11 }}
          >
            ＋ New chat
          </button>
        )}
        {messages.length === 0 && (
          <div style={{ color: '#787b86', fontSize: 12 }}>
            Tap "Analyze this chart" for a screenshot-based read, or ask a question below.
          </div>
        )}
        {messages.map((m, i) => (
          <div
            key={i}
            style={{
              alignSelf: m.role === 'user' ? 'flex-end' : 'flex-start',
              background: m.role === 'user' ? '#2962ff' : '#2a2e39',
              color: '#d1d4dc', borderRadius: 6, padding: '6px 10px', fontSize: 13, maxWidth: '90%', whiteSpace: 'pre-wrap',
            }}
          >
            {m.content}
          </div>
        ))}
        {busy && <div style={{ color: '#787b86', fontSize: 12 }}>Thinking…</div>}
      </div>
      <AiOrderControls
        symbol={symbol}
        direction={lastTrade?.direction}
        entry={lastTrade?.entry}
        target={lastTrade?.target}
        stoploss={lastTrade?.stoploss}
        onMessage={(content) => setMessages((m) => [...m, { role: 'assistant', content }])}
      />
      <div style={{ padding: 10, borderTop: '1px solid #2a2e39', display: 'flex', flexDirection: 'column', gap: 6 }}>
        <button
          onClick={analyze}
          disabled={busy}
          style={{ background: '#2962ff', color: '#fff', border: '1px solid #2962ff', borderRadius: 4, padding: '6px 0', cursor: 'pointer', fontSize: 13, fontWeight: 600 }}
        >
          🎯 Mark levels & suggest trade
        </button>
        <button
          onClick={createStrategy}
          disabled={busy}
          title="AI decides every parameter from the 🔮 prediction (or the chart) and saves it, stopped, in My Strategies"
          style={{ background: '#2a2e39', color: '#d1d4dc', border: '1px solid #2a2e39', borderRadius: 4, padding: '6px 0', cursor: 'pointer', fontSize: 13 }}
        >
          🧩 Create strategy from prediction
        </button>
        <button
          onClick={() => send(true)}
          disabled={busy}
          style={{ background: '#2a2e39', color: '#d1d4dc', border: '1px solid #2a2e39', borderRadius: 4, padding: '6px 0', cursor: 'pointer', fontSize: 13 }}
        >
          📷 Analyze this chart
        </button>
        <div style={{ display: 'flex', gap: 6 }}>
          <input
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => e.key === 'Enter' && send(false)}
            placeholder="Ask about this setup..."
            style={{ flex: 1, background: '#131722', color: '#d1d4dc', border: '1px solid #2a2e39', borderRadius: 4, padding: '6px 8px', fontSize: 13 }}
          />
          <button onClick={() => send(false)} disabled={busy} style={{ background: '#2a2e39', color: '#d1d4dc', border: '1px solid #2a2e39', borderRadius: 4, padding: '6px 10px', cursor: 'pointer' }}>
            Send
          </button>
        </div>
      </div>
    </div>
  )
}
