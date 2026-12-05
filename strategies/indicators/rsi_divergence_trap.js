/**
 * RSI Divergence on Chart, with TRAP / BREAKER structure and the
 * divergence-plus-TRAP trade setup. Ported from the Pine study
 * "RSI Divergence on Chart3-mvl".
 *
 * Draws on the candles:
 *  - confirmed regular divergences (circle at the pivot candle)
 *  - forming divergence lines (grey) and the swing line they must break
 *  - overbought / oversold zone lines and background (RSI above / below the levels)
 *  - internal and swing TRAP / BREAKER lines (off by default, as in the source)
 *  - optional entry, stop loss and target boxes for divergence then first TRAP
 *
 * One deliberate difference: the source's "Bearish Swing Cross" re-tested the
 * bullish swing line (a copy slip) and so could never fire. Here it marks a
 * close below the bearish swing low, which is what its title says.
 */
export default function ({ registerIndicator, withAlpha }) {
  const cache = new WeakMap()
  // Whether the last bar is closed, as calc last saw it, so the hooks and the
  // alerts read the same pass instead of a second one that treats it as closed.
  const confirmed = new WeakMap()
  const confirmedOf = (bars) => confirmed.get(bars) ?? true

  function num(v, d, lo) {
    const n = Math.floor(Number(v))
    return Number.isFinite(n) && n >= lo ? n : d
  }

  function rsiOf(src, len) {
    const out = new Array(src.length).fill(null)
    let up = null
    let dn = null
    const a = 1 / len
    let sumU = 0
    let sumD = 0
    for (let i = 1; i < src.length; i++) {
      const ch = src[i] - src[i - 1]
      const u = Math.max(ch, 0)
      const d = -Math.min(ch, 0)
      if (i <= len) {
        sumU += u
        sumD += d
        if (i === len) {
          up = sumU / len
          dn = sumD / len
        }
      } else {
        up = a * u + (1 - a) * up
        dn = a * d + (1 - a) * dn
      }
      if (up != null && dn != null) out[i] = dn === 0 ? 100 : up === 0 ? 0 : 100 - 100 / (1 + up / dn)
    }
    return out
  }

  // Pine pivotlow / pivothigh: found at bar i for the bar i - right.
  function pivots(vals, left, right, low) {
    const out = new Array(vals.length).fill(false)
    for (let i = left + right; i < vals.length; i++) {
      const c = i - right
      const v = vals[c]
      if (v == null) continue
      let ok = true
      for (let k = c - left; k <= c + right && ok; k++) {
        if (k === c) continue
        const x = vals[k]
        if (x == null) ok = false
        else if (low ? (k < c ? x <= v : x < v) : k < c ? x >= v : x > v) ok = false
      }
      out[i] = ok
    }
    return out
  }

  function compute(bars, s) {
    const key = JSON.stringify(s)
    const slot = cache.get(bars)
    const hit = slot?.get(key)
    if (hit && hit.len === bars.length && hit.last === bars[bars.length - 1]?.close) return hit.r
    const n = bars.length
    const len = num(s.rsiLength, 14, 1)
    const R = num(s.lookbackRight, 5, 1)
    const L = num(s.lookbackLeft, 5, 1)
    const rUp = num(s.rangeUpper, 60, 1)
    const rLo = num(s.rangeLower, 5, 0)
    const ob = Number(s.overbought) || 70
    const os = Number(s.oversold) || 30
    const intLen = num(s.intStructLen, 5, 2)
    const swLen = num(s.swStructLen, 50, 10)
    const rr = Number(s.tradeRR) > 0 ? Number(s.tradeRR) : 1
    const high = bars.map((b) => b.high)
    const low = bars.map((b) => b.low)
    const close = bars.map((b) => b.close)
    const rsi = rsiOf(close, len)
    const pl = pivots(rsi, L, R, true)
    const ph = pivots(rsi, L, R, false)

    const markers = []
    const lines = []
    const labels = []
    const boxes = []
    const bg = new Array(n).fill(null)
    const T = (j) => (j < n ? bars[j].time : bars[n - 1].time + (j - n + 1) * (n > 1 ? bars[n - 1].time - bars[n - 2].time : 60))

    // OB / OS zones
    let inOb = false
    let inOs = false
    let obStart = null
    let osStart = null
    let obPx = null
    let osPx = null
    const obCol = s.obColor
    const osCol = s.osColor
    for (let i = 0; i < n; i++) {
      const r = rsi[i]
      if (r == null) continue
      if (s.showObosBg) bg[i] = r > ob ? s.obBgColor : r < os ? s.osBgColor : null
      if (r > ob && !inOb) {
        inOb = true
        obStart = i
        obPx = high[i]
      }
      if (r <= ob && inOb) {
        inOb = false
        if (s.showObosLines) lines.push({ a: obStart, b: i, y1: obPx, y2: obPx, color: obCol, w: 4, st: 'solid' })
      }
      if (r < os && !inOs) {
        inOs = true
        osStart = i
        osPx = low[i]
      }
      if (r >= os && inOs) {
        inOs = false
        if (s.showObosLines) lines.push({ a: osStart, b: i, y1: osPx, y2: osPx, color: osCol, w: 4, st: 'solid' })
      }
    }
    if (s.showObosLines && inOb) lines.push({ a: obStart, b: n - 1, y1: obPx, y2: obPx, color: obCol, w: 2, st: 'solid' })
    if (s.showObosLines && inOs) lines.push({ a: osStart, b: n - 1, y1: osPx, y2: osPx, color: osCol, w: 2, st: 'solid' })

    // Divergence state
    let prevPlR = null
    let prevPlLow = null
    let prevPlBar = null
    let prevPhR = null
    let prevPhHigh = null
    let prevPhBar = null
    let lastBullPivotBar = null
    let lastBullPivotLow = null
    let lastBullPivotRSI = null
    let lowestLow = null
    let lowestLowBar = null
    let bullSwingHigh = null
    let bullSwingHighBar = null
    let bullSwingCrossed = false
    let lastBearPivotBar = null
    let lastBearPivotHigh = null
    let lastBearPivotRSI = null
    let highestHigh = null
    let highestHighBar = null
    let bearSwingLow = null
    let bearSwingLowBar = null
    let bearSwingCrossed = false
    let bullLine = null
    let bullSwLine = null
    let bearLine = null
    let bearSwLine = null

    // Structure state
    const mk = () => ({ level: null, bar: null, crossed: true, kind: null })
    const P = { intHigh: mk(), intLow: mk(), swHigh: mk(), swLow: mk() }
    const pDraw = { intHigh: null, intLow: null, swHigh: null, swLow: null }
    let intTrend = 0
    let swTrend = 0
    let intLeg = 0
    let swLeg = 0
    let prevIntLeg = null
    let prevSwLeg = null
    const bullC = s.structBullColor
    const bearC = s.structBearColor
    const tagOf = (trend, isHigh) => (isHigh ? (trend === -1 ? 'TRAP' : 'BREAKER') : trend === 1 ? 'TRAP' : 'BREAKER')
    const tagOn = (tag) => (tag === 'TRAP' ? s.showTrapLines : s.showBreakerLines)
    const legOf = (i, size, cur) => {
      if (i < size) return cur
      let hh = -Infinity
      let ll = Infinity
      for (let k = i - size + 1; k <= i; k++) {
        if (high[k] > hh) hh = high[k]
        if (low[k] < ll) ll = low[k]
      }
      if (high[i - size] > hh) return 0
      if (low[i - size] < ll) return 1
      return cur
    }

    // Trade state
    let bullArmed = false
    let bullDivSL = null
    let bearArmed = false
    let bearDivSL = null
    let bullT = null
    let bearT = null
    const trades = []

    const confirmedLast = s.__confirmedLast !== false
    let rangeSum = 0
    for (let k = Math.max(0, n - 200); k < n; k++) rangeSum += high[k] - low[k]
    const meanRange = rangeSum / Math.max(1, Math.min(200, n))
    const pad = (i) => Math.max(meanRange * 0.5, Math.abs(close[i]) * 0.0002)
    for (let i = 0; i < n; i++) {
      const conf = i < n - 1 || confirmedLast
      const rL = i >= R ? rsi[i - R] : null
      const lowL = i >= R ? low[i - R] : null
      const highL = i >= R ? high[i - R] : null
      let bullCond = false
      let bearCond = false
      let newBullExt = false
      let newBearExt = false

      if (pl[i]) {
        if (prevPlR != null && rL != null) {
          const bs = i - prevPlBar - 1
          const inRange = rLo <= bs && bs <= rUp
          bullCond = rL > prevPlR && inRange && lowL < prevPlLow
        }
      }
      if (ph[i]) {
        if (prevPhR != null && rL != null) {
          const bs = i - prevPhBar - 1
          const inRange = rLo <= bs && bs <= rUp
          bearCond = rL < prevPhR && inRange && highL > prevPhHigh
        }
      }
      if (bullCond) markers.push({ time: bars[i - R].time, position: 'atPrice', price: lowL, shape: 'circle', size: 'small', color: s.bullColor, sig: 'bull-div' })
      if (bearCond) markers.push({ time: bars[i - R].time, position: 'atPrice', price: highL, shape: 'circle', size: 'small', color: s.bearColor, sig: 'bear-div' })

      if (pl[i]) {
        bullLine = null
        bullSwLine = null
        lastBullPivotBar = i - R
        lastBullPivotLow = lowL
        lastBullPivotRSI = rL
        lowestLow = null
        lowestLowBar = null
        bullSwingHigh = null
        bullSwingHighBar = null
        bullSwingCrossed = false
      }
      if (ph[i]) {
        bearLine = null
        bearSwLine = null
        lastBearPivotBar = i - R
        lastBearPivotHigh = highL
        lastBearPivotRSI = rL
        highestHigh = null
        highestHighBar = null
        bearSwingLow = null
        bearSwingLowBar = null
        bearSwingCrossed = false
      }

      let formingBull = false
      if (lastBullPivotBar != null && !bullCond && rsi[i] != null) {
        const d = i - lastBullPivotBar
        if (d >= rLo && d <= rUp && low[i] < lastBullPivotLow && rsi[i] > lastBullPivotRSI) {
          formingBull = true
          if (lowestLow == null || low[i] < lowestLow) {
            lowestLow = low[i]
            lowestLowBar = i
            newBullExt = true
            bullSwingHigh = null
            for (let k = lastBullPivotBar; k <= i; k++) {
              if (bullSwingHigh == null || high[k] > bullSwingHigh) {
                bullSwingHigh = high[k]
                bullSwingHighBar = k
              }
            }
          }
        }
      }
      let formingBear = false
      if (lastBearPivotBar != null && !bearCond && rsi[i] != null) {
        const d = i - lastBearPivotBar
        if (d >= rLo && d <= rUp && high[i] > lastBearPivotHigh && rsi[i] < lastBearPivotRSI) {
          formingBear = true
          if (highestHigh == null || high[i] > highestHigh) {
            highestHigh = high[i]
            highestHighBar = i
            newBearExt = true
            bearSwingLow = null
            for (let k = lastBearPivotBar; k <= i; k++) {
              if (bearSwingLow == null || low[k] < bearSwingLow) {
                bearSwingLow = low[k]
                bearSwingLowBar = k
              }
            }
          }
        }
      }

      if (formingBull && s.showFormingBull) {
        if (newBullExt) {
          if (bullLine) bullLine.dead = true
          if (bullSwLine) bullSwLine.dead = true
          bullLine = { a: lastBullPivotBar, b: lowestLowBar, y1: lastBullPivotLow, y2: lowestLow, color: s.formingColor, w: 2, st: 'solid' }
          lines.push(bullLine)
          bullSwLine = null
          if (s.showSwingLines && bullSwingHigh != null) {
            bullSwLine = { a: bullSwingHighBar, b: i, y1: bullSwingHigh, y2: bullSwingHigh, color: s.swingLineColor, w: 2, st: 'solid' }
            lines.push(bullSwLine)
          }
        } else if (s.showSwingLines && bullSwLine) bullSwLine.b = i
      }
      if (formingBear && s.showFormingBear) {
        if (newBearExt) {
          if (bearLine) bearLine.dead = true
          if (bearSwLine) bearSwLine.dead = true
          bearLine = { a: lastBearPivotBar, b: highestHighBar, y1: lastBearPivotHigh, y2: highestHigh, color: s.formingColor, w: 2, st: 'solid' }
          lines.push(bearLine)
          bearSwLine = null
          if (s.showSwingLines && bearSwingLow != null) {
            bearSwLine = { a: bearSwingLowBar, b: i, y1: bearSwingLow, y2: bearSwingLow, color: s.swingLineColor, w: 2, st: 'solid' }
            lines.push(bearSwLine)
          }
        } else if (s.showSwingLines && bearSwLine) bearSwLine.b = i
      }

      // Active trades: TP / SL
      for (const t of [bullT, bearT]) {
        if (!t || !t.active) continue
        const hitTp = t.side === 'BUY' ? high[i] >= t.tp : low[i] <= t.tp
        const hitSl = t.side === 'BUY' ? low[i] <= t.sl : high[i] >= t.sl
        t.right = i
        if (hitTp) {
          t.active = false
          t.result = 'TP'
        } else if (hitSl) {
          t.active = false
          t.result = 'SL'
        }
      }

      // Swing line crosses
      if (bullSwingHigh != null && !bullSwingCrossed && lowestLowBar != null && i > lowestLowBar && high[i] > bullSwingHigh) {
        bullSwingCrossed = true
        markers.push({ time: bars[i].time, position: 'atPrice', price: low[i] - pad(i), shape: 'triangleUp', size: 'small', color: '#26a69a' })
      }
      if (bearSwingLow != null && !bearSwingCrossed && highestHighBar != null && i > highestHighBar && low[i] < bearSwingLow) {
        bearSwingCrossed = true
        markers.push({ time: bars[i].time, position: 'atPrice', price: high[i] + pad(i), shape: 'triangleDown', size: 'small', color: '#ef5350' })
      }

      // Structure
      intLeg = legOf(i, intLen, intLeg)
      swLeg = legOf(i, swLen, swLeg)
      const intChg = prevIntLeg == null ? 0 : intLeg - prevIntLeg
      const swChg = prevSwLeg == null ? 0 : swLeg - prevSwLeg
      prevIntLeg = intLeg
      prevSwLeg = swLeg
      const newPivot = (name, lvl, idx, isHigh, internal) => {
        const p = P[name]
        if (!p.crossed && pDraw[name]) {
          pDraw[name].line.dead = true
          pDraw[name].label.dead = true
        }
        pDraw[name] = null
        P[name] = { level: lvl, bar: idx, crossed: false, isHigh, internal }
      }
      if (swChg === -1) newPivot('swHigh', high[i - swLen], i - swLen, true, false)
      if (swChg === 1) newPivot('swLow', low[i - swLen], i - swLen, false, false)
      if (intChg === -1) newPivot('intHigh', high[i - intLen], i - intLen, true, true)
      if (intChg === 1) newPivot('intLow', low[i - intLen], i - intLen, false, true)

      const flags = { intBullTrap: false, intBearTrap: false, swBullTrap: false, swBearTrap: false }
      const doBreak = (name, tag, show, col, st) => {
        const p = P[name]
        p.crossed = true
        const d = pDraw[name]
        if (d) {
          d.line.dead = true
          d.label.dead = true
        }
        pDraw[name] = null
        if (show && tagOn(tag)) {
          lines.push({ a: p.bar, b: i, y1: p.level, y2: p.level, color: col, w: 1, st })
          labels.push({ j: Math.round((p.bar + i) / 2), y: p.level, text: tag, color: col, above: p.isHigh, small: !p.internal })
        }
      }
      if (conf) {
        const showInt = s.showIntStruct
        const showSw = s.showSwStruct
        if (!P.intHigh.crossed && close[i] > P.intHigh.level) {
          if (P.intHigh.level === P.swHigh.level) {
            P.intHigh.crossed = true
            if (pDraw.intHigh) {
              pDraw.intHigh.line.dead = true
              pDraw.intHigh.label.dead = true
              pDraw.intHigh = null
            }
          } else {
            const tag = tagOf(intTrend, true)
            flags.intBullTrap = tag === 'TRAP'
            intTrend = 1
            doBreak('intHigh', tag, showInt && s.showFormingBull, bullC, 'dashed')
          }
        }
        if (!P.intLow.crossed && close[i] < P.intLow.level) {
          if (P.intLow.level === P.swLow.level) {
            P.intLow.crossed = true
            if (pDraw.intLow) {
              pDraw.intLow.line.dead = true
              pDraw.intLow.label.dead = true
              pDraw.intLow = null
            }
          } else {
            const tag = tagOf(intTrend, false)
            flags.intBearTrap = tag === 'TRAP'
            intTrend = -1
            doBreak('intLow', tag, showInt && s.showFormingBear, bearC, 'dashed')
          }
        }
        if (!P.swHigh.crossed && close[i] > P.swHigh.level) {
          const tag = tagOf(swTrend, true)
          flags.swBullTrap = tag === 'TRAP'
          swTrend = 1
          doBreak('swHigh', tag, showSw && s.showFormingBull, bullC, 'solid')
        }
        if (!P.swLow.crossed && close[i] < P.swLow.level) {
          const tag = tagOf(swTrend, false)
          flags.swBearTrap = tag === 'TRAP'
          swTrend = -1
          doBreak('swLow', tag, showSw && s.showFormingBear, bearC, 'solid')
        }
      }
      // Forming structure lines, extended to this bar
      for (const [name, isHigh, internal] of [
        ['intHigh', true, true],
        ['intLow', false, true],
        ['swHigh', true, false],
        ['swLow', false, false],
      ]) {
        const p = P[name]
        if (p.crossed || p.level == null) continue
        const trend = internal ? intTrend : swTrend
        const tag = tagOf(trend, isHigh)
        const show = (internal ? s.showIntStruct : s.showSwStruct) && (isHigh ? s.showFormingBull : s.showFormingBear)
        const col = isHigh ? bullC : bearC
        if (show && s.showFormingStruct && tagOn(tag)) {
          if (!pDraw[name]) {
            const line = { a: p.bar, b: i, y1: p.level, y2: p.level, color: withAlpha(col, 0.6), w: 1, st: 'dotted' }
            const label = { j: i, y: p.level, text: tag + '?', color: col, side: true, small: !internal }
            lines.push(line)
            labels.push(label)
            pDraw[name] = { line, label }
          } else {
            pDraw[name].line.b = i
            pDraw[name].label.j = i
            pDraw[name].label.text = tag + '?'
          }
        } else if (pDraw[name]) {
          pDraw[name].line.dead = true
          pDraw[name].label.dead = true
          pDraw[name] = null
        }
      }

      // Trade setup: divergence arms, first TRAP enters
      const confirmedSrc = s.tradeDivSrc !== 'Forming'
      if (confirmedSrc ? bullCond : newBullExt) {
        bullArmed = true
        bullDivSL = confirmedSrc ? lowL : lowestLow
        bearArmed = false
      }
      if (confirmedSrc ? bearCond : newBearExt) {
        bearArmed = true
        bearDivSL = confirmedSrc ? highL : highestHigh
        bullArmed = false
      }
      if (conf) {
        if (bullArmed && close[i] < bullDivSL) bullArmed = false
        if (bearArmed && close[i] > bearDivSL) bearArmed = false
      }
      const src = s.tradeTrapSrc
      const bullHit = src === 'Internal' ? flags.intBullTrap : src === 'Swing' ? flags.swBullTrap : flags.intBullTrap || flags.swBullTrap
      const bearHit = src === 'Internal' ? flags.intBearTrap : src === 'Swing' ? flags.swBearTrap : flags.intBearTrap || flags.swBearTrap
      const bullLvl = flags.intBullTrap && src !== 'Swing' ? P.intHigh.level : P.swHigh.level
      const bearLvl = flags.intBearTrap && src !== 'Swing' ? P.intLow.level : P.swLow.level
      if (bullArmed && bullHit && !(bullT && bullT.active)) {
        bullArmed = false
        const risk = bullLvl - bullDivSL
        if (risk > 0) {
          bullT = { side: 'BUY', entry: bullLvl, sl: bullDivSL, tp: bullLvl + risk * rr, bar: i, right: i + 10, active: true, result: null }
          trades.push(bullT)
          markers.push({ time: bars[i].time, position: 'atPrice', price: low[i] - pad(i), shape: 'arrowUp', size: 'small', color: '#26a69a', text: 'BUY', sig: 'buy' })
        }
      }
      if (bearArmed && bearHit && !(bearT && bearT.active)) {
        bearArmed = false
        const risk = bearDivSL - bearLvl
        if (risk > 0) {
          bearT = { side: 'SELL', entry: bearLvl, sl: bearDivSL, tp: bearLvl - risk * rr, bar: i, right: i + 10, active: true, result: null }
          trades.push(bearT)
          markers.push({ time: bars[i].time, position: 'atPrice', price: high[i] + pad(i), shape: 'arrowDown', size: 'small', color: '#ef5350', text: 'SELL', sig: 'sell' })
        }
      }

      if (pl[i] && rL != null) {
        prevPlR = rL
        prevPlLow = lowL
        prevPlBar = i
      }
      if (ph[i] && rL != null) {
        prevPhR = rL
        prevPhHigh = highL
        prevPhBar = i
      }
    }

    // Geometry for draws(), newest 500 lines as the source allowed
    const draws = []
    const live = lines.filter((l) => !l.dead).slice(-500)
    for (const l of live)
      draws.push({ kind: 'line', from: { time: T(l.a), price: l.y1 }, to: { time: T(l.b), price: l.y2 }, color: l.color, lineWidth: l.w, lineStyle: l.st })
    for (const lb of labels.filter((x) => !x.dead).slice(-500))
      draws.push({
        kind: 'label',
        at: { time: T(lb.j), price: lb.y },
        text: lb.text,
        textColor: lb.color,
        fontSize: lb.small ? 11 : 9,
        align: lb.side ? 'left' : 'center',
        verticalAlign: lb.side ? 'middle' : lb.above ? 'bottom' : 'top',
      })
    if (s.showTPSL) {
      for (const t of trades.slice(-100)) {
        const r = t.right
        draws.push({ kind: 'box', from: { time: T(t.bar), price: Math.max(t.tp, t.entry) }, to: { time: T(r), price: Math.min(t.tp, t.entry) }, fillColor: '#26a69a', opacity: 0.12, color: 'rgba(0,0,0,0)' })
        draws.push({ kind: 'box', from: { time: T(t.bar), price: Math.max(t.sl, t.entry) }, to: { time: T(r), price: Math.min(t.sl, t.entry) }, fillColor: '#ef5350', opacity: 0.12, color: 'rgba(0,0,0,0)' })
        draws.push({ kind: 'label', at: { time: T(r), price: t.sl }, text: (t.result === 'SL' ? 'SL hit: ' : 'SL: ') + t.sl.toFixed(2), color: s.slColor, textColor: '#ffffff', align: 'left', fontSize: 10 })
        draws.push({ kind: 'label', at: { time: T(r), price: t.tp }, text: (t.result === 'TP' ? 'TP hit: ' : 'TP: ') + t.tp.toFixed(2), color: s.tpColor, textColor: '#ffffff', align: 'left', fontSize: 10 })
        draws.push({ kind: 'label', at: { time: T(t.bar), price: t.entry }, text: t.side + ' @ ' + t.entry.toFixed(2), color: t.side === 'BUY' ? '#26a69a' : '#ef5350', textColor: '#ffffff', align: 'right', fontSize: 10 })
      }
    }
    markers.sort((a, b) => a.time - b.time)
    const r = { rsi, markers, draws, bg }
    const map = cache.get(bars) ?? new Map()
    if (map.size > 4) map.clear()
    map.set(key, { len: n, last: bars[n - 1]?.close, r })
    cache.set(bars, map)
    return r
  }

  const color = (key, label, def) => ({ key, type: 'color', label, default: def })
  const bool = (key, label, def) => ({ key, type: 'boolean', label, default: def })

  registerIndicator({
    id: 'mvl-rsi-divergence-trap',
    name: 'RSI Divergence on Chart (TRAP / BREAKER)',
    category: 'Custom',
    placement: 'onchart',
    inputs: [
      { key: 'rsiLength', type: 'number', label: 'RSI length', default: 14, min: 1 },
      { key: 'lookbackRight', type: 'number', label: 'Pivot lookback right', default: 5, min: 1 },
      { key: 'lookbackLeft', type: 'number', label: 'Pivot lookback left', default: 5, min: 1 },
      { key: 'rangeUpper', type: 'number', label: 'Max lookback range', default: 60, min: 1 },
      { key: 'rangeLower', type: 'number', label: 'Min lookback range', default: 5, min: 0 },
      color('bullColor', 'Bullish colour', 'rgba(38,166,154,0.6)'),
      color('bearColor', 'Bearish colour', 'rgba(239,83,80,0.6)'),
      color('formingColor', 'Forming divergence colour', 'rgba(120,123,134,0.6)'),
      bool('showFormingBull', 'Show forming bullish divergence lines', true),
      bool('showFormingBear', 'Show forming bearish divergence lines', true),
      bool('showSwingLines', 'Show swing high / low lines', true),
      color('swingLineColor', 'Swing line colour', 'rgba(156,39,176,0.9)'),
      bool('showTPSL', 'Show target and stop loss', false),
      color('slColor', 'Stop loss colour', 'rgba(239,83,80,0.7)'),
      color('tpColor', 'Target colour', 'rgba(38,166,154,0.7)'),
      { key: 'overbought', type: 'number', label: 'RSI overbought', default: 70 },
      { key: 'oversold', type: 'number', label: 'RSI oversold', default: 30 },
      bool('showObosLines', 'Show overbought / oversold lines', true),
      color('obColor', 'Overbought line colour', 'rgba(239,83,80,0.7)'),
      color('osColor', 'Oversold line colour', 'rgba(38,166,154,0.7)'),
      bool('showObosBg', 'Show overbought / oversold background', true),
      color('obBgColor', 'Overbought background', 'rgba(239,83,80,0.05)'),
      color('osBgColor', 'Oversold background', 'rgba(38,166,154,0.05)'),
      bool('showIntStruct', 'Show internal TRAP / BREAKER', false),
      { key: 'intStructLen', type: 'number', label: 'Internal pivot length', default: 5, min: 2 },
      bool('showSwStruct', 'Show swing TRAP / BREAKER', false),
      { key: 'swStructLen', type: 'number', label: 'Swing pivot length', default: 50, min: 10 },
      bool('showFormingStruct', 'Draw structure line while forming', true),
      bool('showTrapLines', 'Show TRAP lines', true),
      bool('showBreakerLines', 'Show BREAKER lines', true),
      color('structBullColor', 'Bullish break colour', '#089981'),
      color('structBearColor', 'Bearish break colour', '#F23645'),
      { key: 'tradeDivSrc', type: 'select', label: 'Trade: divergence source', default: 'Confirmed', options: [{ label: 'Confirmed', value: 'Confirmed' }, { label: 'Forming', value: 'Forming' }] },
      { key: 'tradeTrapSrc', type: 'select', label: 'Trade: TRAP source', default: 'Internal', options: [{ label: 'Internal', value: 'Internal' }, { label: 'Swing', value: 'Swing' }, { label: 'Both', value: 'Both' }] },
      { key: 'tradeRR', type: 'number', label: 'Trade: risk to reward', default: 1, min: 0.1, step: 0.1 },
    ],
    // An invisible anchor column on the close (the legend skips a transparent plot);
    // everything the study shows is drawn on the candles.
    plots: [{ key: 'rsi', type: 'line', title: 'Anchor', style: { color: 'rgba(0,0,0,0)', lineWidth: 1 } }],
    calc(bars, settings, _store, ctx) {
      const conf = ctx?.barState ? ctx.barState.isConfirmed !== false : true
      confirmed.set(bars, conf)
      const s = { ...settings, __confirmedLast: conf }
      compute(bars, s)
      return { rsi: bars.map((b) => b.close) }
    },
    markers({ bars, settings }) {
      return compute(bars, { ...settings, __confirmedLast: confirmedOf(bars) }).markers
    },
    draws({ bars, settings }) {
      return compute(bars, { ...settings, __confirmedLast: confirmedOf(bars) }).draws
    },
    background({ bars, settings }) {
      return compute(bars, { ...settings, __confirmedLast: confirmedOf(bars) }).bg
    },
    alerts: [
      { id: 'bull-div', title: 'Bullish divergence confirmed', when: ({ bars, settings, index }) => hasMarker(bars, settings, index, 'bull-div') },
      { id: 'bear-div', title: 'Bearish divergence confirmed', when: ({ bars, settings, index }) => hasMarker(bars, settings, index, 'bear-div') },
      { id: 'buy', title: 'BUY: bullish divergence plus TRAP', when: ({ bars, settings, index }) => hasMarker(bars, settings, index, 'buy') },
      { id: 'sell', title: 'SELL: bearish divergence plus TRAP', when: ({ bars, settings, index }) => hasMarker(bars, settings, index, 'sell') },
    ],
  })

  function hasMarker(bars, settings, index, sig) {
    const R = num(settings.lookbackRight, 5, 1)
    const t = sig.endsWith('-div') ? bars[index - R]?.time : bars[index]?.time
    if (t == null) return false
    return compute(bars, { ...settings, __confirmedLast: confirmedOf(bars) }).markers.some((m) => m.time === t && m.sig === sig)
  }

}
