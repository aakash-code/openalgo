import { useCallback, useEffect, useInsertionEffect, useMemo, useRef, useState } from 'react'
import { type DayBlock, type SavedSessionRow, simulatorApi } from '@/api/simulator'
import {
  type Action,
  exitLeg,
  fillPrice,
  isStale,
  type Kind,
  minuteLabel,
  quoteAt,
  type SimLeg,
  totals as sumTotals,
} from '@/lib/simulator/replay'
import { showToast } from '@/utils/toast'

export interface Order {
  kind: Kind
  strike: number
  action: Action
}

const newId = () => Math.random().toString(36).slice(2, 10)
const opposite = (a: Action): Action => (a === 'BUY' ? 'SELL' : 'BUY')
const message = (e: unknown, fallback: string) =>
  e instanceof Error && e.message ? e.message : fallback

export function useSimulator() {
  const [days, setDays] = useState<string[]>([])
  const [date, setDate] = useState('')
  const [block, setBlock] = useState<DayBlock | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [minute, setMinute] = useState(0)
  const [expiryIdx, setExpiryIdx] = useState(0)
  const [legs, setLegs] = useState<SimLeg[]>([])
  const [lots, setLots] = useState(1)
  const [slippage, setSlippage] = useState(0.25)
  const [sessions, setSessions] = useState<SavedSessionRow[]>([])
  const [sessionId, setSessionId] = useState<string | null>(null)
  const daySeq = useRef(0)

  const loadDay = useCallback(async (d: string, clock = 0) => {
    const seq = ++daySeq.current
    setLoading(true)
    setError(null)
    try {
      const b = await simulatorApi.day(d)
      if (seq !== daySeq.current) return
      setBlock(b)
      setDate(d)
      setMinute(clock)
      setExpiryIdx(0)
    } catch (e) {
      if (seq === daySeq.current) setError(message(e, 'This day could not be loaded.'))
    } finally {
      if (seq === daySeq.current) setLoading(false)
    }
  }, [])

  const [attempt, setAttempt] = useState(0)
  const retry = useCallback(() => {
    setError(null)
    setAttempt((n) => n + 1)
  }, [])

  // biome-ignore lint/correctness/useExhaustiveDependencies: a retry asks again
  useEffect(() => {
    let live = true
    simulatorApi
      .calendar()
      .then((c) => {
        if (!live) return
        setDays(c.days)
        void loadDay(c.last)
      })
      .catch((e) => live && setError(message(e, 'The simulator history could not be read.')))
    return () => {
      live = false
    }
  }, [loadDay, attempt])

  const changeDate = useCallback(
    (d: string) => {
      if (
        legs.length &&
        !window.confirm('Changing the day clears this practice session. Continue?')
      )
        return
      setLegs([])
      setSessionId(null)
      void loadDay(d)
    },
    [legs.length, loadDay]
  )

  const quoteOf = useCallback(
    (leg: SimLeg, m: number = minute) => {
      const exp = block?.expiries.find((e) => e.code === leg.expiry)
      const j = exp ? exp.strikes.indexOf(leg.strike) : -1
      return exp && j >= 0 ? quoteAt(exp, leg.kind, j, m) : null
    },
    [block, minute]
  )

  const price = useCallback(
    async (fills: { action: Action; price: number; quantity: number }[]) => {
      try {
        return (await simulatorApi.charges(fills)).map((c) => c.total)
      } catch {
        showToast.error('Charges could not be worked out; they are shown as zero for this fill.')
        return fills.map(() => 0)
      }
    },
    []
  )

  const trade = useCallback(
    async (orders: Order[]) => {
      if (!block) return
      const exp = block.expiries[expiryIdx]
      const fills: SimLeg[] = []
      for (const o of orders) {
        const j = exp.strikes.indexOf(o.strike)
        const q = j >= 0 ? quoteAt(exp, o.kind, j, minute) : null
        if (isStale(q, minute) || !q) {
          showToast.error(
            `${o.strike} ${o.kind} has not traded since ${q ? minuteLabel(q.minute) : 'the open'}, so it cannot be filled at ${minuteLabel(minute)}.`
          )
          return
        }
        fills.push({
          id: newId(),
          expiry: exp.code,
          expiryTs: exp.expiry_ts,
          strike: o.strike,
          kind: o.kind,
          action: o.action,
          lots,
          lotSize: exp.lot_size,
          entryPrice: fillPrice(q.price, o.action, slippage),
          entryMinute: minute,
          entryCharges: 0,
        })
      }
      // Buys first, as a hedge goes in before the short.
      fills.sort((a, b) => (a.action === b.action ? 0 : a.action === 'BUY' ? -1 : 1))
      const charges = await price(
        fills.map((f) => ({ action: f.action, price: f.entryPrice, quantity: f.lots * f.lotSize }))
      )
      setLegs((cur) => [...cur, ...fills.map((f, i) => ({ ...f, entryCharges: charges[i] }))])
    },
    [block, expiryIdx, lots, minute, price, slippage]
  )

  const exitMany = useCallback(
    async (targets: { id: string; lots: number }[]) => {
      const plan = targets
        .map((t) => {
          const leg = legs.find((l) => l.id === t.id && l.exitPrice === undefined)
          const q = leg ? quoteOf(leg) : null
          return leg && q
            ? { t, leg, px: fillPrice(q.price, opposite(leg.action), slippage) }
            : null
        })
        .filter((p): p is NonNullable<typeof p> => p !== null)
      if (plan.length < targets.length)
        showToast.error('A leg has no price at this minute and was left open.')
      if (!plan.length) return
      // Shorts are bought back before longs are sold.
      plan.sort((a, b) => (a.leg.action === b.leg.action ? 0 : a.leg.action === 'SELL' ? -1 : 1))
      const charges = await price(
        plan.map((p) => ({
          action: opposite(p.leg.action),
          price: p.px,
          quantity: Math.min(p.t.lots, p.leg.lots) * p.leg.lotSize,
        }))
      )
      setLegs((cur) =>
        plan.reduce(
          (acc, p, i) => exitLeg(acc, p.t.id, p.t.lots, p.px, minute, charges[i], newId()),
          cur
        )
      )
    },
    [legs, minute, price, quoteOf, slippage]
  )

  const exit = useCallback((id: string, n: number) => exitMany([{ id, lots: n }]), [exitMany])
  const exitAll = useCallback(
    () =>
      exitMany(
        legs.filter((l) => l.exitPrice === undefined).map((l) => ({ id: l.id, lots: l.lots }))
      ),
    [exitMany, legs]
  )

  const setEntryPrice = useCallback(
    async (id: string, p: number) => {
      const leg = legs.find((l) => l.id === id)
      if (!leg) return
      const [c] = await price([{ action: leg.action, price: p, quantity: leg.lots * leg.lotSize }])
      setLegs((cur) =>
        cur.map((l) => (l.id === id ? { ...l, entryPrice: p, entryCharges: c, manual: true } : l))
      )
    },
    [legs, price]
  )

  const remove = useCallback((id: string) => setLegs((cur) => cur.filter((l) => l.id !== id)), [])
  const clear = useCallback(() => {
    if (legs.length && !window.confirm('Clear every practice trade of this session?')) return
    setLegs([])
    setSessionId(null)
  }, [legs.length])

  const totals = useMemo(() => sumTotals(legs, (l) => quoteOf(l)?.price ?? null), [legs, quoteOf])

  // Margin is asked for when the open position changes, as on a broker's screen.
  const [margin, setMargin] = useState<number | null>(null)
  const openKey = legs
    .filter((l) => l.exitPrice === undefined)
    .map((l) => `${l.id}:${l.lots}`)
    .join(',')
  const spotRef = useRef(0)
  const legsRef = useRef(legs)
  useInsertionEffect(() => {
    spotRef.current = block?.spot[minute] ?? 0
    legsRef.current = legs
  })
  // biome-ignore lint/correctness/useExhaustiveDependencies: only a change in the open position asks again
  useEffect(() => {
    const open = legsRef.current.filter((l) => l.exitPrice === undefined)
    if (!open.length || !spotRef.current) {
      setMargin(null)
      return
    }
    let live = true
    simulatorApi
      .margin(
        spotRef.current,
        open.map((l) => ({ action: l.action, quantity: l.lots * l.lotSize, price: l.entryPrice }))
      )
      .then((m) => live && setMargin(m.total))
      .catch(() => live && setMargin(null))
    return () => {
      live = false
    }
  }, [openKey])

  const refreshSessions = useCallback(async () => {
    try {
      setSessions(await simulatorApi.sessions())
    } catch (e) {
      showToast.error(message(e, 'Saved sessions could not be read.'))
    }
  }, [])

  const save = useCallback(
    async (name: string) => {
      if (!legs.length) return
      try {
        const r = await simulatorApi.save({
          id: sessionId ?? undefined,
          name,
          date,
          clock: minute,
          settings: { slippage, lots },
          legs,
          pnl: totals.net,
        })
        setSessionId(r.id)
        showToast.success(`Saved as "${r.name}".`)
        void refreshSessions()
      } catch (e) {
        showToast.error(message(e, 'The session could not be saved.'))
      }
    },
    [date, legs, lots, minute, refreshSessions, sessionId, slippage, totals.net]
  )

  const open = useCallback(
    async (id: string) => {
      if (
        legs.length &&
        id !== sessionId &&
        !window.confirm('Opening a saved session replaces the trades on screen. Continue?')
      )
        return
      try {
        const s = await simulatorApi.load<SimLeg>(id)
        await loadDay(s.date, s.clock)
        setLegs(s.legs)
        setSessionId(s.id)
        const st = s.settings as { slippage?: number; lots?: number }
        if (typeof st.slippage === 'number') setSlippage(st.slippage)
        if (typeof st.lots === 'number') setLots(st.lots)
      } catch (e) {
        showToast.error(message(e, 'That session could not be opened.'))
      }
    },
    [legs.length, loadDay, sessionId]
  )

  const removeSession = useCallback(
    async (id: string) => {
      try {
        await simulatorApi.remove(id)
        if (id === sessionId) setSessionId(null)
        void refreshSessions()
      } catch (e) {
        showToast.error(message(e, 'That session could not be deleted.'))
      }
    },
    [refreshSessions, sessionId]
  )

  return {
    days,
    date,
    block,
    loading,
    error,
    minute,
    setMinute,
    expiryIdx,
    setExpiryIdx,
    legs,
    lots,
    setLots,
    slippage,
    setSlippage,
    totals,
    margin,
    quoteOf,
    changeDate,
    retry,
    trade,
    exit,
    exitAll,
    setEntryPrice,
    remove,
    clear,
    sessions,
    refreshSessions,
    save,
    open,
    removeSession,
  }
}
