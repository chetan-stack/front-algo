import { useEffect, useRef, useState } from 'react'
import { apiFetch } from './api'

// "Ask me before each order": a strategy bot waiting for an OK shows up here
// (GET /api/order-confirm, polled every 2s) as a pop-up over every tab. Confirm
// places the order, Reject or no answer before the countdown ends skips it.
export default function OrderConfirm() {
  const [items, setItems] = useState([])
  const [history, setHistory] = useState([])
  // missed requests stay on screen until "Got it" (newer than this time = not seen yet)
  const seenKey = `oc_seen_${localStorage.getItem('actingAs') || 'me'}`
  const [seenAt, setSeenAt] = useState(() => Number(localStorage.getItem(seenKey)) || Date.now() / 1000 - 86400)
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState('')
  const [, tick] = useState(0)
  const seen = useRef(new Set())
  const skew = useRef(0) // server clock - browser clock, so the countdown matches the bot

  useEffect(() => {
    let alive = true
    const load = () => apiFetch('/api/order-confirm').then((r) => r.json()).then((d) => {
      if (!alive) return
      const list = d.items || []
      if (list[0]) skew.current = list[0].now - Date.now() / 1000
      list.forEach((it) => { if (!seen.current.has(it.id)) { seen.current.add(it.id); beep() } })
      setItems(list)
      setHistory(d.history || [])
    }).catch(() => {})
    load()
    const poll = setInterval(load, 2000)
    const clock = setInterval(() => tick((n) => n + 1), 1000)
    return () => { alive = false; clearInterval(poll); clearInterval(clock) }
  }, [])

  const it = items[0]
  const missed = history.filter((h) => h.outcome === 'missed' && h.created > seenAt)
  if (!it) return missed.length ? <Missed list={missed} onDone={() => {
    const t = Math.max(...missed.map((h) => h.created)); localStorage.setItem(seenKey, t); setSeenAt(t)
  }} /> : null
  const left = Math.max(0, Math.round(it.expires - (Date.now() / 1000 + skew.current)))

  async function answer(approve) {
    setBusy(true); setMsg('')
    const r = await apiFetch(`/api/order-confirm/${it.market}/${it.id}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ approve }),
    }).catch(() => null)
    setBusy(false)
    if (!r || !r.ok) return setMsg((await r?.json().catch(() => null))?.detail || 'could not send your answer, try again')
    setItems((xs) => xs.filter((x) => x.id !== it.id))
  }

  const live = /\(LIVE\)/.test(it.summary)
  const btn = { border: 0, borderRadius: 8, padding: '10px 22px', fontWeight: 700, color: '#fff', cursor: 'pointer', fontSize: 14 }
  return (
    <div role="alertdialog" aria-modal="true" aria-labelledby="oc-title"
      style={{ position: 'fixed', inset: 0, background: 'rgba(0,0,0,.6)', display: 'grid', placeItems: 'center', zIndex: 10000 }}>
      <div style={{ background: '#1e222d', border: `2px solid ${live ? '#ef5350' : '#2962ff'}`, borderRadius: 12, padding: 22, width: 'min(92vw, 440px)', color: '#d1d4dc' }}>
        <div id="oc-title" style={{ fontSize: 17, fontWeight: 800, marginBottom: 6 }}>
          {live ? '💰 Confirm REAL-MONEY order' : '📝 Confirm paper order'} · {it.market === 'crypto' ? 'Crypto' : 'India'}
        </div>
        <div style={{ fontSize: 14, margin: '10px 0 14px', wordBreak: 'break-word' }}>{it.summary}</div>
        <div style={{ fontSize: 12, color: left <= 10 ? '#ef5350' : '#787b86', marginBottom: 14 }}>
          Skipped automatically in {left}s if you don't answer.{items.length > 1 ? ` (${items.length - 1} more waiting)` : ''}
        </div>
        {msg && <div style={{ color: '#ef5350', fontSize: 12, marginBottom: 10 }}>{msg}</div>}
        <div style={{ display: 'flex', gap: 10, justifyContent: 'flex-end' }}>
          <button disabled={busy} onClick={() => answer(false)} style={{ ...btn, background: '#ef5350' }}>✕ Reject</button>
          <button disabled={busy} onClick={() => answer(true)} style={{ ...btn, background: '#26a69a' }}>✓ Place order</button>
        </div>
      </div>
    </div>
  )
}

const hhmm = (t) => new Date(t * 1000).toLocaleString([], { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit', second: '2-digit' })

// Requests nobody answered in time (the bot skipped them). Shown until "Got it".
function Missed({ list, onDone }) {
  return (
    <div role="status" style={{ position: 'fixed', right: 16, bottom: 16, zIndex: 9999, width: 'min(92vw, 420px)', maxHeight: '50vh', overflow: 'auto',
      background: '#1e222d', border: '2px solid #ffb74d', borderRadius: 12, padding: 14, color: '#d1d4dc', boxShadow: '0 6px 24px rgba(0,0,0,.5)' }}>
      <div style={{ fontWeight: 800, marginBottom: 8 }}>⌛ You missed {list.length} order request{list.length > 1 ? 's' : ''} (not placed)</div>
      {list.map((h) => (
        <div key={h.id} style={{ fontSize: 12, padding: '6px 0', borderTop: '1px solid #2a2e39' }}>
          <div style={{ color: '#787b86' }}>{hhmm(h.created)} · {h.market === 'crypto' ? 'Crypto' : 'India'}</div>
          <div>{h.summary}</div>
        </div>
      ))}
      <div style={{ textAlign: 'right', marginTop: 8 }}>
        <button onClick={onDone} style={{ border: 0, borderRadius: 8, padding: '7px 16px', fontWeight: 700, color: '#fff', cursor: 'pointer', background: '#2962ff' }}>Got it</button>
      </div>
    </div>
  )
}

export function ConfirmHistory({ market }) {
  const [rows, setRows] = useState(null)
  useEffect(() => {
    const load = () => apiFetch('/api/order-confirm').then((r) => r.json()).then((d) => setRows((d.history || []).filter((h) => h.market === market))).catch(() => {})
    load(); const id = setInterval(load, 10000); return () => clearInterval(id)
  }, [market])
  if (!rows) return null
  const color = { confirmed: '#26a69a', rejected: '#ef5350', missed: '#ffb74d' }
  return (
    <div style={{ marginTop: 12, fontSize: 12 }}>
      <div style={{ color: '#787b86', marginBottom: 4 }}>Order requests (newest first)</div>
      {rows.length === 0 ? <div style={{ color: '#787b86' }}>none yet</div> : (
        <div style={{ maxHeight: 180, overflow: 'auto' }}>
          {rows.slice(0, 30).map((h) => (
            <div key={h.id} style={{ display: 'flex', gap: 8, padding: '3px 0', borderTop: '1px solid #2a2e39' }}>
              <span style={{ color: '#787b86', whiteSpace: 'nowrap' }}>{hhmm(h.created)}</span>
              <b style={{ color: color[h.outcome], minWidth: 70 }}>{h.outcome}</b>
              <span>{h.summary}</span>
            </div>
          ))}
        </div>)}
    </div>
  )
}

function beep() {
  try {
    const ctx = new (window.AudioContext || window.webkitAudioContext)()
    const o = ctx.createOscillator()
    o.connect(ctx.destination); o.frequency.value = 880
    o.start(); o.stop(ctx.currentTime + 0.25)
  } catch { /* no sound allowed yet - the pop-up still shows */ }
}
