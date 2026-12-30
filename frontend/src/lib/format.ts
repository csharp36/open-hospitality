// Display-only formatting of the API's decimal strings. `Number()` is allowed
// here (and only here): formatting and the % display are the sanctioned float
// uses — all arithmetic that must be exact lives in lib/decimal.ts.

const moneyFmtCache = new Map<string, Intl.NumberFormat>()
const currencyFmtCache = new Map<string, Intl.NumberFormat>()
const compactCurrencyFmtCache = new Map<string, Intl.NumberFormat>()
const dateFmtCache = new Map<string, Intl.DateTimeFormat>()

function getMoneyFormatter(locale: string): Intl.NumberFormat {
  const cached = moneyFmtCache.get(locale)
  if (cached !== undefined) return cached
  let fmt: Intl.NumberFormat
  try {
    fmt = new Intl.NumberFormat(locale, {
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    })
  } catch {
    fmt = new Intl.NumberFormat('en-US', {
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    })
  }
  moneyFmtCache.set(locale, fmt)
  return fmt
}

function getCurrencyFormatter(
  currency: string,
  locale: string,
  decimals: number,
): Intl.NumberFormat {
  const key = `${locale}|${currency}|${decimals}`
  const cached = currencyFmtCache.get(key)
  if (cached !== undefined) return cached
  let fmt: Intl.NumberFormat
  try {
    fmt = new Intl.NumberFormat(locale, {
      style: 'currency',
      currency: currency || 'USD',
      minimumFractionDigits: decimals,
      maximumFractionDigits: decimals,
    })
  } catch {
    fmt = new Intl.NumberFormat('en-US', {
      style: 'currency',
      currency: 'USD',
      minimumFractionDigits: decimals,
      maximumFractionDigits: decimals,
    })
  }
  currencyFmtCache.set(key, fmt)
  return fmt
}

function getCompactCurrencyFormatter(
  currency: string,
  locale: string,
): Intl.NumberFormat {
  const key = `${locale}|${currency}`
  const cached = compactCurrencyFmtCache.get(key)
  if (cached !== undefined) return cached
  let fmt: Intl.NumberFormat
  try {
    fmt = new Intl.NumberFormat(locale, {
      style: 'currency',
      currency: currency || 'USD',
      notation: 'compact',
      minimumFractionDigits: 0,
      maximumFractionDigits: 1,
    })
  } catch {
    fmt = new Intl.NumberFormat('en-US', {
      style: 'currency',
      currency: 'USD',
      notation: 'compact',
      minimumFractionDigits: 0,
      maximumFractionDigits: 1,
    })
  }
  compactCurrencyFmtCache.set(key, fmt)
  return fmt
}

function getDateFormatter(locale: string): Intl.DateTimeFormat {
  const cached = dateFmtCache.get(locale)
  if (cached !== undefined) return cached
  let fmt: Intl.DateTimeFormat
  try {
    fmt = new Intl.DateTimeFormat(locale, {
      timeZone: 'UTC',
      year: 'numeric',
      month: 'short',
      day: 'numeric',
    })
  } catch {
    fmt = new Intl.DateTimeFormat('en-US', {
      timeZone: 'UTC',
      year: 'numeric',
      month: 'short',
      day: 'numeric',
    })
  }
  dateFmtCache.set(locale, fmt)
  return fmt
}

/** "10866.3700" -> "10,866.37"; "-16.2000" -> "-16.20". */
export function fmtMoney(s: string, locale = 'en-US'): string {
  const n = Number(s)
  return getMoneyFormatter(locale).format(n === 0 ? 0 : n) // normalize -0
}

/** Format a decimal string or number with its ISO 4217 currency symbol. */
export function fmtCurrency(
  s: string | number,
  currency = 'USD',
  locale = 'en-US',
  opts?: { decimals?: number },
): string {
  const n = typeof s === 'number' ? s : Number(s)
  const decimals = opts?.decimals ?? 2
  return getCurrencyFormatter(currency, locale, decimals).format(n === 0 ? 0 : n)
}

/** Compact currency formatting for chart axis ticks and pills (e.g. "$1.2M", "£45K"). */
export function fmtCompactCurrency(
  n: number,
  currency = 'USD',
  locale = 'en-US',
): string {
  return getCompactCurrencyFormatter(currency, locale).format(n === 0 ? 0 : n)
}

/** Format an ISO YYYY-MM-DD or timestamp string in UTC for the given locale. */
export function fmtDate(isoDate: string, locale = 'en-US'): string {
  const normalized = /^\d{4}-\d{2}-\d{2}$/.test(isoDate) ? `${isoDate}T00:00:00Z` : isoDate
  const d = new Date(normalized)
  if (Number.isNaN(d.getTime())) return isoDate
  return getDateFormatter(locale).format(d)
}

/** Percent of `total` to one decimal place; "n/a" when total is zero. */
export function pct(part: string, total: string): string {
  const t = Number(total)
  if (t === 0) return 'n/a'
  return `${((Number(part) / t) * 100).toFixed(1)}%`
}

/**
 * The unbalanced badge's tail: which side is larger and by exactly how much.
 * `delta` is the aName side minus the bName side (a subFixed result), and it
 * is rendered at full precision on purpose — fmtMoney's 2dp rounding can make
 * a sub-cent residue's two sides display identically, and this clause is what
 * still tells them apart.
 */
export function fmtImbalance(delta: string, aName: string, bName: string): string {
  return delta.startsWith('-')
    ? `${bName} over by ${delta.slice(1)}`
    : `${aName} over by ${delta}`
}

/** Statistics cell: trim trailing fractional zeros ("95.5000" -> "95.5"). */
export function fmtStat(s: string | null): string {
  if (s === null) return ''
  return s.includes('.') ? s.replace(/\.?0+$/, '') : s
}
