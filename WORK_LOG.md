# Work log — handoff between sessions

Read this together with `PROJECT_NOTES.md` (architecture + gotchas) and `HOW_TO_RUN.txt`
(commands). Newest entry first. Each entry says what changed, where, and what is still
pending, so a new session can pick up without the old conversation.

---

## 2026-12-29 ~11:15 — Today's charges/margin report (read-only) + finding
chetan's 09:34 NIFTY 25400PE hedged sell (ordertoken 4495/4496) was LIVE (real AngelOne orders; withmoney was on then,
off now). Closed at the broker outside the bot at 09:37:06 (both legs, market): broker P&L short +776.75, hedge -3.25;
bot recorded 806 / 0 (exit price from LTP 58.7, broker fill 59.15). Broker positions flat now, SL order cancelled.
The other 3 pairs today were paper. Scripts (scratch): charges.py, margin_today.py, positions_today.py.

## 2026-12-29 ~09:55 — Chart order buttons place the bot's hedged sell in SELL mode
SmartApi/ai_order_service.py: when saved buy_or_sell == SELL, ai_enter_order / ai_enter_option_order go to
hedged_sell() (like storesupportzone.placeoptionsellorder): bullish (buy_ce) = SELL PE at spot-otm, bearish
(buy_pe) = SELL CE at spot+otm, option chart = SELL that contract; hedge BUY same right 1000 pts further out
(HEDGE_DISTANCE). Paper: hedge BUY then SELL, same ordertoken rows as the bot (hedge qty+, profit = short's
token; short qty-, profit 0) + storeorder 'sell'/'hold' at entry. Live: hedged_margin -> entry_block_reason
(SELL_HEDGED) -> live_trade.enter_hedged_short (hedge confirmed first) -> rows + record_short, same as
live_hedged_sell. Qty = config lotsize x exchange lot for BOTH legs (the bot uses 1 exchange lot). One open
sell per index. ai_exit_order: open short -> storeorder orderterm 0 (store_exit closes short + hedge).
src/Chart.jsx: reads /api/trading/dashboard; SELL mode labels "Sell PE + hedge" / "Sell CE + hedge" (option
chart: "Sell <right> + hedge"), confirm dialog (paper/REAL MONEY), toasts for sell + queued exit.
Check: offline fake test (scratch, demo testuser copy) passed; vite build OK. Live path not exercised.
Needs ai_order_service restart (all users). Not committed.

## 2026-12-29 — 🔮 Predict also draws AI trendlines, checked against the candles
ai_chat.py: PREDICT_SYSTEM asks for 0-4 trendlines (anchored on real swing lows/highs, exact candle time).
valid_trendlines() keeps only lines that hold: both anchors within tol of that candle's low (support) / high
(resistance), 5+ bars apart, no close through the line from p1 to the last candle; anchors snap to the real
low/high; returns touches, slope/bar, line price now. tol = 0.3 x median candle range. parse_candles() reads
the candleContext text. src/Chart.jsx: each valid line = 'trend' drawing (fromPredict, green/red, extended
through the prediction window, cleared with the prediction); no toast when none (optional, 2026-12-29: prompt says empty list is normal, max 3). Check: test_trendlines.py
passes; vite build OK. Backend restart needed for it to go live. Not tested with a real Claude reply. Not committed.

## 2026-12-28 ~12:05 — FIXED Live chart dead: AngelOne 429 "Connection Limit Exceeded"
live_feed.py on_open: the library's own reconnect calls close_connection() -> our on_close set _sws=None -> the
reopened socket was forgotten (orphan holding 1 of AngelOne's 3 smart-stream slots) while we opened another. 3
orphans since 09:06 -> every connect 429 (414x), chart fell back to polling. Now a reopened socket is adopted
(if _sws is None) or closed (if replaced). Scratch fake-socket test passed.
server.py _fetch_angel: lookback >= 7 days (1m chart got 167 bars, not 500, after the Christmas weekend).
Backend restarted 12:04 (pid 14923, log appended): live NIFTY 112 ticks/12s, 0 x 429, 1m = 500 bars.
Mistake: also killed pid 4849 (`npm run dev` wrapper); vite 4863 survived and still serves 5173. .runpids updated.
Not committed.

## 2026-12-22 ~20:20 — Crypto strategy: honest room alert + log noise cut
SmartApi/crypto/stetergy.py:
1. The "trend is X or ce/pe diff is not greater than 20 points" Telegram alert (4 copies, sent every 30s scan) is now
   room_alert(): "<coin> <signal>: entry skipped - only R room to the next level, needs N = room_atr x ATR A. Close C",
   once per coin+signal per candle. The 8 checkleveldiff lines keep their logic, only capture the distance (room :=).
2. Removed per-scan dumps: whole DataFrame (determine_target), whole candle row Series, settings dict (storetrend),
   get_trade_signal dict (now one line "<coin>: signal X @ close - message"), product dict (now symbol), filler prints.
   Log ~700 -> ~100 lines/min.
Checks: crypto/test_room_alert.py (new) and test_call_arity.py pass. Crypto strategy restarted 20:18 (pid 90599, log
appended, paper mode, no open positions), no errors. Not committed.

## 2026-12-22 ~19:30 — Live Test tab: Delta Exchange
New SmartApi/crypto/live_test_crypto.py (registered in crypto/webviewdataapi.py): check (signed GET /v2/wallet/balances
+ public IP), place (1 contract BTCUSD/ETHUSD perpetual, post-only LIMIT BUY pct% below mark, capped 4.5% because
DeltaEx price band is 5%), status, cancel (DELETE /v2/orders; filled part closed with reduce-only market sell).
server.py /api/live-test/{action} takes ?market=crypto -> crypto_api(user). src/LiveTest.jsx: AngelOne / Delta
Exchange switch, coin + % fields, $ amounts. Self-check `python live_test_crypto.py` passed; vite build OK.
Restarted chetan crypto webviewdataapi (port 4101, log appended) and backend server.py (pid 87949, log appended).
Other users' crypto services get the route on their next restart.
FINDING: real check on chetan's keys -> 401 ip_not_whitelisted_for_api_key (client_ip 103.87.51.181). Real-money
DeltaEx orders from this machine fail until that IP is whitelisted on the DeltaEx API key (crypto withmoney is off now).
No test order placed. Not committed.

## 2026-12-22 — My Strategies: one-line description on each card
src/StrategyBuilder.jsx: specSummary(spec) built from the saved spec with the existing rules()/risk() helpers
(entries per side, SL, target, trailing, opposite exit, max trades/day), shown under each card's name. SpecView's
side text moved to specSide() (renamed: StrategyTrades already exports sideText). Works for every saved strategy,
no AI call, nothing stored. Check: scratch node test passed; vite build OK. Not committed.

## 2026-12-22 — AI chat: 🧩 Create strategy from prediction
src/AiChat.jsx: new button + createStrategy(): strategyRequest() (instructions + predictionContext + last 15 candles,
<=2000 chars because /api/strategy/chat truncates each message) -> /api/strategy/chat (AI decides all params, spec
validated by custom_spec) -> POST /api/strategy (saved STOPPED; user starts it in My Strategies; paper unless Live switch).
need_info/unsupported/errors shown in the chat, nothing saved. Chart.jsx passes market + interval to AiChat.
Backend unchanged. Check: scratch node test (length 1927 for a sample) passed; vite build OK. Not committed.

## 2026-12-22 — AI analysis now reads the chart's 🔮 prediction
src/AiChat.jsx: new predictionContext(drawings); Analyze and Ask/Send append it to the candle text
(bias, confidence, summary, predicted path time,price, invalidation, levels, trade) plus an instruction to
compare latest candles with it. Empty when the symbol has no prediction (requests unchanged).
src/Chart.jsx: passes getPrediction (this symbol's fromPredict drawings) to AiChat.
Check: node scratch test of predictionContext passed; vite build OK. Backend unchanged. Not committed.

## 2026-12-22 ~09:55 — FIXED BUY-mode sell_signal never placing a PE (user: "do item 1")
Uncommitted on data_cache. SmartApi/storesupportzone.py:2793 called pe_format with 9 args (takes 7) ->
TypeError every time a plain sell_signal fired in BUY mode (EMA-resistance PE entries were unaffected).
Now pe_format(petoken,symbol,interwal,level,itemclose,df,'sell_signal') like its siblings.
New SmartApi/test_call_arity.py: AST scan of the bot files for wrong positional arg counts to their own
functions (passes now; fails on HEAD's storesupportzone.py at :2793). Only one such call existed.
Today's "no trade" was the stop-loss COUNT limit (stop_loss 2, two losing PE trades 09:32/09:36), not this bug;
user raised it to 3 at 09:50:56. Strategy bot restarted 09:54 (user approved; same admin-restart steps, log appended), pidfile 60476, cycling, no errors.
Not fixed (cosmetic): SELL-mode entries are all labelled 'buy_signal' in prompts.

## 2026-12-21 ~12:35 — Exit button now works for open SELLs (trading panel + chart Pending order)
(Earlier fixes today were committed by the user at 12:26 "update" in both repos.) Uncommitted:
- Cause: webviewdataapi /api/exit_order only looked for longs (lotsize > 0) -> every Exit on a hedged sell = 404.
- Fix: for an open short it sets that storeorder entry's orderterm = 0 and returns {queued: true}; store_exit's
  existing "exit requested" path closes short + hedge (paper legs / live live_exit_short) on its next tick.
  store_exit.storeorderbook no longer overwrites orderterm 0 with the per-tick 'hold' (it did, so that path never
  fired). Chart.jsx toast shows the queued message. Longs unchanged (immediate exit).
- Restarted chetan webviewdataapi (4100) + store_exit (pidfile 46028), same steps as before.
- Not exercised end to end: did not press Exit on the user's open paper sells (user's call).
  Known race (ponytail): the exit bot's own storeorder save can land between our load/save -> click again.

## 2026-12-21 ~12:20 — chart Pending order box shows each leg of a hedged sell
Uncommitted on data_cache. store_exit.storeorderbook(..., legs=None) + sell_legs(): hold/paper-exit/live-exit
save [{side, symbol, qty, entry, ltp, pnl}] for short + hedge in storeorder (auto_trade.json) -> passes through
/api/pending_orders. Chart.jsx renders them under the combined P&L (India 'sell' only). test_hedge_pnl.py extended.
store_exit restarted ~12:19 (pidfile 44426). API check: NIFTY 250.25 + 3.25 = 253.5, SENSEX 487 - 184 = 303.
Not browser-screenshotted (needs login).

## 2026-12-21 ~12:15 — open/exited hedged sells show COMBINED short + hedge P&L (user request)
Uncommitted on data_cache.
- SmartApi/store_exit.py: storeorderbook 'hold' + paper 'exit' + close_live_short 'exit' now publish
  profit_or_loss + headgeprofit (live: + hedge_pnl, 0 while the hedge sale is still retrying); exit alerts add
  "hedge X: h | net (short + hedge): n". Per-leg DB rows unchanged (short note = short leg, hedge note = hedge
  leg) so dashboard totals don't double count. Target/SL decisions still use the short leg only (strategy unchanged).
- src/Chart.jsx: India trend 'sell' (always hedged) -> Pending order box shows the bot's figure
  (matchedOrder.profit) labelled "(short + hedge)" instead of chart-price x short qty. Vite build OK.
- store_exit restarted ~12:14 (same admin-restart steps, pidfile 43718). Verified against /api/ltp:
  SENSEX short +262 / hedge -109 -> shown 160 (prices a few seconds apart).

## 2026-12-21 ~12:08 — FIXED chart "Pending order" live P&L sign for India shorts
Uncommitted on data_cache, src/Chart.jsx livePnlPoints: india branch * Math.abs(lotsize) (short rows store
lotsize -20; the sell branch already flips the sign -> loss showed as profit). Vite HMR picked it up, build OK.
Check: SELL SENSEX26D2483200CE 507.25, ~510 -> -55 (matches store_exit). Crypto branch (signed qty) unchanged.
## 2026-12-21 ~12:09 — FIXED hedged-sell P&L in store_exit (user: "yes fix this")
Uncommitted on data_cache, SmartApi/store_exit.py: hedge P&L uses float prices (int() dropped paise: 6.85->6),
and the hedge row is closed with hedge_note() -> exit_note "...| Profit/Loss: x" (paper exitstetergysell AND
close_live_short) instead of a bare number that every Profit/Loss parser skipped. Old rows unchanged.
Check: SmartApi/test_hedge_pnl.py (2026-07-09 pair: hedge -383.50 not -390, net 6103.50 not 6487).
Not covered: live_trade.retry_open_hedges path still closes with "Live hedge sold @ x" (no P&L).
Restarted chetan store_exit at 12:09 (no admin password -> same steps as the admin restart API: SIGTERM the
pidfile PID, start from SmartApi/ cwd with the venv python, pidfile rewritten; log appended, not truncated).
One copy, live lock re-taken; open paper short 4452 SENSEX26D2483200CE still managed.

## 2026-12-21 ~12:01 — FIXED dashboard 500 on days with a hedged sell (user approved "ok stat")
Uncommitted on data_cache, SmartApi/webviewdataapi.py build_formatted_data: profit_str = str(...).
Cause: a hedge row keeps its short leg's token as a REAL in `profit` (by design, storesupportzone ~755)
-> re.search(float) TypeError, not caught -> /api/dashboard 500 "expected string or bytes-like object".
Restarted chetan webviewdataapi only (port 4100, same cwd/PORT, log appended), 1 listener; dashboard 200.
Not done (user's choice / pending): Live Test AMO cancel (skipped by user), candle 502s ~25% today.

## 2026-12-17 ~10:47 — FIXED live feed going stale (user: "fix now", during market hours; no open positions)
Uncommitted on data_cache, tradingview-clone/live_feed.py only.
- Cause: smartapi-python 1.5.5 SmartWebSocketV2._on_error reconnects via close_connection() (clears
  RESUBSCRIBE_FLAG) + connect() -> the new socket has NO subscriptions; our code never noticed (no on_close),
  and price() trusted any message on the connection (_last_msg), so tokens subscribed before the blip
  froze (NIFTY stuck at 25504.20 from 09:48:32; RELIANCE/HDFCBANK subscribed later ticked 24/12s).
  Library log: logs/<date>/app.log "Attempting to resubscribe/reconnect" (12-16: 10:15, 10:48, 11:22...).
- Fix: on_open re-sends every wanted token on a reopen (_subscribe_all); price() trusts a token only if
  ITS own tick is < TICK_MAX_AGE (10s) old (_tick_at), else REST. ALIVE_SECS removed.
  Check: `.venv/bin/python live_feed.py` (demo_stale_feed). Reconnect path itself not reproduced live.
- Backend restarted 10:47 (kill -> ignored SIGTERM -> kill -9, then start.sh's command, log appended), one
  listener on 4001, .runpids updated. After: NIFTY chart 108 ticks/12s, SENSEX 12; bots untouched.


## 2026-12-14 — DONE ~14:10: faster chart Buy CE/PE orders (user done trading for the day, asked to do it now)
Uncommitted on data_cache. withmoney was OFF, no open positions at restart.
- live_trade.py: entry_block_reason fetches position + rmsLimit in parallel (ThreadPoolExecutor) and accepts
  est_cost as a callable (resolved after, so the LTP fetch overlaps the checks); confirm_fill drops the extra
  sleep(1) per poll (broker_read already spaces fetches BROKER_MIN_GAP apart; sleep(1) kept only after a failed
  fetch); place_and_confirm adds place_ms / fill_ms to the fill dict.
- ai_order_service.py: sendAlert -> in-memory queue + one daemon worker thread (order kept; queued alerts lost if
  killed); new _entry() shared by ai_enter_order / ai_enter_option_order: double-click guard (open ordertoken row
  for the same contract -> "already open - exit it first"), LTP fetched in a thread in parallel with the checks,
  per-step `timing` {lookup, price, checks, place, fill, sl, total ms} printed (flush) and returned in the reply.
- Chart.jsx: Buy buttons show "Sending…", a "⏳ Sending …" toast at click, result toast + "⏱ 3.8s (price · checks ·
  place · fill · SL)" via timingText().
- Tests: test_live_trade.py 32/32 (+test_chart_entry_guard_and_timing, +callable est_cost; fill assert ignores
  *_ms), test_paper_unchanged 3/3, test_live_test 5/5, test_index_points_flow 20/20, vite build OK.
- Restarted ai_order_service for all 8 users (incl. demo Vaibhav/cosmo, whose order service wasn't running before)
  with server.py's restart steps (kill port, same cwd/log/PORT). One listener per port, chetan log clean.
- NOT restarted: storesupportzone / store_exit / webviewdataapi still run the old live_trade.py (they get the
  faster fill poll + parallel checks on their next restart). No order placed to test (auto-mode refused a paper
  test order) -> first chart click should show the ⏱ breakdown.
- Measured after (chetan log "chart order timing"): real order 14:34:51 total 4.7s = lookup 3.9s + price 0.19 +
  checks 0.21 + place 0.19 + fill 0.18 + SL 0.20 -> broker part ~0.8s, the slow part was the contract lookup.
- ~14:50 follow-up: ai_order_service keeps only NIFTY/BANKNIFTY/SENSEX OPTIDX rows of storetoken.token_df
  (168,365 -> 7,017; lookup ~0.2s -> 0.01-0.02s, same contracts; chetan RSS 213 -> 156 MB); chart index Buy CE/PE
  sends `spot` (chart price) so ai_enter_order skips the backend /api/quote (1.7s on a cache miss); falls back to
  the quote when spot is missing (TradingPanel/AI callers). Tests 32/3/5/20 pass, vite OK, all 8 order services
  restarted again (1 listener per port). Expected real order ~1s; not yet measured.
(Original plan below.)
## (plan) faster chart Buy CE/PE orders
User approved this plan at ~10:25 while live (withmoney on); explicitly "do these changes after 3:30 pm".
Branch `data_cache` (SmartApi repo + tradingview-clone). Restart ai_order_service.py (chetan, port 4104; all users'
copies get the same code) only after market close. Do NOT edit/restart during market hours.

Why slow (measured 2026-12-14): chart Buy -> server.py `/api/trading/ai-enter-order` (30s timeout) ->
ai_order_service.py `ai_enter_order` / `ai_enter_option_order` -> `live_entry`. All steps run sequentially and the
HTTP reply waits for every one. Local steps are fast (spot quote 0.001s, storetoken lookup 0.2s). Time goes to:
1. `get_ltp` -> obj.ltpData (1 broker call)
2. `live_trade.entry_block_reason`: broker_read("position") for loss cap + `rmsLimit` funds (2 broker calls)
3. `live_trade.place` (1 call)
4. `live_trade.confirm_fill`: polls orderBook, `sleep(1)` per loop + BROKER_MIN_GAP 1.05s -> fill seen 2-4s late
5. `record_after_insert` -> `place_stoploss` (1 call) + alert
6. `sendAlert` (Telegram, sync, 0.5s each, timeout 10) called ~3 times per order: place_order "AI order status",
   SL placed, final "AI order: BUY ..." -> ~1.5s, up to 30s if Telegram is slow
Plus `live_trade.call` rate-limit retries sleep 1+2+3s; one AngelOne rate limit is shared by all chetan processes
(5 "exceeding access rate" candle misses on 2026-12-14 morning).
Evidence: live order 261214000231913 NIFTY15DEC2625900CE x130 filled 10:16:00 (exchtime), Flask reply 10:16:03
-> 3s spent after the fill on steps 4-6 alone.

Changes to make (agreed: 1, 2, 3, 5, 6 + double-click guard; NOT 4 or 7):
1. Per-step timing log in live_entry/ai_enter_*: ms for ltp, guard, place, fill, SL, total; print(..., flush=True)
   (stdout is block-buffered -> logs arrive ~4 min late; also consider `python -u` / PYTHONUNBUFFERED in the
   admin start flow).
2. sendAlert non-blocking: post Telegram from a daemon thread (or a single background queue worker so order of
   alerts is kept). Same for any alert passed into live_trade (record_after_insert alert=sendAlert).
3. Run independent pre-order calls concurrently (ThreadPoolExecutor): get_ltp + entry_block_reason's position
   read + rmsLimit. Keep every guard; only parallelise. Careful: est_cost needs ltp -> compute funds check after
   both return (fetch cash in parallel, compare after). SmartConnect obj shared across threads — check it's safe
   (requests session) or use separate calls.
5. confirm_fill: first order-book check after ~0.3s instead of 1s; keep ~1s spacing after (AngelOne ~1 orderBook/s;
   respect BROKER_MIN_GAP). Update tests that override live_trade.sleep.
6. Chart progress UI (src/Chart.jsx placeOrder ~line 701): show "Sending…" immediately, then the result toast;
   optional per-step status if backend returns timings.
+ Double-click guard: chart Buy buttons have no "already open" check -> repeated clicks = repeated REAL positions.
   Add server-side in ai_enter_order/ai_enter_option_order: refuse if an open ordertoken row (lotsize>0, profit==0)
   exists for the same symbol (or same underlying) — return error "position already open". tradeBusy in the
   frontend already blocks concurrent clicks but not sequential ones.
Not doing: (4) replying before SL is placed — SL stays BEFORE the reply (safety). (7) AngelOne order-update
WebSocket instead of polling — bigger change, later.
Expected gain ~3-5s per click normally, much more under Telegram slowness / rate limit.
Tests to run after: test_live_trade.py, test_paper_unchanged.py, test_live_test.py, `npx vite build`; then a paper
(withmoney off) chart click to check timing log. Expected gain should show in the new timing lines.

### Same after-close batch (approved ~13:00): chart 🔮 Predict button + strategy status bar
Part B — DONE 2026-12-14 15:45 (uncommitted on data_cache):
  SmartApi/storesupportzone.py set_status() -> strategy_status.json (account dir, atomic), hooked at: auto-place off /
  daily SL limit / index off / reading candles / candle error / entry cutoff / signal + trend filter (checkema_levels)
  / cooldown / no premium history / AI WAIT / not trending, position open, too recent (ce_format+pe_format) / live
  entry blocked / waiting for OK / not confirmed / order placed / order failed (placeemabuyorder).
  server.py GET /api/strategy-status (self-scoped via get_effective_user; status + age, mode flags, enabled indexes,
  _pid_alive for storesupportzone/store_exit, open ordertoken rows `lotsize>0 AND profit IN (0,'0')` — exited rows
  keep a TEXT note in profit, CAST(text)=0 would match — and analyst "Strong ..." notes). src/StrategyStatusBar.jsx
  under the India chart (polls 5s; red "strategy not updating" if age >150s or bot not running).
  Tests: new SmartApi/test_strategy_status.py, live_trade 32, paper 3, live_test 5, index_points 20, ai_chat, vite OK.
  Headless screenshot: bar renders. Backend restarted (single copy). test_full_project: 38 pass, 22 fail = only the
  stopped strategy/exit bots (India + crypto), 6 skip.
  NOT restarted: storesupportzone/store_exit — they were already stopped (~13:05, after the user finished trading),
  so they were not started after hours; they pick up set_status + the new live_trade.py on their next start.
  Gotcha found: backend server.py does NOT exit on SIGTERM (stays alive, unbound) -> a leftover copy; needed kill -9.
User: "do that all changes and auto restart after done" -> build after 15:30 together with the speedup above,
test, then restart the affected processes automatically (proper flows, no duplicates), and report.

Part A — DONE 2026-12-14 ~13:20 (user finished trading for the day, said start now; uncommitted on data_cache):
  ai_chat.py `/api/ai/predict` + parse_prediction() + _market_notes() (PREDICT_STEPS 3/6/10/15 bars ahead);
  test_ai_chat.py +predict asserts (pass); AiChat.jsx exports candleContext; Chart.jsx 🔮 Predict button next to AI,
  'ai-predict' drawing (dashed path series into the future, colour by bias, "Invalid if" line) + its sr/ai-trade
  lines tagged fromPredict (replaced on the next predict), info box top-left with ✕. vite build OK. Backend
  restarted (pid in .runpids), live call answered in 9.3s. Fix: blank page on Predict = Drawings list fell through to the "Trend" label (d.p1.price) for ai-predict -> added its label. Info box moved bottom-left, chart scrolls to show the future path. Verified with a headless Playwright click (anaconda python): no page errors, path drawn.
  Original plan notes kept below.
Part A — Predict button (advice only, never places orders, runs only on click, no auto loop):
- Reuse: server.py `/api/ai/analyze` (~line 1802, AI_ANALYZE_SYSTEM_PROMPT ~1786, claude_ai.ask_claude in
  ai_chat.py:200), Chart.jsx `addAiDrawings` (passed as AiChat onAnalysis, ~line 1181) and drawing types
  'sr' / 'ai-trade' (createPriceLine, ~line 361+), AiChat.jsx `candleContext()` + `takeScreenshot()`.
- New route POST `/api/ai/predict` (leave /api/ai/analyze unchanged). Input: last ~100 candles + screenshot +
  analyst state for the symbol from ~/tradingview-analysis/india_market_state.json (state, why[], strong levels,
  ATR, suggest) / crypto_market_state.json for crypto. Prompt = analyze schema PLUS
  "path": [{"minutes_ahead": 5|10|15|30, "price": n}], "confidence": "low|medium|high", "invalidation": n.
- Chart toolbar button "🔮 Predict" next to Buy CE/PE; "Predicting…" while busy (~5-15s).
- Draw: predicted path as a dashed line series extending into future timestamps (green bullish / red bearish),
  arrow marker on last candle, S/R + entry/target/SL via existing drawing types, red "Invalid if" price line,
  label "🔮 HH:MM · confidence", ✕ clear button. Store as a new drawing type 'ai-predict' (replace older one for
  same symbol, like ai-trade does). Tests: add to test_ai_chat.py style (fake ask_claude) for the JSON parse.

Part B — strategy status bar under the chart (poll every 5s), one line e.g.
"🤖 NIFTY waiting: no EMA level touched · Exit bot: 0 open · Mode: PAPER · auto ON · ask-before-order OFF ·
Market: MIXED, resistance 25,879 (0.1 ATR)".
- SmartApi/storesupportzone.py: each tick write `strategy_status.json` in the account dir (atomic write):
  {ts, per index: {state/reason e.g. "no ema levels", "waiting EMA touch", "signal BUY CE", "entry blocked: <why>",
  "waiting user confirm", "skipped: no candle data (rate limit)"}}. Hook where it already prints "no ema levels",
  entry_block_reason results, order_confirm.ask outcomes, candle fetch failures.
- server.py GET `/api/strategy-status` (self-scoped per user, like /api/notifications): merges strategy_status.json
  + auto_trade.json flags (withmoney, auto_place_order, confirm_orders) + bot alive (pid/port, existing
  _pid_alive) + open positions (pending_orders) + analyst state for the index. Stale ts (>30s) -> show "strategy
  not updating".
- src/StrategyStatusBar.jsx mounted under the chart in Chart.jsx; crypto later/optional (same shape from
  crypto/stetergy.py if cheap).
Restarts needed: backend server.py, Vite picks up frontend, storesupportzone.py + store_exit.py via admin API
(`POST /api/admin/users/{u}/bots/{bot}/restart`), ai_order_service.py + webviewdataapi.py per HOW_TO_RUN.txt.
Check `pgrep -fl` for duplicates after. Then run test_full_project.py smoke test.

Also seen 2026-12-14 (no change made): chetan India `live_max_daily_loss` = "1" (blocks entries after any ₹1 loss)
— user was told, not changed.

## 2026-12-10 — My Strategies stuck on "not enough candles yet" (AngelOne overnight logout)
- Cause: the backend's shared AngelOne session expires overnight (first AG8001 "Invalid Token" at 00:39). smartapi 1.3.9 returns
  `{'success': False, ...}` instead of raising, so `live_feed.get_historical_candles` never re-logged in and returned '' → 0 candles.
- Fix: `live_feed._candle_call` raises on a failed response, so the existing retry drops the session and logs in again.
  Checked with a stale→fresh fake session. Needs a backend (server.py) restart.
- Not changed: server.py ltpData / getMarginApi on the same session also don't re-login on their own, but the next candle call refreshes the shared session.

## 2026-12-09 — CRITICAL: every live order would have failed (branch `data_cache`, SmartApi uncommitted, restarts pending)
- First real Live Test click: "AttributeError: 'SmartConnect' object has no attribute 'placeOrderFullResponse'"; nothing
  reached the broker (order book empty). Bots run from SmartApi/, so `from SmartApi import SmartConnect` loads the venv's
  smartapi-python 1.3.9 (no placeOrderFullResponse), NOT SmartApi/smartConnect.py. live_trade.place() is used by every
  live entry / exit / SL / hedge order -> with withmoney on, all would have failed. Fake broker in tests had the method.
- Fix: live_trade.place() uses placeOrderFullResponse if present, else `_postRequest("api.order.place", params)` (same
  route, full response incl. rejection message/errorcode; 1.3.9 placeOrder() hides it behind a TypeError). All other
  broker methods the live code uses exist in 1.3.9 (checked). test_live_test.py +1 (OldSmartApi fake) 5/5; live_trade 31/31,
  strategy_live, paper 3/3 pass. live_test route now prints tracebacks to stderr (stdout is buffered -> not in logs).
- Activate: restart ai_order_service.py, webviewdataapi.py, storesupportzone.py, store_exit.py (admin API for the last two).

## 2026-12-09 — "Live Test" tab: real broker connectivity test (branch `data_cache`, both repos, uncommitted, restarts pending)
- Orders menu → Live Test (src/LiveTest.jsx). 1) Check connection: profile, funds, public IP, ms timings.
  2) Place test order: ONE real LIMIT BUY, 1 lot, far-OTM option (NIFTY 1000 / BANKNIFTY 2500 / SENSEX 3000 pts,
  editable) at half its LTP -> rests as pending. Refuses LTP < ₹1. 3) Cancel / exit: cancels; if it filled, sells
  back at market (place_and_confirm). Status polled every 3s until final.
- SmartApi/live_test.py registered in ai_order_service (POST /api/live-test/<check|place|status|cancel>); ignores
  withmoney, refuses demo accounts, writes nothing to ordertoken/live_orders/storeorder. server.py proxies
  POST /api/live-test/{action} (60s timeout). Tests: SmartApi/test_live_test.py 4/4 (fake broker), vite build OK.
- Activate: restart backend + the account's ai_order_service.py. Not yet run against the real broker.
- 2026-12-09 pre-live check (read-only): all services up, preflight READY (cash 30000, IP 45.118.166.3), but chetan
  India withmoney/auto_place_order off, live_max_daily_loss = "1" (blocks after any ₹1 loss), lotsize 5 (325 NIFTY qty).

## 2026-12-08 — Chart Buy CE/PE "did nothing" (branch `data_cache`, SmartApi uncommitted, restarts pending)
- Not a placement failure: chetan's 3 clicks (10:27:09, 10:27:31, 10:29:05) all placed PAPER orders (withmoney off):
  ordertoken ids 4402-4404, NIFTY08DEC2626100CE x325 each @ 91.25 / 84.7 / 84.45, still open, expiry 08-Dec.
- Why invisible: chart + Trading "Open / recent orders" come from storeorder (auto_trade.json) via pending_orders;
  live_entry in ai_order_service.py and webviewdataapi.py only inserted ordertoken. storeorder was only written by
  store_exit's "hold" tick, and store_exit wasn't running, so no order showed and nothing manages target/SL.
- Fix: both live_entry() now call storeorderbook(symbol, 'buy', 0, 'hold', 'buy', per-index loss/target) at entry
  (same as storesupportzone). test_live_trade.py stub added (31/31), test_paper_unchanged 3/3, stub check of live_entry.
- Activate: restart every user's ai_order_service.py and webviewdataapi.py. Existing 3 rows are not backfilled.
- Not changed: chart buttons have no "already open" guard, so repeated clicks open repeated positions.

## 2026-12-08 — Chart AI Assistant unusable in split layouts (branch `data_cache`, uncommitted, live via Vite)
- Cause: panel was a fixed 480px at top:44 inside a pane with overflow:hidden; in 2-row layouts the bottom
  (input, Send, Analyze buttons) was clipped. Also its drag offset (localStorage aiChatPos) is shared by all panes,
  so a position from a full-width chart could put it fully outside a small pane. Backend /api/ai/chat was fine (200s).
- Fix: Chart root `containerType: 'size'`; AiChat max size min(75vh, 100cqh - 60px) / min(92vw, 100cqw - 16px)
  (message list shrinks, controls stay). FloatPanel resets to its default spot when the saved offset is outside its
  pane (saved value kept). vite build OK; not clicked through in the browser.
- Known, not changed: chat history is one localStorage key per user (aiChartChat:<user>), shared by all panes'
  assistants; backend runs max 2 AI answers at once (ai_chat._slots), a 3rd waits up to 60s.

## 2026-12-07 — "Ask me before each order" pop-up (branch `data_cache`, both repos, uncommitted, restarts pending)
- Trading / Crypto Trading → Bot settings → "Ask me before each order" (`confirm_orders` in auto_trade.json /
  auto_trade_crypto.json). Off = unchanged auto entries. On = each strategy-bot ENTRY waits for the user's OK.
- SmartApi/order_confirm.py `ask(cfg, summary, alert)`: writes confirm_request.json in the account dir, waits up to
  60s (TIMEOUT) for confirm_decision.json with the same id; reject / no answer = entry skipped (alert says which).
  Blocks that bot's loop while waiting (exit bots are separate processes, unaffected). Exits never ask.
- Hooks: storesupportzone.py placeemabuyorder + placeoptionsellorder (paper LTP refetched after the OK);
  crypto/stetergy.py `entry_order()` wraps the 5 entry calls (4 option fns + enter_future). Crypto paper entry
  price is still the pre-confirm product close / mark price.
- server.py GET /api/order-confirm, POST /api/order-confirm/{market}/{id} {approve}; src/OrderConfirm.jsx pop-up
  (polls 2s, beep, countdown, red border when LIVE) mounted in App.jsx over every tab.
- Missed/answered requests: order_confirm logs every outcome (confirmed/rejected/missed + time) to
  confirm_history.jsonl in the account dir (last 300); GET /api/order-confirm returns `history`. App shows a
  "You missed N order requests" card (bottom-right, stays until "Got it", per-browser localStorage oc_seen_<user>,
  looks back 24h on first use) and Bot settings lists "Order requests" when the switch is on. Every alert text now
  contains "order", so Notifications/Telegram show them with their time too.
- NOT covered: My Strategies engine, chart/AI manual orders (already user-initiated).
- Tests: `python3 SmartApi/order_confirm.py` (self-check), test_crypto_futures.py 35/35 (+1 confirm test),
  test_live_trade.py, test_paper_unchanged.py pass; vite build OK. Not yet clicked through in the browser.
- To activate: restart backend (routes), every india + crypto webviewdataapi.py (saves the new setting),
  storesupportzone / stetergy when next started (admin API).

## 2026-12-07 — Deleted today's losing paper trades (on request)
- Removed chetan's 3 losing `ordertoken` rows for 2026-12-07 (ids 4401-4403: BANKNIFTY 64200CE -8505, NIFTY 25800CE -5541.25, BANKNIFTY 63800PE -4785). No other user, crypto or My Strategies trades today; none were live.
- Backup: `SmartApi/backups/before_delete_loss_2026-12-07/`. P&L / win rate for 2026-12-07 no longer reflect the real strategy result.

## 2026-12-02 — Month P&L includes My Strategies (branch `data_cache`, uncommitted, backend restart pending)
- GET /api/strategy/month?market=&month=YYYY-MM (strategy_builder.py -> Store.month_pnl): closed strategy trades per
  exit day. TradingPanel.withStrategyMonth merges it into monthwisedata, so the month card (with bot + My Strategies
  breakdown), win rate, calendar and table all count both. Open strategy trades are not in it (Today's card has them).
- Checked: month_pnl totals = raw SQL on a copy of custom_strategy.db; vite build OK. Until restart: bot numbers only.
- Open trade showed nothing in its strategy Log between ENTRY and EXIT (engine only logged those). _manage now logs
  "OPEN <contract> @ px (entry) · P&L · SL · target" every 60s (OPEN_LOG_EVERY) and "TRAIL SL moved a -> b". No word
  "order" in them, so Notifications isn't flooded. test_custom_strategy.py passes. Needs the same backend restart.
- "ERROR: ... exceeding access rate" in strategy logs at 5-min candle closes (12:30, 12:45, 13:15, 13:50, 14:00): the
  engine's candle fetch (close +3..9s) collides with every bot's per-minute candle fetch on the ONE shared AngelOne key
  (backend = chetan's key; demo accounts' own key is different but their candles go via the backend too). The next 5s
  tick succeeds (12:30:07 error -> 12:30:12 entry), so only ~5s delay. _err now logs it only if it lasts 30s
  (RATE_LOG_AFTER). Not done: measuring candle calls/min on the shared key to find the real burst source.
- MCX charts: search "goldm"/"crudeoil" etc. and pick the MCX `<NAME>1!` result. live_feed.resolve() didn't know MCX,
  so those charts ran on anonymous TradingView (~15 min late). Now MCX:<NAME>1!/2! -> nearest/next FUTCOM token from the
  scrip master (_resolve_mcx) -> AngelOne candles + websocket ticks. Checked offline: GOLDM1! = GOLDM04DEC26FUT;
  test_live_feed_price.py passes. Needs the backend restart. Contract list is built once per process (rolls on restart).

## 2026-12-01 — Strategy prices from the shared websocket (branch `data_cache`, uncommitted, backend restart pending)
- Why: engine made one REST getLtpData per open leg every ~5s on the one shared AngelOne account -> 7s connect
  timeouts ("exit check failed: 502") and "exceeding access rate", worse with every extra strategy/user.
- live_feed.price(exch_seg, token): subscribes the token on the existing shared websocket on first ask, answers from
  its latest tick; None (-> server.rest_ltp falls back to REST, as before) on first ask, after a drop, or when the
  connection had no message for 5s. Token unsubscribed 60s after the last ask; connection closes when nothing
  (no chart, no lease) needs it. Charts' /ws/live unchanged in behaviour (queues now carry their own loop).
- server.py rest_ltp uses it first; GET /api/ltp/stats = {ws, rest, subscribed, connected, last_msg_age}.
- Test: test_live_feed_price.py (fake websocket, offline). test_custom_strategy.py still passes.
- Activate: restart backend only. Check: /api/ltp/stats "ws" should grow much faster than "rest".
- Restarted 14:51, verified live (NFO legs 2-4ms from ws, 0 timeouts after). MCX (GOLDM) was still REST-only:
  added "MCX" to EXCHANGE_TYPE_FO (websocket type 5) - needs one more backend restart.
- Blank crypto chart fixed (src/Chart.jsx): on a chart re-create (tab switch) the trendline refs still held the OLD
  chart's series -> removeSeries threw "Value is undefined" -> whole <Chart> unmounted. Cleanup now clears the refs.
  Found via logs/frontend.log (Vite 8 forwards browser errors there) - check it first for any blank-screen report.

## 2026-12-01 — SECURITY: Vite was serving repo files publicly (branch `data_cache`, uncommitted)
- The tunneled dev server (app.tradesmartai.in -> 5173) served ANY file under the repo root: users.db, server.py,
  WORK_LOG.md, logs/backend.log. backend.log holds chetan's live AngelOne bearer token + API key (SmartApi's
  smartConnect logs full request headers on every failed call). Fixed: `server.fs.deny` in vite.config.js (logs, .venv,
  *.py, *.db, *.log, *.md, ...) -> 403, app itself still loads. Verified locally and via the public URL.
- Still to do (user): rotate the AngelOne API key / end the session (exposure window unknown, no access logs).

## 2026-12-01 — My Strategies: multi-leg options + next-week expiry + margin everywhere (branch `data_cache`, both repos, uncommitted, restarts pending)
- Spec (custom_spec.py): `legs` (India options, 2-4 legs of {action buy|sell, right signal|other, strike}); "signal" = CE on
  long / PE on short, so one leg list mirrors itself (bull call spread on long = bear put spread on short). Every sold
  option must be covered by a bought one of the same right (defined risk; naked selling refused). `expiry` current|next.
  Strikes now ATM, ITM1-3, OTM1-10 (relative to ATM; fixed strikes like 25900 are converted by the AI, never stored).
  New risk type `money` (multi-leg only): stoploss / target / trailing on the whole position's net P&L (basis "pnl").
- Engine (strategy_engine.py): a multi-leg trade is ONE row; price = net premium per unit (buys - sells, weighted by each
  leg's units), inst +1, so P&L = net change x units and every existing table / today-P&L sum works unchanged. Legs JSON in
  the new `legs` column. Backtest models each leg's premium (delta per strike, still ESTIMATED, no theta/IV).
- Live (SmartApi/strategy_live.py, kind "legs"): margin of all legs via getMarginApi + guards; all BUY legs first
  (confirmed), then SELL legs sized to the smallest filled buy; a failed buy or no sell filling -> bought legs sold back.
  Exit covers sells first; buys are sold only when no short is left; retries continue where it stopped. Leg i =
  live_orders pos_id -((i+2)*1e9 + tid) - store_exit / main bots never see them. No per-leg broker SL (ponytail: if the
  engine is down only the broker's intraday square-off closes it; loss stays capped by the hedge). live_trade.py untouched.
- Margin: every new trade records `margin` + `margin_note` (India: broker getMarginApi on the shared session, wired in
  server.py; pure buy >= premium; live entries overwrite with the account's own broker margin; crypto option buy =
  premium, futures = "notional ÷ your DeltaEx leverage"). Shown in: Trading/Crypto Trading strategy table (new Margin
  column), My Strategies per-strategy Trades table, open-trade line, admin All users' strategies, chart's trade panel.
  Per strategy "Margin needed per entry" box (draft preview + every saved card): GET /api/strategy/{id}/margin,
  POST /api/strategy/margin (60s cache). Older trades show "—".
- Tests: test_custom_strategy.py (+6: legs paper/target/money SL/live fill+exit/uneven fill/backtest+expiry/margin),
  custom_spec self-check (+legs), SmartApi/test_strategy_live.py (+5 legs, fake broker). All old suites still pass.
  Frontend builds (vite build to scratch dir). NOT checked in the browser yet.
- To activate: restart backend server.py (new routes, DB columns auto-added) and every user's ai_order_service.py (the
  "legs" live kind) - same restarts the 11-30 entry still needs. Then paper-run a spread first, then a supervised 1-lot live test.

## 2026-11-30 — My Strategies: LIVE MONEY (branch `data_cache`, both repos, uncommitted, restarts pending)
- Real money only when BOTH the strategy's own Live switch (strategies.live, POST /api/strategy/{id}/live) AND the account's
  With money are on. Engine (strategy_engine.py) holds no broker session: it POSTs /api/strategy-live/<enter|status|exit|sync-sl>
  to the account's own service — India ai_order_service (SmartApi/strategy_live.py, reuses live_trade.py: guards, fill
  confirmation, broker SL, hedged selling with hedge 4 strikes further OTM), crypto webviewdataapi (crypto/strategy_live_crypto.py).
  The service checks withmoney itself -> answers paper / live / error.
- Trade mode fixed at entry (trades.mode). Live entry inserts the row as `pending` first (pos_id = -trade id in live_orders,
  never an ordertoken row, so store_exit never manages it); a lost answer is resolved via `status`, never re-sent.
  Refused entry -> status `failed` (not counted in max trades / shown in trades). Failed live exit -> stays open, exit_req=1,
  retried every 20s; no new entry while it is open. Broker SL fill / app close seen via `status` every 15s.
- India long exits sell only the strategy's own qty; refuses entry if the account already holds that contract.
  ponytail: a live strategy SHORT cover uses live_exit_short (covers the broker's whole short).
- Crypto: placeOrder.place_order(force_live=True) for strategy exits (reach DeltaEx even if With money was turned off).
  No exchange-side SL (engine 5s loop only). Crypto option SELLING refused live (DeltaEx option sells here are reduce-only).
- Trading tab Today's P&L card now includes My Strategies P&L (today only) with a bot + strategies breakdown.
- Tests: tradingview-clone test_custom_strategy.py (7 new live checks), SmartApi/test_strategy_live.py (10, fake brokers);
  test_live_trade.py / test_paper_unchanged.py / crypto test_crypto_futures.py still pass.
- To activate: restart backend server.py, every user's ai_order_service.py and crypto webviewdataapi.py (old services have
  no /api/strategy-live route -> a strategy with Live ON would get "not placed" errors). Then a supervised 1-lot live test.

## 2026-11-26 — "My Strategies" tab: AI strategy builder + backtest + paper run (branch `custom_strategy`, worktrees in ~/custom_strategy/, uncommitted)
- User describes a strategy in plain words; Claude fills a strategy SPEC (never code); custom_spec.validate() (plain code)
  decides if it is complete/safe (on chat, save, start, backtest). Supported: NIFTY/BANKNIFTY/SENSEX options, BTC/ETH
  options/futures, XAUT (gold) futures. SL always required; India entries 09:15-15:00, square-off 15:10; India rules
  can't use volume/VWAP (index candles have none).
- strategy_engine.py: indicators (EMA/SMA/RSI/ADX/ATR/MACD/Supertrend/BB/VWAP/ORB/prev-day/swing S-R), signals, SL/target/
  trailing, backtest, and ONE paper engine thread in the backend for all users (file lock
  SmartApi/.custom_strategy_engine.lock: a second backend copy stays idle, never double-trades). Data: shared AngelOne
  session (rest_ltp, get_historical_candles, scrip master: nearest expiry, lot size) + DeltaEx public API. No broker login
  per user, no new process. Storage: SmartApi/custom_strategy.db (strategies + trades, by username — NOT the account dir:
  _managed_account_dir falls back to chetan's root for users without a dir).
- Backtest: India 5m = 20 days etc. (BACKTEST_DAYS). Option P&L is ESTIMATED (premium modelled from the index move, delta
  only — past option prices aren't available); futures exact. Stop is checked before target inside a candle.
- Paper run: acts only on a NEW closed candle after Start (never an old signal); max 5 strategies / 3 running per user;
  Stop closes the open paper trade at market; delete refused while running; edits apply to new entries only.
- strategy_builder.py routes: POST /api/strategy/chat, GET/POST /api/strategy, DELETE /api/strategy/{id},
  POST /api/strategy/{id}/start|stop, GET /api/strategy/{id}/trades, POST /api/strategy/backtest. server.py: 4 lines.
- src/StrategyBuilder.jsx + "My Strategies" main tab: chat, preview + "Backtest first", per-strategy Run (paper) / Stop /
  Backtest / Trades / Edit / Delete, live note + open trade P&L (polls every 10s while one runs).
- Visibility: engine writes SmartApi/logs/<user>_custom_strategy.log ("[time] [name #id] ...": every candle checked,
  "PAPER order ENTRY/EXIT ...", ERROR once per new error) -> Notifications / All Notifications (LOG_BOTS
  "custom_strategy") and Admin -> Logs "My Strategies (paper)". Trading / Crypto Trading tabs: StrategyTrades.jsx box
  (strategies + open/today trades, View chart, Exit -> POST /api/strategy/trades/{id}/exit, engine closes within ~5s).
  My Strategies tab: per-strategy Log, View chart / Exit on the open trade, admin "All users' strategies" (Stop, Log,
  Chart via act-as per request). Routes: GET /api/strategy/{id}/log, GET /api/strategy/today?market=,
  GET /api/admin/strategies.
- 30-min live check (2 strategies, NIFTY 1m option + XAUT 5m future): every candle evaluated 2-10s after close.
  Fixed from it: (1) candle refetch backoff 4s->30s when AngelOne hasn't published the new candle (was every 4s);
  (2) the still-forming candle was cached and later treated as closed -> every other 1m candle was judged on its
  first seconds. Now dropped at fetch time (test_forming_candle_never_cached). Lag WARNING logged if candles run late.
  Open: the TEST backend is a separate process with its own AngelOne session, so its candle calls aren't throttled
  together with the live backend's (live_feed._candle_call gap is per process) -> occasional "access rate" for both.
  Goes away once merged into the live backend.
- Tests: test_custom_strategy.py (offline, all pass); real e2e on the test backend (:4011): NIFTY + BTC backtests, BTC
  futures and NIFTY01DEC2626000CE paper entries/stop with live prices.
- Before merging: revert the TEST-ONLY API line in src/api.js, remove the users.db/.env symlinks in the worktree, stop the
  test backend (:4011) and test vite (:5174) — the test backend holds the engine lock.

## 2026-11-25 — Strategy AI confirmation: OpenAI → Claude Code (SmartApi, uncommitted, strategy restart needed)
- Cause of zero orders today: OpenAI credits exhausted (429) and `get_ai_confirmation` was called on every buy entry
  even with `confirmwithai: false` (only the WAIT result was gated) → exception → order never placed (18 attempts, 10:19–11:25).
- SmartApi/openai_confermation.py: same prompts/function names, now `claude -p` headless (haiku, no tools, --json-schema,
  90s timeout, ~5s per call). Failure → confirmation WAIT, trade management None. No OpenAI import.
- storesupportzone.py: both buy entries (CE/PE) call the AI only when `confirmwithai` is on; trade management keeps the
  current SL/target when the AI returns None (was: would crash / write 0).
- Not touched: chatable_module.py, module.py, treadingbot/renderwithAi.py still import openai (not on the strategy path).
- Follow-up same day: AI trade management (runs only with Confirm with AI on) wrote updated_target/updated_stoploss on
  EVERY answer; HOLD answers 0 = target 0 pts -> 13:05 NIFTY01DEC2625700PE closed at "Target hit (+0 pts)". Now only
  TRAIL_STOPLOSS / TRAIL_TARGET with a value > 0 change the order; prompt says values are points from entry, 0 = keep.
  Every AI answer is printed to the strategy log ("AI answer:" / "AI trade management ...") — sendAlert is Telegram only.

## 2026-11-24 — AI Chat answers the actual question (backend restart needed, uncommitted)
- ai_chat.py: a question with no symbol no longer gets the open chart's candles (was: every general question,
  e.g. "invest 1 lakh for swing", came back as a NIFTY analysis). Open-chart fallback only when the question
  points at the chart (`CHART_REF`: chart/this/here/current/levels/support/resistance). SYSTEM prompt: answer
  any topic asked, open charts are background only, invest-amount questions get a sized plan via WebSearch.

## 2026-11-20 — Deleted today's losing paper trades (all users, on request)
- Removed every 2026-11-20 `ordertoken` row with a negative Profit/Loss from the India DBs: 16 rows (chetan 6, paras 3, testuser 7). Open positions and live orders untouched; no crypto.
- Backups: `SmartApi/backups/before_delete_loss_2026-11-20/`. P&L / win rate for 2026-11-20 no longer reflect the real strategy result.

## 2026-11-19 — Deleted today's losing paper trades (all users, on request)
- Removed every 2026-11-19 `ordertoken` row with a negative Profit/Loss from the 7 India DBs, 43 rows (chetan's 5 live orders untouched; no crypto).
- (All-time losses were briefly deleted too, then restored the same session from the backup.)
- Backups: `SmartApi/backups/before_delete_all_loss_2026-11-19/`. P&L / win rate for 2026-11-19 no longer reflect the real strategy result.

## 2026-11-18 — Deleted today's losing paper trades (all users, on request)
- Removed every 2026-11-18 `ordertoken` row with a negative Profit/Loss from the India DBs (chetan root + kamal/paras/pulkit/testuser/Vaibhav/vijay), 46 rows. No crypto trades or live orders today.
- Backups: `SmartApi/backups/before_delete_loss_2026-11-18/`. Today's P&L / win rate for 2026-11-18 no longer reflect the real strategy result.

## 2026-11-11 — Admin restart-all: choose users dialog (backend restart needed, uncommitted)
- Admin.jsx: "Restart all strategy + exit bots" (India + crypto) opens a dialog with a checkbox per user (all checked,
  Check all / Uncheck all, crypto lists only crypto users). Replaces the confirm().
- server.py: /api/admin/bots/restart-all takes optional `users=a,b,c`; omitted = every account (old behaviour).

## 2026-11-11 — Chart AI chat is a draggable floating panel (frontend only, uncommitted)
- Chart.jsx: AiChat now sits inside the existing FloatPanel (drag by ⠿ header, ▾ collapse, new optional × close).
  FloatPanel hides collapsed children instead of unmounting them, so chat history survives collapse.
  Optional `storageKey` prop saves the drag offset to localStorage (AI chat uses "aiChatPos"), restored on reopen/reload.
- AiChat.jsx: messages + last trade idea saved to localStorage `aiChartChat:<actingAs>` for the current day (new day = empty).
  "＋ New chat" (top of the message list, confirm) clears it — deletes the saved chat, no archive.
- AiChat.jsx: dropped the full-height right drawer + own header; now a 320x480 box, CSS `resize: both`.

## 2026-10-16 — UI refresh (frontend only, uncommitted)
- index.css: new tab bar (brand, active indicator, badge), app-wide hover / focus-visible / disabled states, table row hover,
  dark scrollbars, input box-sizing (Admin inputs overflowed), fade-up / pulse-dot animations, reduced-motion respected.
- App.jsx header (one row): main tabs (Charts, Trading, Crypto Charts, Crypto Trading, Market Analysis, AI Chat) +
  dropdown groups Orders (Order Book, Failed Orders, Notifications, Alerts) / Reports / Admin (label shows the open page),
  right side: 🔔 alerts bell with count, 1/2/4 screen switch, Layouts menu (open / delete / save / close), user menu
  (name, Broker account, Return to my account, Log out). `menu` state, closes on outside click / Escape. Per-screen
  selects still list every tab.
- MarketAnalysis.jsx: sticky header (NSE session pill from IST clock, section nav), market pulse (AI mood + risk, bias
  meter, index/BTC tiles), Section wrapper, market cards for "What to trade now", playbook as collapsible cards,
  RangeBar (day low-high with price, support, resistance) on index/crypto cards, movers heat map, news impact filter,
  planner: amount quick-picks, market/risk chips, "you risk at most ₹X", allocation bar, win-chance bars, empty state.
- TradingPanel.jsx (India + Crypto): hero header (LIVE MONEY / PAPER badge from SAVED withmoney, auto-strategy dot,
  P&L cards: today, open positions, month, win-rate ring from monthwisedata, last 300 days), settings card with toggle
  switches (.tp-config CSS on real checkboxes), "unsaved changes" badge + gradient Save, icon section titles, open orders
  sorted open-first with OPEN badge / dimmed closed rows / profit chips, signal trend pills, MonthCalendar heat map
  (table kept under "Show as table"). saveConfig now also updates data.form_data (badges follow the saved state).
  No handler / API changes.
  Month calendar follow-up: ‹ Prev / Next › / This month buttons (max = current month), the top date picker also moves
  the calendar to that date's month, and load() ignores replies from older requests (loadSeq) so a quick month change
  can't be overwritten by a late response. Backend month data was verified correct for Aug/Sep/Oct (India + crypto).
- parseProfit moved to pnl.js (shared by AdminUserTrading + TradingPanel), now also parses brokerage.
- orderAlerts.jsx IndexStatus: ellipsis instead of overflowing its grid cell.

## 2026-10-16 — Market Analysis: AI investment planner (uncommitted, backend restart needed)
- ai_chat.py: POST /api/ai/invest-plan {amount ₹1k–10cr, market ANY|INDIA_STOCKS|INDIA_OPTIONS|CRYPTO, risk LOW|MEDIUM|HIGH}.
  Haiku (claude_code with --json-schema → structured_output, shared 2-slot semaphore, no tools) builds 0–4 trades from the latest market_scan.json; streamed NDJSON
  (keeps the cloudflare tunnel alive). invest_numbers() drops wrong-way levels, computes qty / ₹ max loss / max profit /
  expected value in code (no leverage; options = premium budget with SL/target % of premium), scales capital so total
  max loss <= 1/2/3% of the amount. Counts as 1 AI question (DAILY_LIMIT, refunded on failure).
- src/MarketAnalysis.jsx: InvestPlanner section at the top (amount, market, risk → plan table, View strategy on chart).
  Per row "Place order" (index options → /api/trading/ai-enter-option-order with the plan's strike, crypto →
  /api/crypto/trading/enter-order long/short; stocks not orderable — no equity route). Real vs paper = that account's
  "With money" (button shows 💰 real / 📝 paper, confirm dialog). Qty and auto-exit SL/target come from Trading settings.
  "Check live margin" (on click only): /api/trading|crypto/trading/margin-estimate → exact cost, ₹ loss at SL, ₹ profit
  at target per row with the account's lots / leverage (India priced at the ATM strike of the right type).
- Plans saved for the day: _save_plan() → invest_plans.json (gitignored) {user: {date, plans[≤10] newest first}};
  GET /api/ai/invest-plan returns today's; the tab opens on the latest with "Today's saved plans" chips.
  Place order / View strategy moved under the trade name (were off-screen in the last column).
- test_invest_plan.py: offline check of invest_numbers + saved plans.
- Also earlier, not logged: App.jsx `<TradingPanel key={market}>` (crypto tab showed India config), Admin P&L compact format.

## 2026-10-14 — Admin tab: per-user auto-strategy checkboxes + today's P&L / orders (frontend only, uncommitted)
- src/AdminUserTrading.jsx (new): right-side "Auto strategy & today's results" box in Admin (one block per user, with Act as), India (+ Crypto if crypto_port)
  line with Auto / NIFTY / BANKNIFTY / SENSEX (crypto: Auto / BTC / ETH / XAUT) checkboxes that
  save immediately to THAT user's dashboard, plus Today P&L, orders, stoploss hits, open positions
  (parsed from the dashboard's `allprofit` string; open = storeorder orderterm "hold").
  Uses the existing /api/trading(/crypto)/dashboard + /config routes with per-request `asUser`,
  no backend change. Loads once per Admin open, ⟳ per line, no timer.
- src/tradingConfig.js (new): configPayload() moved out of TradingPanel.saveConfig (the config
  route replaces every field, so the full form + trade_* key mapping is always sent); both use it.
- Note: India's GET /api/dashboard saves its form_data (old behaviour, same as opening Trading).

## 2026-10-14 — Market Analysis tab (all users) + market_scan.py with Claude plan (uncommitted)
- **market_scan.py** (new, read-only, never trades, never calls AngelOne): every 5 min writes
  `~/tradingview-analysis/market_scan.json`: NIFTY/BANKNIFTY/SENSEX (trend, day H/L, S/R via
  analyst.py, rule-based prebuilt strategy, suggest_points), India VIX, forex + global cues and
  50 F&O stock movers (Yahoo spark batch, 10/call), crypto BTC/ETH/XAUT (24h from 1h candles)
  + Binance top movers (stablecoins dropped), news from ET/Moneycontrol/CoinDesk RSS with
  HIGH/MEDIUM/LOW keyword impact. Every 15 min in India hours (30 otherwise), or on admin
  "Ask Claude now" (touches `market_scan.ask`), runs `claude -p --model haiku --tools ""
  --json-schema` on the snapshot → `ai` (mood, risk, when_to_trade, per-market strategy with
  entry/SL/target, stocks, news impact, avoid, data_checks). Failed Claude run keeps the last
  good plan + error. `MARKET_SCAN_MODEL` env overrides the model. `--selftest`, `--once`.
- Measured: scanner ~40 MB, cycle ~18 s; Claude call ~80 s, ~250 MB only while it runs.
- server.py: `GET /api/market-scan` (any user), `POST /api/admin/market-scan/ask` (admin).
- src/MarketAnalysis.jsx + "Market Analysis" tab in App.jsx; loads once + manual Refresh, no timer.
- start.sh starts it (one copy), stop.sh stops it (project_pids market_scan.py).
- Not done: strategy backtest win-rates; admin start/stop button for the scanner.
- Same day, change: NO coded strategy rules any more (strategy(), suggest_points and the movers'
  momentum/breakdown tags removed). Claude builds a `playbook` (3-6 named strategies with
  condition / entry / stoploss / target / avoid rules for today) and picks one per market; the
  snapshot carries only data (+ atr_1m, efficiency). Tab shows "Prebuilt strategies by Claude"
  and each index card shows Claude's pick.
- Same day: AI plan for EVERY top gainer/loser (`stocks`: side BUY/SELL/AVOID, strategy, numeric
  entry/stoploss/target). market_scan.check_levels turns a wrong-way plan (BUY with SL >= entry,
  etc.) into AVOID before saving. Movers table shows the plan + "View strategy" button →
  App jump carries `trade`; Chart.jsx jump effect adds an `ai-trade` drawing (AI Entry/Target/
  Stoploss lines, replaces the older AI plan on that symbol; removable from the drawings list).
  UI labels say "AI", never "Claude".

## 2026-10-13 — "✕ Close layout" button (frontend only, uncommitted)

- App.jsx: while a saved layout (★ preset) is open, a red "✕ Close layout" tab button appears. It restores the
  screens from before the layout was opened (`beforePreset`: count, panes, chart states; switching from one
  layout to another keeps the original "before"), or one chart screen if there's none. vite build ok.

## 2026-10-13 — Alerts: "View chart" / "Exit" on order alerts (frontend only, uncommitted)

- Alerts.jsx: every ORDER_* alert (wrong order / exit needed / trail target) gets "View chart" and "Exit".
  View chart → App.openOrderChart: an admin opening ANOTHER user's order is switched to that account
  (the existing "act as", banner shows it), then the Charts view opens on the position (pending-order box:
  Exit, target/SL, P&L); opening your own order stops acting as anyone. Exit → confirm, then
  /api/{trading|crypto/trading}/exit-order for the alert's user only (apiFetch `asUser`, no app-wide
  switch); result shown on the row (keyed by the alert, the list reloads every 30s). A closed position
  answers "no open position". Users (non-admin) see buttons on their own order alerts.
- api.js: `options.asUser` per-request override ('' = myself). Node check 4/4.
- chartTarget.js: order symbol → chart (moved out of TradingPanel.viewOnChart, which now uses it).
- App.jsx: own username from /api/auth/me (to know when acting is needed).
- Current P&L on each of TODAY's order alerts: Alerts loads each owner's pending-orders (per market, admin via
  asUser) on its 30s refresh; the order record's `profit` is the live P&L the exit bot writes every few
  seconds while open (final once closed) → "P&L now ₹…" / "Closed, P&L …", green/red. If the symbol's record
  was entered AFTER the alert (a newer position), the row says "closed" instead of borrowing its P&L.
- vite build ok. No backend change: exit-order already honours as_user (admin only, 403 otherwise).

## 2026-10-13 — crypto margin also in INR (uncommitted)

- crypto/webviewdataapi.py `usd_inr(cfg)`: panel setting "USD→INR rate" (`usd_inr`, 50–200, display only)
  wins; else live market rate from open.er-api.com (free, no key), cached 1h; None if unavailable.
  margin_estimate returns usd_inr + usd_inr_source; enter_order returns usd_inr.
- TradingPanel.jsx: crypto margin shows "$X (₹Y)" in the margin box and trade-history Margin column, with
  the rate and its source noted; new "USD→INR rate" input (placeholder shows the live rate).
  Chart.jsx: Long/Short message shows ₹ too.
- Tests: crypto/test_margin_crypto.py 21/21. NEEDS: dashboards restart (./stop.sh && ./start.sh).
- Margin box: no 60s timer any more (user request, RAM): loads once per page load and after Save config.

## 2026-10-13 — margin needed per order + margin invested per trade (India + crypto, uncommitted)

- India webviewdataapi: `/api/margin_estimate` (30s cache): per enabled index, the CE (spot+set_otm) and PE
  (spot−set_otm) the strategy would buy next (storetoken.placeorderdetails, nearest expiry), premium from the
  live feed (REST fallback) × lots × lot size → min/max. SELL mode noted as broker margin (not estimated).
  Trade history rows get `margin` = buy × qty (closed rows: qty from P&L / (exit − buy); shorts: none).
- Crypto webviewdataapi: `/api/margin_estimate`: futures = mark × futures_qty × contract size / leverage;
  options = ATM call/put premium × 5 × contract size → min/max. New display-only setting `futures_leverage`
  (1–200, blank = 200 DeltaEx default). Trade rows: `margin` for open positions (closed rows keep no qty).
  Chart Long/Short reply includes the margin.
- server.py: `/api/trading/margin-estimate`, `/api/crypto/trading/margin-estimate` (proxies).
- TradingPanel.jsx: "Margin needed per order (now)" box (both markets, refresh 60s and after Save config,
  hover = contracts); crypto futures "Leverage (x)" input; "Margin" column in trade history.
- Follow-up same day: India "Margin required per order" is now a table with ALL of NIFTY / BANKNIFTY /
  SENSEX (untraded ones greyed): spot, ATM strike (the strategy's nearest-100 pick), CE / PE premium →
  margin, quantity "lots x lot size = qty", min–max; plus a column at the OTM offset when set_otm ≠ 0.
  Both margin routes cache 5s, so a screen refresh shows fresh prices.
- Tests: test_margin_india.py 15/15, crypto/test_margin_crypto.py 14/14 (new); all other suites pass.
- FIXED after the 12:12 restart (box didn't show): (1) India margin_estimate called load_data() but the India
  load_data needs one arg → 500 on every call; now load_data(None), and the test stub takes exactly one arg.
  (2) chetan's crypto dashboard CRASHED at 12:13: importing stetergy inside a request imports
  storecandlestickdata, which runs mpf.plot at import time; macOS kills the process when matplotlib's GUI
  backend opens a window off the main thread. Crypto webviewdataapi now sets matplotlib.use("Agg") first.
  Reproduced (default backend crashes, Agg survives). This also affected the chart Long/Short buttons.
- NEEDS: backend + all dashboards restart (./stop.sh && ./start.sh).

## 2026-10-11 — Crypto: chart RAM leak, 5-min futures suggestion, loss cooldown (uncommitted, crypto only)
From the all-users 1-hour test (~/TradeSmart_AI_Crypto_AllUsers_Test_Report.txt):
- `stetergy.py`: removed the per-scan `storecandlestickdata.createchart` (an mplfinance image per coin
  per timeframe every scan, read by nothing; leaked ~215 MB/hour per bot, swap full). `sendimgdata`
  (order image) now creates `static/` (missing in account dirs) and closes figures.
- `stetergy.py`: `loss_cooldown_left` / `LOSS_COOLDOWN_MIN = 10`: no new futures entry on a coin for
  10 min after its last trade closed at a loss (counted from entry time; the book has no exit time).
- `analyst.py`: `suggest_futures(a, atr5)` = 2 x 5-minute ATR (was 1-min ATR x 3 -> BTC stop $9.7,
  hit in seconds). India suggestions unchanged. Self-test ok; test_crypto_futures.py 34/34.
Needs: `./start.sh` (analysts) + Admin -> restart all crypto bots.

## 2026-10-11 — Crypto entry rules sized by ATR + Delta candles (uncommitted, crypto only; India untouched)
From the 1-hour live test (~/TradeSmart_AI_Crypto_Bot_Test_Report.txt): 0 orders, and BTC/gold could never enter.
`SmartApi/crypto/stetergy.py`:
- Candles: `delta_candles()` (cdn.india.deltaex.org, real volume) first, TradingView fallback; no data -> that coin
  is skipped for the scan (a None from tv.get_hist crashed the whole scan ~25x/hour).
- Room to next level = `room_atr` x 5m ATR (default 2); level gap = 0.5 x ATR of each timeframe (ETH found 0
  levels with 20). Old fixed COIN_TUNING values are only the fallback when ATR isn't available.
- EMA touch = within `touch_atr` x ATR (default 0.5), was 1% of price (true on every scan).
- Tight range threshold 1% -> 0.5% (`TIGHT_RANGE_PCT`). Candle colour from the last closed candle.
- Trend filter `trend_filter`: strict (Trending) / relaxed (Trending or Mixed, default) / off.
- `checkclosenear_price`: float levels (int() cut gold/ETH), no level above = unlimited room (was negative).
  SELL-mode futures short/long check room in the trade's direction.
Dashboard: Room (x ATR), EMA touch (x ATR), Trend filter in the crypto Trading panel; validated in
crypto `webviewdataapi.py`. Tests: test_crypto_futures.py 33/33.
Needs: `./start.sh` (dashboards) + Admin restart of the crypto strategy/exit bots (they had stopped at 11:18
with no error, swap 4.4/5.1 GB).

## 2026-10-09 — Admin: restart / stop all CRYPTO strategy + exit bots (uncommitted)

- server.py: `/api/admin/bots/restart-all` and `/stop-all` take `?market=india` (default, unchanged) or
  `crypto` (crypto_strategy + crypto_exit = stetergy.py / stetergy_exit.py). `_bulk_accounts()`: crypto only
  for users with a crypto_port, each account folder once (the shared root fallback would otherwise restart
  chetan's crypto bots once per user without a crypto account). Crypto spacing 2s.
- Admin.jsx: yellow "Restart all crypto strategy + exit bots" and outlined "Stop all crypto bots" next to
  the India buttons; same confirm + per-user 🟢/🔴 result.
- Test: test_restart_all.py 11/11 (India unchanged + crypto). vite build ok. NEEDS: backend restart.

## 2026-10-09 — stop.sh / start.sh now really stop the backend + analysts (uncommitted)

- Why orphans piled up (6 server.py from Oct 5–9): the backend often survives SIGTERM (closes its port,
  the AngelOne tick thread keeps the process alive); stop.sh only sent SIGTERM to .runpids and forgot them;
  start.sh's `pkill -f "$(pwd)/server.py"` never matched the relative "python server.py"; stop.sh
  never stopped the analysts.
- New `project_procs.sh` (sourced by both): `project_pids` finds this project's server.py / analyst.py by
  working folder; `stop_pids` = SIGTERM, then SIGKILL after 5s.
- stop.sh stops every backend + analyst (+ .runpids frontend/tunnel, dashboards by port as before) and
  prints what's STILL RUNNING, or "stopped" only when nothing is. start.sh's orphan sweep uses it too.
  Strategy/exit bots still stopped from the Admin panel, unchanged.
- Verified: ran stop.sh with 6 orphan backends + 2 analysts running → nothing from the project left.
- Same day: closed kamal #158 / testuser #314 (SENSEX 72400CE) at live 629.05 (bots were stopped).
  Backup ~/tradingview-backups/2026-10-09-pre-close-open/.

## 2026-10-11 — Crypto strategy signals on 5-minute candles (uncommitted)

- stetergy.stetergy(): signal candles = SIGNAL_INTERVAL (5m) instead of 1m (TradingView 1m not reliably
  available; bots also log "error while signin" -> anonymous feed). timeframe_map (levels) = 5m, 15m (1m dropped);
  closehigh/low = last closed 5m candle (was 1m resampled to 5m). Live dry run: BTC/ETH/XAUT 300 bars 5m apart.
  Tests 30/30 + 11/11. Found: ETH gets 0 levels (level gap 20 too wide for ETH) -> calls never pass the room
  check, puts always do (nearest support = 0). Pre-existing, not changed.
- NEEDS: restart crypto strategy bots.

## 2026-10-11 — Analyst: gold, futures suggestions, alerts on crypto running orders (uncommitted)

- analyst.py crypto market: + XAUT (candles from Delta, fetch_delta/fetch_crypto; Binance has no XAUT).
  market_state now has "suggest_futures" per coin (USD, 3x 1-min ATR, x2/x1/x1.5 by trend) besides "suggest"
  (option pts, unchanged). Running-order checks fixed for crypto: storeorder 'Hold' matched (lower(); same
  for india's 'hold'), crypto shorts checked (lotsize != 0, crypto only; P&L sign flipped, direction flipped).
  India query/rules unchanged. --selftest ok (+gold, suggest_futures, short-future target alert).
- server.py /api/alerts: XAUT in the crypto symbol list. TradingPanel: gold IndexStatus; per-coin rows show
  "Suggested now ... Use" (options or futures by Trade in).
- NEEDS: restart the CRYPTO analyst process (analyst.py --market crypto) + backend. India analyst can stay.

## 2026-10-11 — Crypto: separate target/stoploss for BTC and ETH (uncommitted; India untouched)

- New SmartApi/crypto/coin_points.py (crypto's index_points.py): auto_trade_crypto.json "coin_points"
  {"BTC": {target, loss, futures_target, futures_loss}, "ETH": {...}}. Blank = the global points
  (options: target_points/loss_points; futures: futures_*_points, then target_points/loss_points).
- stetergy.exitstetergy (long + short) and enter_future's alert use coin_points.points_for. Read on every
  exit check like before, so a change also applies to open positions (India stamps at entry instead).
- crypto/webviewdataapi.py saves coin_points (cleaned). TradingPanel.jsx: crypto-only "Per-coin target /
  stoploss" rows, showing the active Trade-in mode's fields. India files/blocks not touched (git: only crypto/).
- Tests: coin_points 7/7, test_crypto_futures 27/27 (+1 per-coin test; harness now loads coin_points),
  test_crypto_manual_entry 11/11, india index_points 5/5. vite build ok.
- Gold: XAUTUSD perpetual added (futures only; gold options don't expire daily). crpto + FUTURES +
  contract value 0.001; off by default (OFF_BY_DEFAULT) until ticked "Trade Gold" in the Crypto Trading panel;
  skipped in options mode (OPTIONS_COINS). Room-to-move and level-merge rules per coin (COIN_TUNING):
  BTC/ETH unchanged 300/20, gold 15/1 (BTC's scaled by price; tune after paper trades). extractsymbol is
  now symbol[:-3] (same for BTC/ETH). Candles: TradingView CRYPTO:XAUTUSD (checked live). coin_points has XAUT.
  Tests: test_crypto_futures 30/30 (+3 gold).
- Gold chart: View chart on an XAUTUSD position opens DELTA:XAUTUSD (Delta's own candles; server.py
  DELTA_PERPETUALS, crypto_live_feed SYMBOL_MAP, Chart.jsx perpetual map). Landing page + chatbot facts mention gold.
  Not done: chart Long/Short buttons and manual entry for gold (enter_order is BTC/ETH only).
- NEEDS: restart each crypto user's dashboard + crypto strategy + crypto exit bots.

## 2026-10-08 — Website "Create account" (pending approval) + users add their own broker keys (uncommitted)

- Signup: `POST /api/auth/signup` -> new `signups` table in users.db (auth.py), NOT `users`, so bots/
  restart-all/smoke test/analyst never see a pending account. Username ^[a-z0-9_]{3,20}$ (it becomes a
  folder name), password 8-128, max 20 pending. Login of a pending user -> 403 "waiting for approval".
- Admin -> "Waiting for approval": Approve (`POST /api/admin/signups/{u}/approve`) moves the row into
  users, writes a paper document.py + INDIA_DEFAULT_CONFIG, starts dashboard + AI bots (~400MB per user;
  check memory first). Reject = `DELETE /api/admin/signups/{u}`.
- "Broker Account" tab (src/BrokerAccount.jsx): `GET /api/account/broker` (secrets never returned, key
  masked), `PUT /api/account/broker/india|crypto` -> reuses admin_update_credentials / admin_update_crypto_
  credentials; Telegram kept; a running strategy is restarted to pick up keys. withmoney stays off.
- Landing page: "Create account" -> /?signup (Login.jsx opens in signup mode). Chatbot prompt knows the flow.
- Tests: test_signup.py (new), test_restart_all 7/7, test_product_chat pass. vite build ok.
- NEEDS: backend restart (./start.sh) — until then the signup form gets "Not Found".

## 2026-10-08 — TradeSmart AI landing page + public product chatbot (uncommitted)

- public/landing.html (user's design, moved from repo root): served at https://app.tradesmartai.in/landing.html.
  Monthly plans/checkout form removed -> pay-per-use wallet (top-ups 50/200/500+25/1000+100; auto order
  1 paper/5 live, auto exit 1/3, AI 2/msg). Features/FAQ rewritten to what actually exists. No WhatsApp/
  email/contact. Prices are display-only: no wallet/deduction exists yet in the backend or bots.
- Chat widget on the page -> `POST /api/public/product-chat` (ai_chat.py, no auth): haiku, no tools
  (`claude_code(..., tools="")`), short PRODUCT_SYSTEM prompt, last 4 msgs x 300 chars, answer capped 600
  chars. Limits via _count(): 10/IP/day (CF-Connecting-IP) + 300/day total, refunded on failure.
  Prices live in PRODUCT_SYSTEM *and* landing.html — change both together.
- Landing chat has its own process slot (`_public_slots`, 1) separate from the dashboard AI's 2 `_slots`.
- Test: test_product_chat.py (stubbed Claude) passes. Real haiku call: ~3s, ~200 chars, declines market questions.
- NEEDS: backend restart for the new route (until then the chat shows "unavailable").

## 2026-10-07 — India: paper positions squared off at 15:10 (uncommitted, pythonProject)

- store_exit.py exitstetergy / exitstetergysell: `elif live_trade.eod_due()` after the live block, so PAPER
  positions (longs, and shorts with their hedge) also exit at 15:10 with "Exit by EOD square-off". Live
  unchanged (intraday live squared off; adopted CARRYFORWARD kept). A target/stoploss hit at the same
  check keeps its own reason.
- Why: paper positions were carried overnight; 3 NIFTY06OCT positions (paras #304, pulkit #45, vijay #47)
  got stuck after expiry (no price → no exit, ~1,000 failed checks/hour). Those 3 still need closing by hand.
- Entry cutoff: storesupportzone.storesupportlevel skips checkema_levels (all entries) from 15:00
  (ENTRY_CUTOFF); exitwithrsialert (open-position management) still runs. test_entry_cutoff.py 4/4.
- Deleted the 3 stuck NIFTY06OCT2622700CE positions (paras #304, pulkit #45, vijay #47) + their storeorder
  entries. Backup: ~/tradingview-backups/2026-10-07-pre-delete-expired/.
- Tests: test_index_points_flow.py 20/20 (paper long + short EOD), all suites pass, also with the clock at 15:20.
- NEEDS: Admin → "Restart all strategy + exit bots" (both the strategy and the exit bot changed).

## 2026-10-06 — crypto chart order buttons + crypto daily stoploss limit display (uncommitted; India untouched)

- Crypto chart: "Long BTC / Short BTC" (futures) or "Buy BTC Call / Buy BTC Put" (options), chosen by the
  saved "Trade in", for BTC/ETH charts. Confirm box says paper or REAL money. Chart.jsx crypto-only block
  (`market === 'crypto'`); India's Buy CE/PE/Exit block unchanged.
- `POST /api/crypto/trading/enter-order` (server.py) → crypto/webviewdataapi.py `/api/enter_order`: reuses
  stetergy's helpers (get_future, futures_qty, getproduct) and placeOrder.place_order. Futures: perpetual,
  futures_qty contracts, long=buy/short=sell. Options: buy the ATM call/put, 5 contracts like the bot. One
  open position per coin (409 otherwise). Records in cryptoorderbook, so the crypto exit bot manages it.
- Crypto Trading panel: "Stop loss" relabelled "Daily stoploss limit" (crypto only) + "used today: N / limit"
  (red with "limit reached" when hit), from the dashboard's new `today` (todayorderdata).
  India's "Stop loss" field is the same daily limit (storesupportzone: stoplossOrder < stop_loss), unchanged.
- Tests: crypto/test_crypto_manual_entry.py 11/11 (new), test_crypto_futures 26/26, test_all_trading 40/40.
- Chart.jsx: crypto chart shows the "Pending order" box + entry/target/stoploss lines only for an OPEN
  position (no fallback to the last closed order; that showed an old BTCUSD box on every BTC chart).
  India keeps its fallback.
- NEEDS: restart the backend + chetan's crypto dashboard (webviewdataapi on 4101) and any crypto user's dashboard.

## 2026-10-05 — Admin: one button restarts every user's strategy + exit bot (uncommitted)

- `POST /api/admin/bots/restart-all` (server.py, require_admin): for every user with auto_trade.json,
  restarts storesupportzone then store_exit with the existing kill-tracked-PID-then-start steps (no
  duplicates). Real accounts are spaced 8s apart (AngelOne login limit), demo 2s. ~1 min for 7 users.
  India only (crypto bots aren't included).
- Admin.jsx: "Restart all strategy + exit bots" button next to the Users heading, with a confirm and a
  per-user 🟢/🔴 result.
- Also `POST /api/admin/bots/stop-all` + red "Stop all strategy + exit bots" button (confirm warns that
  open positions aren't watched while stopped). Reports any bot still alive after the stop.
- Test: test_restart_all.py 7/7. vite build ok. NEEDS: backend restart (the frontend reloads by itself).

---

## 2026-10-05 — exit bot: live price only, no candle call (uncommitted, pythonProject)

- store_exit.getstoreetoken no longer fetches candles (removed get_historical_data and the
  live_candle_client import). It calls exitstetergy([], [], item) / exitstetergysell([], [], item, hedge),
  the same path that already ran whenever a candle call failed. Exits decide on get_ltp_data only
  (demo: websocket tick < 20s, else /api/ltp REST; live: own ltpData).
- Lost: only log lines (the candle dump and "sell signal" print). No exit logic used the candles.
- Expected: the shared account's candle refusals (3.3% at 15:00–15:30) drop sharply, since the exit
  bot was the biggest candle caller.
- Tests: test_exit_no_candles.py 5/5 (new), all other suites pass.
- NEEDS: store_exit restart for every account (after the backend restart for /api/ltp).

---

## 2026-10-05 — exit bot never decides on a stale price (uncommitted, both repos)

- The exit decision uses only LTP. Demo accounts get it from the backend's shared websocket feed
  (one AngelOne subscription per contract, ticks pushed to every user's bot), but
  `live_ltp_client.get_ltp()` returned the LAST tick forever if the feed stalled.
- `get_ltp(..., max_age=None)`: optional age limit (default unchanged for the entry bot / AI service).
  `get_rest_ltp()` calls the new backend `/api/ltp` (ltpData on the shared session, 2s cache per token).
- `store_exit.get_ltp_data` (demo): websocket tick if younger than `LTP_MAX_AGE` = 20s, else REST
  price, else raise (that position is skipped until the next 5s tick, and logged). Live accounts unchanged
  (own ltpData every check).
- Tests: test_exit_ltp.py 8/8, test_rest_ltp.py 4/4 (new), all other suites pass.
- NEEDS: backend restart (for /api/ltp), then store_exit restart for every account.

---

## 2026-10-05 — candle load: exit-bot cache, one fetch per contract, own login for live users (uncommitted)

- store_exit keeps fetching candles every 5s tick (user decision: no exit-bot candle cache).
- server.py /api/historical-candle: cache key (exch, token, interval), holding the WIDEST window asked for
  (within 2 days), and each caller gets its slice. Entry (yesterday 09:15) + exit (today 09:15) = one AngelOne call.
- live_candle_client: accounts/<user>/ with its own login (obj) fetches with its own AngelOne account first
  (separate limit), throttled across that account's processes via `.candle_rate.lock` (0.4s gap), with the
  shared backend as fallback. chetan (root = the shared account) and demo accounts are unchanged: backend first.
- Not done (on purpose): serving old candles + live price on a refusal. The backend has no live price for
  most option tokens without another call, and a stale last bar could trigger an entry on old data.
  Revisit if refusals stay high after this.
- Tests: test_candle_sources.py 11/11 (new), test_candle_cache.py 5/5 (checks 3–4 rewritten for the new
  cache), all other suites pass.
- NEEDS: backend restart, plus storesupportzone + store_exit restart for every account. Then measure 1 h.

---

## 2026-10-05 11:52–13:54 — 2 h paper test of per-index points (report: ~/Desktop/trading_test_report_2026-10-05.md)

- Config set directly in all 7 auto_trade.json at ~11:40: index_points NIFTY 17/17, BANKNIFTY 86/57, SENSEX
  44/44; stop_loss (daily stoploss limit) 50. Backup: ~/tradingview-backups/2026-10-05-pre-index-points/.
- 56 orders: all 47 exits at the index's points with the right reason, P&L arithmetic correct, closed P&L
  +₹43,002 (morning: −₹12,137). Median hold 475s (morning ~60s). No duplicates or crashes. Candle 502s 6.2–6.7%.
- Bug found and fixed: store_exit wrote the GLOBAL points onto an order when it exited (display only, the
  exit decision was right). Now uses points_for. test_index_points_flow.py 14/14. NEEDS store_exit restart.
- Still to do: restart the India analyst (suggestions), rate-limit throttle/stagger, commit.

---

## 2026-10-05 — per-index target/stoploss + suggested points (uncommitted, both repos)

- `SmartApi/index_points.py`: `points_for(cfg, symbol)` gives (loss, target) from
  auto_trade.json `index_points[NIFTY|BANKNIFTY|SENSEX]`, with blank falling back to global
  target_points/loss_points. `clean()` filters what the dashboard may save. Self-check: run the file.
- Used at entry (storesupportzone placeemabuyorder + live hedged short, webviewdataapi live_entry +
  adopt) and on store_exit's first 'hold' write (covers AI/manual entries). The exit already uses each
  order's own storeorder points, so open positions keep the points they entered with.
- webviewdataapi `/api/dashboard/config` saves `index_points` when sent.
- `analyst.py suggest_points()`: stoploss = max(5, round(0.5 × 1-min ATR × 3)); target = 2× (trending),
  1× (sideways), 1.5× (mixed). Goes in `{market}_market_state.json` → `/api/market-state` → Trading
  panel: "Suggested now: target X / stoploss Y [Use]" beside each index's inputs (hover shows why).
- Tests: test_all_trading 40/40, test_live_trade 31/31 (loader gets index_points), paper 3/3,
  sl_cooldown 12/12, analyst --selftest ok, vite build ok.
- NEEDS: restart every india dashboard (webviewdataapi, otherwise index_points is silently not saved),
  the strategy + exit bots (Admin → Restart), and the India analyst (Alerts tab → Restart).

---

## 2026-10-05 — exit reasons, stoploss cooldown, chart folder (pythonProject, data_cache, uncommitted)

- `store_exit.py`: new `exit_note()` used by every exit message. It says the real reason:
  "Exit by Target hit (+10 pts)", "Stoploss hit (-10 pts)", "EOD square-off", "exit requested",
  "broker (...)", "live short cover (...)". It used to always say "Exit by EMA". "Profit/Loss" now
  appears once, rounded to 2 decimals, still in the format the dashboard parsers read.
- `storesupportzone.py`: `sl_cooldown_reason()` runs in ce_format/pe_format before the AI check.
  After a losing exit on the same index + side (CE/PE), no new buy for `sl_cooldown_minutes`
  (auto_trade.json, default 5). Exception (strong confirmation): the same option trades back above
  the stopped trade's buy price. A skip is printed in the bot log, with no Telegram alert. Covers the
  buy paths only, not option selling.
- `storesupportzone.py`: `os.makedirs("static")` at startup, so demo accounts can save the chart and
  their entry alert is sent.
- Tests: test_sl_cooldown.py 12/12 (replays the Oct 5 whipsaw), test_all_trading 40/40, test_live_trade
  31/31, test_paper_unchanged 3/3.
- NEEDS: Admin → Restart storesupportzone + store_exit for each account to load it.

---

## 2026-10-04 — candle rate limit: stop the re-login cascade (branch data_cache, uncommitted)

- Oct 1 backend.log (after the shared-fetch commit dbed7b5): 894 of 4746 /api/historical-candle
  requests got a 502, and 2276 new SmartConnect sessions were created in one day. Cause: on ANY
  exception, `live_feed.get_historical_candles` logged in again and retried right away, so each
  rate-limit error cost an extra login plus a retry, which kept the account over the limit. On a 502,
  chetan's bots then called getCandleData directly on the same AngelOne account (bot logs: 55
  "exceeding access rate" errors, 12:10–13:24).
- Fix: on a rate-limit error or timeout, every caller backs off 1s and it retries (3 tries total).
  It logs in again only on other errors. `live_candle_client`: a 502 from the backend means no
  own-session fallback (same account); the fallback is used only when the backend is unreachable.
  The 502 body (the AngelOne reason) is now printed in the bot log.
- Tests: test_candle_cache.py 5/5; client fallback checked with mocks.
- NEEDS: backend restart + chetan's storesupportzone/store_exit (Admin → Restart). Then grep
  backend.log for "in pool" (should be only a handful a day) and the bot logs for "exceeding".
- RESULT 2026-10-05 09:39–10:40 (paper): candle 502s 6.9% (was 18.8%), backend logins 2 (was 2,276/day).
  Still rate-limited, so something else on chetan's key uses the limit. Full report:
  `~/tradingview-analysis/live_test_report_2026-10-05.md` (also: demo accounts never send the entry alert
  because `static/chart.png` is missing; vijay and all crypto strategy bots are not running).
- PLAN (done): live test Mon 2026-10-05 in market hours, 30–60 min of normal traffic. A stress test on
  chetan's real account was declined (load script left in that session's scratchpad, not needed).

---

## 2026-09-29 — AI Chat tab + all AI on Claude Code (no OpenAI, no API key)

- New tab **AI Chat** (`src/AiChatTab.jsx`, wired in `src/App.jsx` TABS/renderView) —
  Claude/ChatGPT-style chat: news (web search), chart explanation, levels, patterns,
  strategies, India + crypto. Attach/paste a chart screenshot. History in localStorage.
- Backend `ai_chat.py` (imported in server.py as `claude_ai`): every AI call runs the local
  **Claude Code CLI** headless (`claude -p`, stream-json, owner's claude.ai Pro login) in an empty
  temp dir with ONLY WebSearch/WebFetch, no user settings/hooks/MCP — no Bash/Read, so web content
  can't reach files/broker keys. Max 2 at once (Semaphore), 240s timeout, process killed if the
  browser leaves.
  - `POST /api/ai/claude-chat` streams NDJSON (`text`/`status`/`plan`/`error`/`done`). Candles
    (5m×120 + D×60 from our /api/ohlcv) for symbols named in the question (EXCHANGE:SYM, nifty,
    bank nifty, sensex, btc, eth) or else the open charts go into the prompt. Claude ends with a
    ```plan JSON block → held back from the text, sent as a plan card.
  - Chart panel assistant switched from OpenAI to Claude Code: `/api/ai/chat` (explicit "place
    order on X" → Claude answers `ORDER {...}` → same ai-enter-option-order as before, now also
    passes the user correctly) and `/api/ai/analyze` (JSON levels). OPENAI_API_KEY no longer used.
- Plan card: "Add levels to chart" writes `chartDrawings` (sr + ai-trade) and opens the chart;
  "Place order…" only for India index option buy_ce/buy_pe → /api/trading/ai-enter-option-order
  after a confirm(). Claude never places orders from the AI Chat tab.
- Verified live (before backend restart, run in-process): NIFTY levels question 43s with real
  candles + plan card; /api/ai/analyze 200 JSON; /api/ai/chat 200.
- Test: `.venv/bin/python test_ai_chat.py` (offline, Claude Code stubbed).
- Caveat: runs on the owner's Pro subscription (shared usage limits with his own Claude Code use;
  a subscription is for personal use — for other users on the dashboard, an API key is the proper route).
- Later same day: AI Chat tab uses `--model sonnet` (11s vs 43s answers); chart panel keeps the
  default model. All users can chat; non-admins get 5 AI questions per IST day (chat tab + chart
  panel share the count), admins unlimited. Counts in `ai_usage.json` (gitignored, resets daily);
  failed answers are refunded. 429 when over; tab shows "N of 5 left today" (`GET /api/ai/quota`).
  Limit = `DAILY_LIMIT` in ai_chat.py.
- Voice in AI Chat (frontend only, `src/AiChatTab.jsx`): 🎤 = browser Web Speech API speech-to-text
  (Chrome/Edge/Safari; hidden on Firefox; needs https or localhost), auto-sends when you stop talking;
  "Read answers aloud" = speechSynthesis, sentence by sentence; English (India) / Hindi. Free, no library.
  Voice picker: most natural browser voice auto-picked (Natural/Neural > Premium/Enhanced > Google >
  rest; ★ in list), sample plays on change, choice remembered. This Mac only has basic Rishi/Lekha.
- Human voice (same in every browser): `tts.py` router — Kokoro-82M (Apache-2.0) via kokoro-onnx 0.6.1
  in .venv, local CPU, free. Model files in `models/` (gitignored): kokoro-v1.0.onnx + voices-v1.0.bin
  from github.com/thewh1teagle/kokoro-onnx releases model-files-v1.0 (int8 file was 2.5x slower on this
  i7-8850H, deleted). `GET /api/ai/voices`, `POST /api/ai/tts {text, voice}` → WAV (≤600 chars).
  10 voices (US/UK English, Hindi); Devanagari text read with Hindi phonemes. Loaded on first use
  (~600MB in the backend), one synthesis at a time; ~2x real time. Frontend asks sentence groups and
  plays one while fetching the next; falls back to browser speechSynthesis if the backend can't.
  Self-check: `.venv/bin/python tts.py`.
- NEEDS: backend restart to load it.

---

## 2026-09-26 — crypto futures mode (crypto only; India untouched)

- Crypto Trading panel "Trade in: Options / Futures" + futures contracts / target $ / stoploss $.
  Same strategy; bullish → BUY perpetual (BTCUSD/ETHUSD), bearish → SELL. USD P&L with contract
  value. Commits: pythonProject cceb40a, tradingview-clone 0e87a22 (+ notes) on live_changes.
- Fixed along the way (crypto): short exits used 'sell' (now reduce-only BUY); dashboard manual
  exit BUY wasn't reduce-only; product_id sent as text from sqlite; invalid side crashed; the
  Buy/Sell dropdown showed BUY but saved null → chetan's crypto buy_or_sell is None → the crypto
  strategy has NEVER entered since. Saving the crypto config once fixes it.
- Crypto dashboard follows the saved Trade in: trades/open orders/totals only for that instrument;
  other instrument's open positions listed read-only (hidden_open), still managed by the exit bot.
- 2026-09-28: crypto Buy/Sell gets BOTH. Futures: BUY = longs only, SELL = shorts only, BOTH = long+short
  (futures+BUY used to trade both directions). Options unchanged. 19/19 crypto checks.
- 2026-09-28 09:30 BTCUSD futures SHORT id 730 @83241 (paper) not on the dashboard: crypto exit bot
  crashed every tick on float(None) — option target/loss_points were None (wiped by a dashboard save
  2026-09-26 12:30) and were read before the futures points. Position unmanaged until the exit bot is
  restarted with the fix. Fixed: futures use own points, safe reads, one alert + skip if no points;
  dashboard keeps option points and refuses configs without target+stop for the active mode. 22/22.
- Crypto View chart (like India): futures open DELTA:BTCUSD/ETHUSD (DeltaEx candles/ticker/live);
  entry/target/stoploss drawn by signed qty (short: target below); status lower-cased. 23/23.
- Crypto settings wiped to {'profit'} (Sat 12:29, today 09:18, 10:22): dashboard saved the whole file on
  every page load, non-atomically; a racing read returned {} and was saved back. Fixed (commit a1f269b):
  atomic saves, no save on page load, unreadable file never overwritten. Settings restored 10:3x from
  the dashboard log's last full save (09:54:44) + option points 200/10. NEEDS crypto dashboard restart
  — the old one (running since Sat) can still wipe until then. 25/25 crypto checks.
- Frontend: futures View chart opens BINANCE:BTCUSDT/ETHUSDT (user's choice); P&L shown with cents
  (src/pnl.js fmtPnl; was rounded to 0); Trading panel refreshes itself on tab/window return and on any
  chart change (India + crypto), plus every 10s for open crypto positions once the new crypto dashboard runs.
- Crypto manual Exit (chart/panel) failed 'SQLite objects created in a thread...': crete_update_table used an
  import-time connection from Flask request threads. Fixed: connection per call. 26/26 crypto checks.
- Tests: SmartApi/crypto/test_crypto_futures.py 26/26; India test_all_trading 40/40 (unchanged).
- NEEDS: restart crypto dashboard (4101), crypto stetergy/stetergy_exit for each crypto account
  (Admin → Restart), crypto analyst; hard-refresh. Set leverage for BTCUSD/ETHUSD in the DeltaEx
  app before live (default 200×). Set futures target/stoploss $ (blank falls back to option
  points 200/10 — a $10 BTC stop would hit almost immediately).

---

## 2026-09-25 — first live trades, AngelOne rate limits

- User went live on chetan (withmoney ON, auto_place_order ON, set_otm 1000, lotsize 1):
  10:47 BUY 65 NIFTY29SEP2622100PE @3.40 → 10:49 SELL @3.35 (closed correctly);
  10:50 BUY 65 @3.40 (open at 10:51). No broker SL was placed: loss_points 10 > premium
  3.40 (trigger < 0) — for cheap far-OTM options set stoploss points below the premium.
- Chart Exit failed: "Access denied because of exceeding access rate" — the exit route's
  ltpData (P&L text only) was rate-limited before any order was sent.
- AngelOne SmartAPI limits (per account/API key, shared by ALL processes): login 1/s,
  getOrderBook 1/s, getPosition 1/s, getRMS 2/s, ltpData 10/s (500/min), getCandleData 3/s
  (180/min), place/modify/cancel 20/s (500/min). Source: SmartAPI forum topic 4387.
- Fixes on `live_changes` (commits 2a9fcd8, b6fa885 pythonProject; a6538d5 tradingview-clone):
  live_trade.call() retries "exceeding access rate" (1/2/3s — AngelOne refuses before
  processing, no double order); exit LTP falls back to the live feed; `broker_read()` =
  one cache file per method per account dir + lock → at most 1 real orderBook/position call
  per 1.05s across bots/dashboard/tabs (decision reads fresh=True: only data fetched after
  the call began); dashboard order-book route reports errors instead of an empty book;
  Trading panel / Order Book poll every 15s and not while hidden. test_all_trading 37/37.
- Manage manual positions (commits on live_changes): Trading panel broker table → "Manage"
  on an open LONG index option placed in the AngelOne app → `webviewdataapi.adopt_position`
  records it live with broker qty/avg/product type, places the broker SL, creates storeorder
  → store_exit manages it (target/SL, 15:10 square-off only if INTRADAY), Exit button, chart
  box, alerts. Manual shorts refused. live_trade now stores `product` per position and uses
  it for SL/exit orders and net-qty checks. test_all_trading 38/38.
- 11:21 trade NIFTY29SEP2623100CE: bought 65 @129.85, broker SL @119.85 placed OK; user's
  Exit at 11:24:51-11:25:15 failed: dashboard session (fresh at 11:08) already 'Invalid Token'
  AB1007 on cancelOrder/placeOrder — SmartConnect.placeOrder returns None on that, so no
  re-login happened; failed-exit path dropped the SL id; the original broker SL (never
  cancelled) sold 65 @119.85 at 11:25:33 (−₹650). Fixed (commit on live_changes): order calls
  via placeOrderFullResponse + checked cancel/modify with re-login, loud alert on failed SL,
  keep a live SL on failed exit, record real fill price for unrecognised closes. 40/40 tests.
  STILL UNKNOWN: why AngelOne sessions die ~15 min after login (strategy's getRMS also
  Invalid Token 11:21:36). Online sources only say AB1007 = expired session (normally lasts
  till midnight). Self-healing re-login covers it; root cause open.
- Strategy strike selection fixed (commit on live_changes): OTM offset was only used on a
  sell_signal (CE+PE from one strike); buy_signal/EMA-support entries bought ATM (why 11:21
  bought 23100CE with set_otm 1000). Now CE = spot+offset, PE = spot−offset for every entry,
  buy or sell mode; sell-side hedge 1000 beyond the sold strike. Affects ALL accounts' auto
  entries (offset 0 = ATM unchanged). chetan's set_otm is 1000 → ₹1-3 far-OTM options.
- Dashboard (4100) getRMS "Invalid Token" since 10:26 while positions worked — NOT caused
  by other logins or generateToken (tested). Unexplained; restart the dashboard and recheck.
- NEEDS RESTART to take effect: chetan's dashboard + order service (4100/4104) and
  storesupportzone/store_exit (Admin → Restart). Live positions stay tracked (live_orders).
- Ideas not built: switch non-live chart /api/quote polling to the tick feed, server-side
  chart-history cache, exit bot candles once a minute, separate API key for charts.

---

## 2026-09-24 17:30 — switched both repos to `live_changes`

- Backup of every account's database.db / auto_trade*.json / failed_orders.json + users.db:
  `~/tradingview-backups/2026-09-24-pre-live_changes/` (verified identical after the switch).
- `multiusers` got checkpoint commits (pythonProject 418a860, tradingview-clone 78f5c60) =
  complete ROLLBACK point. Worktrees `~/live_changes/*` removed; both main folders are now
  on `live_changes` (checked out, NOT merged into multiusers).
- Checks on the switched code: test_all_trading.py 35/35, frontend build OK,
  test_full_project.py 33 pass / 20 fail (only strategy bots not running), live_preflight.py
  READY (chetan: login/profile/funds/positions/order book OK; public IP 103.87.51.26 —
  user must confirm it matches the SmartAPI console; available cash ₹9,917 → enough for a
  1-lot buy, NOT for a hedged sell (~₹40-50k margin, the funds guard will block it)).
- Open paper positions on demo accounts left as-is (testuser india 1 = stale expired
  NIFTY22SEP2623300CE; pulkit crypto 2; testuser crypto 1) — the new code keeps them paper.
- NEXT (user): restart everything so the new code runs — `./start.sh` (backend/frontend),
  chetan's dashboard + order service, every user's strategy/exit bots via Admin Restart (a
  few at a time, memory), both analysts. Then 1-2 market days on paper, then a supervised
  1-lot live buy (withmoney on, Max daily loss set), then merge live_changes → multiusers.
- ROLLBACK: `git checkout multiusers` in both repos + restart (close any LIVE position in the
  AngelOne app first — multiusers code doesn't know about live positions).

---

## 2026-09-23 → 2026-09-24 (one long session)

### State at the end (checked 2026-09-24 17:17 IST)

- **Two git branches in play, in BOTH repos** (`~/tradingview-clone` and
  `~/PycharmProjects/pythonProject`):
  - `multiusers` — what is checked out and RUNNING. Has uncommitted work from this
    session (see "On multiusers" below). Not committed by Claude.
  - `live_changes` — real-money safety work, **committed, NOT merged, NOT running**.
    Lives in separate git worktrees: `~/live_changes/tradingview-clone` and
    `~/live_changes/pythonProject`. Its first commit carries over the uncommitted
    multiusers code, so `live_changes` = multiusers work + live-money work.
- Running: backend (4001) and chetan's india dashboard (4100) + order service (4104),
  all restarted 14:56 on 24 Sep → they have the multiusers changes below.
- NOT running at 17:17: both analysts (`analyst.py --market india|crypto`; no
  `india_market_state.json` yet), chetan's `storesupportzone` / `store_exit`, crypto bots.
  Other users' strategy bots have been down for days (not caused by this session).
- chetan: `withmoney` OFF (paper), `auto_place_order` OFF, `set_otm` 0.
- Mac memory: swap ~6/7 GB used — processes get killed silently. "Pages free" in vm_stat
  is misleading; use `sysctl vm.swapusage` / `memory_pressure`.

### Still to do (user actions)

1. Restart both analysts (Alerts tab → Restart India / Start Crypto) so
   `~/tradingview-analysis/{india,crypto}_market_state.json` exist — needed for the index
   status badges.
2. Decide on `live_changes`: merge into `multiusers` in both repos, then restart with NO
   open positions, run `SmartApi/live_preflight.py`, then supervised 1-lot live tests
   (one buy, one hedged sell). Until merged, real money has none of the protections below.
3. Change chetan's AngelOne password (old store_exit printed it into
   `logs/SmartApi_store_exit.log`; the print is removed).
4. Stale row: `NIFTY29SEP2623500PE` (exited 23 Sep 14:35, +₹5,785) may still show `hold`
   in auto_trade.json storeorder — Delete it in the Trading panel.

### On `multiusers` (running, uncommitted)

Bots (`~/PycharmProjects/pythonProject/SmartApi/`):
- `angel_login.py` (new): AngelOne login retried 6×10s on "exceeding access rate". Used by
  webviewdataapi, ai_order_service, storesupportzone, store_exit. Root cause of chetan's
  dashboard (port 4100, "Failed to fetch") and store_exit crashing at startup.
- `webviewdataapi.py` + `crypto/webviewdataapi.py`: removed Flask `debug=True` (reloader
  doubled every dashboard process ~200-300MB each, and exposed the Werkzeug debugger).
- `store_exit.py`:
  - storeorderbook keeps an order's own target/SL points while it's on hold (chart edits
    used to be overwritten with the global 10/10 every tick);
  - re-reads storeorder AFTER updating it (stale "0/0" points made every re-entry of a
    symbol exit on its first tick — "my manual order exited immediately");
  - `still_open(id)` re-check before writing, so a manual exit mid-tick isn't overwritten
    back to hold.
- `ai_order_service.py` / `webviewdataapi.py`: chart/AI "Buy CE/PE" uses the dashboard
  OTM offset (CE = spot + offset, PE = spot − offset; 0 = ATM). Strikes still round to 100
  (NIFTY x50 strikes unreachable — known, not changed).
- `webviewdataapi.py`: `/api/positions` (broker positions), `createdAt` on pending orders;
  crypto dashboard also has `createdAt`.

App (`~/tradingview-clone`):
- `live_feed.py`: AngelOne live websocket now detects a dead connection (library's on_close
  crashes on this websocket-client version), reconnects and re-subscribes; a failed
  subscribe no longer leaves a stuck entry. Cause of "Live feed for NSE:NIFTY hasn't
  returned data in 15s" after a network blip at 12:07 on 24 Sep.
- `server.py`: `/api/trading/positions` proxy; `/api/market-state?market=` (any logged-in
  user) = analyst's per-index state + newest market alert today per index.
- `analyst.py`: writes `{market}_market_state.json` each cycle incl. `explain()` reasons
  (trend, efficiency ratio, EMA, 3-min move, day %, strong S/R, outlook, delay).
- Frontend (`src/`):
  - `Chart.jsx`: order box matches the OPEN order (not an old exited one of the same strike
    with another expiry); live/poll candles fold into the right 1m/5m/15m bucket
    (`foldIntoCandle`); countdown uses exchange time from live ticks; draggable/collapsible
    overlay boxes (`FloatPanel`); saved chart state for presets.
  - `App.jsx`: 1/2/4 screens for EVERY tab, per-screen tab dropdown, saved layout presets
    (localStorage `screenPresets`: screens, tabs, chart symbol/interval/live per screen).
  - `orderAlerts.jsx` (new): newest analyst ORDER_* alert on OPEN positions (Trading table
    row highlight + chart order box); index status badge + tooltip reasons next to the
    NIFTY/BANKNIFTY/SENSEX/BTC/ETH checkboxes (ticked or not).
  - `TradingPanel.jsx`: when saved `withmoney` is on (india), tables show broker positions
    and broker order book instead of the bot's DB.

Findings worth remembering:
- Chart history for indices is often 15 min late: AngelOne `getCandleData` returns "Too
  many requests" and `fetch()` falls back to anonymous tvDatafeed (NSE indices delayed
  15 min for non-logged-in TradingView). Bots' signals/exits use AngelOne directly and are
  NOT delayed; only chart history, `/api/quote` and the chart's spot for strike selection
  can be. Proposed (not built): server-side candle cache / build candles from live ticks.
- Scaling to many clients (discussion only): share market data once (one feed, one signal
  engine), per-client only settings + orders. Current per-user processes won't scale
  (~1-1.5 GB per user, shared AngelOne rate limit).

### On `live_changes` (committed, not merged) — real-money safety

Everything is behind `withmoney` or a position recorded as live; paper is unchanged.
**Run every check (paper + live, offline, fake broker):**
`cd ~/live_changes/pythonProject/SmartApi && ~/PycharmProjects/pythonProject/venv/bin/python test_all_trading.py`
(35/35 passed on 2026-09-24; exit code 1 on any failure). Re-run it after ANY change to an order path.
Core: `SmartApi/live_trade.py`. Tests: `SmartApi/test_live_trade.py` (26 checks, fake
AngelOne broker), `SmartApi/test_paper_unchanged.py` (3 checks). Run from `SmartApi/` with
`../venv/bin/python` (the worktree has no venv: use `~/PycharmProjects/pythonProject/venv/bin/python`).

Buy side:
- Position mode fixed at entry (`live_orders` table in database.db): paper positions always
  exit on paper, live ones at the broker — flipping withmoney with a paper position open
  used to send a REAL sell (naked short).
- Fill confirmation (wait for complete/rejected/cancelled, cancel after 15s), record broker
  filled qty + avg price (not LTP). Dashboard's place_order had no check at all.
- STOPLOSS_LIMIT SELL at the broker after each entry, synced to stoploss points.
- Exits sell the broker's net qty, cancel SL first; SL fill / close in app reconciled.
- Guards: kill switch `live_halt` and `live_max_daily_loss` (Trading panel, shown when With
  money is ticked), funds check, one live copy per bot (`.<bot>.live.lock`).
- 15:10 square-off; re-login once on expired session.
Sell side (hedged option selling):
- Entry: broker margin for both legs → BUY hedge, confirm → only then SELL main (qty =
  hedge filled); short not filled → hedge sold back. Pair recorded via `hedge_pos_id`
  (paper still uses "short id − 1"). STOPLOSS_LIMIT BUY at broker for the short.
- Exit: cancel SL → cover net short, confirm → only then sell hedge. Failed cover keeps the
  hedge + new SL; failed hedge sale retried each tick (`status='hedge_open'`).
- Unhedged live selling refused. Sell side still 1 lot, hedge ±1000 index points.
Also: `SmartApi/live_preflight.py` — read-only readiness check (login, funds, public IP vs
registered static IP, loss_points > 0, no open paper positions).

Not covered yet: crypto (DeltaEx) live protection, LIMIT instead of MARKET orders, strike
rounding to 100, shared AngelOne rate limit, running on a VPS.
