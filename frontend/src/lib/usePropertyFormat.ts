import { useMemo } from 'react'

import {
  fmtCompactCurrency as fmtCompactCurrencyBase,
  fmtCurrency as fmtCurrencyBase,
  fmtDate as fmtDateBase,
  fmtMoney as fmtMoneyBase,
} from './format'
import { useGlobalProperty } from './propertyContext'

export interface PropertyFormat {
  currency: string
  locale: string
  countryCode: string
  fmtMoney: (s: string) => string
  fmtCurrency: (s: string | number, opts?: { decimals?: number }) => string
  fmtCompactCurrency: (n: number) => string
  fmtDate: (isoDate: string) => string
}

/**
 * Property-scoped currency, number, and date formatters backed by the active
 * property's ISO 4217 currency and BCP 47 locale (defaulting transparently to
 * US / USD / en-US when no property is selected or fields are omitted).
 */
export function usePropertyFormat(): PropertyFormat {
  const { selected } = useGlobalProperty()
  const currency = selected?.currency ?? 'USD'
  const locale = selected?.locale ?? 'en-US'
  const countryCode = selected?.country_code ?? 'US'

  return useMemo<PropertyFormat>(
    () => ({
      currency,
      locale,
      countryCode,
      fmtMoney: (s: string) => fmtMoneyBase(s, locale),
      fmtCurrency: (s: string | number, opts?: { decimals?: number }) =>
        fmtCurrencyBase(s, currency, locale, opts),
      fmtCompactCurrency: (n: number) => fmtCompactCurrencyBase(n, currency, locale),
      fmtDate: (isoDate: string) => fmtDateBase(isoDate, locale),
    }),
    [currency, locale, countryCode],
  )
}
