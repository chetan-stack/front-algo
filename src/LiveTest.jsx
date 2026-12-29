import { useEffect, useState } from 'react'
import { apiFetch } from './api'

// "Live test" tab: proves the real broker account works end to end before trusting
// the bot with money. 1) check the session, 2) place ONE real pending LIMIT BUY (1 lot
// of a far-OTM option at half its price, so it should not fill), 3) cancel it. If it
// did fill, cancel sells it back at market. SmartApi/live_test.py does the broker work.
const OTM = { NIFTY: 1000, BANKNIFTY: 2500, SENSEX: 3000 }
// Delta Exchange: crypto/live_test_crypto.py — 1 contract of the perpetual, post-only LIMIT BUY pct% below mark
// (DeltaEx rejects limit prices more than 5% from mark, so the backend caps it at 4.5%).
const COINS = ['BTCUSD', 'ETHUSD']
const FINAL = ['complete', 'rejected', 'cancelled']

async function call(broker, action, body = {}) {
  const r = await apiFetch(`/api/live-test/${action}${broker === 'delta' ? '?market=crypto' : ''}`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  })
  const d = await r.json().catch(() => ({}))
  if (!r.ok || d.ok === false) throw new Error(d.message || d.detail || `HTTP ${r.status}`)
  return d
}

export default function LiveTest() {
  const [broker, setBroker] = useState('angel')
  const delta = broker === 'delta'
  const cur = delta ? '$' : '₹'
  const [coin, setCoin] = useState({ symbol: 'BTCUSD', pct: 4 })
  const [log, setLog] = useState([])
  const [busy, setBusy] = useState('')
  const [conn, setConn] = useState(null)
  const [form, setForm] = useState({ underlying: 'NIFTY', right: 'CE', otm: OTM.NIFTY })
  const [test, setTest] = useState(null) // place() result
  const [order, setOrder] = useState(null)

  const add = (ok, text) => setLog((l) => [{ t: new Date().toLocaleTimeString(), ok, text }, ...l].slice(0, 50))

  async function run(name, fn) {
    setBusy(name)
    try { await fn() } catch (e) { add(false, `${name}: ${e.message}`) }
    setBusy('')
  }

  const check = () => run('Check connection', async () => {
    const d = await call(broker, 'check')
    setConn(d)
    add(true, delta ? `DeltaEx connected · wallet ${d.funds_ms} ms · available ${d.cash} · IP ${d.public_ip}`
      : `Connected as ${d.client} (${d.name}) · profile ${d.profile_ms} ms · funds ${d.funds_ms} ms · cash ₹${d.cash} · IP ${d.public_ip}`)
  })

  const place = () => {
    if (!window.confirm(delta
      ? `Place a REAL pending post-only LIMIT BUY of 1 contract of ${coin.symbol} ~${coin.pct}% below its price on your live DeltaEx account?\n\nIt should not fill. You cancel it in the next step; if it does fill, cancel closes it at market.`
      : `Place a REAL pending LIMIT BUY of 1 lot (${form.underlying} ${form.right}, ~${form.otm} pts OTM) at half its price on your live broker account?\n\nIt should not fill. You cancel it in the next step; if it does fill, cancel sells it back at market.`)) return
    run('Place test order', async () => {
      const d = await call(broker, 'place', delta ? coin : form)
      setTest(d); setOrder(d.order)
      add(true, `Placed ${d.symbol} BUY ${d.qty} LIMIT ${cur}${d.limit} (${delta ? 'mark' : 'LTP'} ${cur}${d.ltp}) · order ${d.orderid} · ${d.place_ms} ms · broker status: ${d.order?.status || 'not in book yet'}${d.order?.text ? ` (${d.order.text})` : ''}`)
    })
  }

  const cancel = () => run('Cancel / exit', async () => {
    const d = await call(broker, 'cancel', { orderid: test.orderid })
    setOrder(d.order)
    add(true, `Order ${test.orderid}: ${d.order?.status}${d.cancel_ms != null ? ` · cancel ${d.cancel_ms} ms` : ''}`)
    if (d.exit) add(d.exit.filled > 0, `It had filled - sold back ${d.exit.filled} @ ${cur}${d.exit.avg} (${d.exit.status}${d.exit.text ? `, ${d.exit.text}` : ''})`)
  })

  // live status of the test order until it is final
  const st = String(order?.status || '').toLowerCase()
  useEffect(() => {
    if (!test?.orderid || FINAL.includes(st)) return
    const id = setInterval(() => call(broker, 'status', { orderid: test.orderid }).then((d) => setOrder(d.order)).catch(() => {}), 3000)
    return () => clearInterval(id)
  }, [test?.orderid, st, broker])

  const box = { background: '#1e222d', border: '1px solid #2a2e39', borderRadius: 10, padding: 14, marginBottom: 12 }
  const btn = (bg) => ({ border: 0, borderRadius: 8, padding: '8px 16px', fontWeight: 700, color: '#fff', cursor: 'pointer', background: bg })
  const input = { background: '#131722', color: '#d1d4dc', border: '1px solid #2a2e39', borderRadius: 4, padding: '5px 8px' }
  const pending = test && !FINAL.includes(st)

  return (
    <div style={{ padding: 16, color: '#d1d4dc', fontSize: 13, maxWidth: 820 }}>
      <h2 style={{ margin: '0 0 4px' }}>🧪 Live connectivity test</h2>
      <div style={{ color: '#787b86', marginBottom: 14 }}>
        Uses your <b>real broker account</b> (ignores "With money"). Nothing is added to the bot's orders or P&amp;L.
      </div>
      <div style={{ display: 'flex', gap: 8, marginBottom: 12 }}>
        {[['angel', 'AngelOne (India)'], ['delta', 'Delta Exchange (crypto)']].map(([k, label]) => (
          <button key={k} disabled={!!busy || (pending && broker !== k)} onClick={() => { setBroker(k); setConn(null); setTest(null); setOrder(null) }}
            style={{ ...btn(broker === k ? '#2962ff' : '#2a2e39'), fontWeight: broker === k ? 700 : 400 }}>{label}</button>
        ))}
      </div>

      <div style={box}>
        <b>1. Broker connection</b>
        <div style={{ margin: '8px 0', color: '#787b86' }}>Login session, funds and this server's public IP (must match the IP registered for your API key).</div>
        <button style={btn('#2962ff')} disabled={!!busy} onClick={check}>{busy === 'Check connection' ? 'Checking…' : 'Check connection'}</button>
        {conn && <span style={{ marginLeft: 12, color: '#26a69a' }}>✓ {conn.client} · {delta ? 'available' : 'cash ₹'}{delta ? ' ' : ''}{conn.cash} · IP {conn.public_ip}</span>}
      </div>

      <div style={box}>
        <b>2. Place a pending test order</b>
        <div style={{ margin: '8px 0', color: '#787b86' }}>
          {delta ? 'One contract of the perpetual future, post-only LIMIT BUY a few % below its price (DeltaEx allows at most 5% away), so it waits as a pending order.'
            : 'One lot of a far out-of-the-money option, LIMIT BUY at half its price, so it waits at the exchange as a pending order.'}
        </div>
        {delta && <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'center', marginBottom: 10 }}>
          <label>Coin <select style={input} value={coin.symbol} onChange={(e) => setCoin({ ...coin, symbol: e.target.value })}>
            {COINS.map((c) => <option key={c}>{c}</option>)}</select></label>
          <label>% below price <input style={{ ...input, width: 70 }} type="number" min="1" max="4.5" step="0.5" value={coin.pct} onChange={(e) => setCoin({ ...coin, pct: e.target.value })} /></label>
        </div>}
        {!delta && <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'center', marginBottom: 10 }}>
          <label>Index <select style={input} value={form.underlying} onChange={(e) => setForm({ ...form, underlying: e.target.value, otm: OTM[e.target.value] })}>
            {Object.keys(OTM).map((u) => <option key={u}>{u}</option>)}</select></label>
          <label>Option <select style={input} value={form.right} onChange={(e) => setForm({ ...form, right: e.target.value })}><option>CE</option><option>PE</option></select></label>
          <label>Points OTM <input style={{ ...input, width: 80 }} type="number" min="0" value={form.otm} onChange={(e) => setForm({ ...form, otm: e.target.value })} /></label>
        </div>}
        <button style={btn('#ef6c00')} disabled={!!busy || pending} onClick={place}>{busy === 'Place test order' ? 'Placing…' : 'Place test order (real)'}</button>
        {test && (
          <div style={{ marginTop: 10, padding: 10, background: '#131722', borderRadius: 6 }}>
            <div><b>{test.symbol}</b> · BUY {test.qty} @ LIMIT {cur}{test.limit} ({delta ? 'mark' : 'LTP'} {cur}{test.ltp}) · {delta ? 'position value if filled' : 'max cost if filled'} {cur}{test.max_cost}</div>
            <div>Order {test.orderid} · status <b style={{ color: st === 'rejected' ? '#ef5350' : st === 'cancelled' ? '#26a69a' : '#ffb74d' }}>{order?.status || '—'}</b>
              {order?.filledshares > 0 && <> · filled {order.filledshares}</>}{order?.text && <> · {order.text}</>}</div>
          </div>
        )}
      </div>

      <div style={box}>
        <b>3. Cancel / exit it</b>
        <div style={{ margin: '8px 0', color: '#787b86' }}>Cancels the pending order. If it filled, sells it back at market.</div>
        <button style={btn('#ef5350')} disabled={!!busy || !test} onClick={cancel}>{busy === 'Cancel / exit' ? 'Cancelling…' : 'Cancel / exit test order'}</button>
        {pending && <span style={{ marginLeft: 12, color: '#ffb74d' }}>⚠ a test order is still pending at the broker</span>}
      </div>

      <div style={box}>
        <b>Log</b>
        {log.length === 0 ? <div style={{ color: '#787b86', marginTop: 6 }}>Nothing yet.</div> : log.map((l, i) => (
          <div key={i} style={{ padding: '4px 0', borderTop: i ? '1px solid #2a2e39' : 'none', color: l.ok ? '#d1d4dc' : '#ef5350' }}>
            <span style={{ color: '#787b86' }}>{l.t}</span> {l.ok ? '✓' : '✗'} {l.text}
          </div>
        ))}
      </div>
    </div>
  )
}
