import { describe, expect, it } from 'vitest'

import i18n from '../i18n'
import { fmtCompactCurrency, fmtCurrency, fmtDate, fmtImbalance, fmtMoney, fmtStat, pct } from './format'

describe('fmtMoney', () => {
  it('formats 4dp storage strings to 2dp with thousands separators', () => {
    expect(fmtMoney('10866.3700')).toBe('10,866.37')
    expect(fmtMoney('410.0000')).toBe('410.00')
    expect(fmtMoney('1234567.8900')).toBe('1,234,567.89')
  })

  it('formats negatives with a minus sign', () => {
    expect(fmtMoney('-16.2000')).toBe('-16.20')
  })

  it('normalizes negative zero', () => {
    expect(fmtMoney('-0.0000')).toBe('0.00')
  })

  it('formats with non-US locales', () => {
    expect(fmtMoney('1234.5600', 'de-DE')).toBe('1.234,56')
    expect(fmtMoney('1234567.8900', 'en-IN')).toBe('12,34,567.89')
  })
})

describe('fmtCurrency', () => {
  it('formats multi-currency amounts across USD, GBP, EUR, CAD, AUD, INR, CHF', () => {
    expect(fmtCurrency('1234.56', 'USD', 'en-US')).toBe('$1,234.56')
    expect(fmtCurrency('1234.56', 'GBP', 'en-GB')).toBe('£1,234.56')
    expect(fmtCurrency('1234.56', 'EUR', 'de-DE')).toMatch(/1\.234,56\s€/)
    expect(fmtCurrency('1234.56', 'CAD', 'en-CA')).toMatch(/\$1,234\.56/)
    expect(fmtCurrency('1234.56', 'AUD', 'en-AU')).toMatch(/\$1,234\.56/)
    expect(fmtCurrency('1234567.89', 'INR', 'en-IN')).toBe('₹12,34,567.89')
    expect(fmtCurrency('1234.56', 'CHF', 'de-CH')).toMatch(/CHF.*1['’]234\.56/)
  })

  it('supports zero-decimal rounding and normalizes negative zero', () => {
    expect(fmtCurrency('28786.40', 'USD', 'en-US', { decimals: 0 })).toBe('$28,786')
    expect(fmtCurrency('-0.00', 'GBP', 'en-GB')).toBe('£0.00')
    expect(fmtCurrency(-16.2, 'USD', 'en-US')).toBe('-$16.20')
  })

  it('falls back safely on an invalid currency code', () => {
    expect(fmtCurrency('100.00', 'NOT_A_CURRENCY', 'en-US')).toBe('$100.00')
  })
})

describe('fmtCompactCurrency', () => {
  it('formats compact chart amounts in the target currency', () => {
    expect(fmtCompactCurrency(1250000, 'USD', 'en-US')).toMatch(/\$1\.[23]M/)
    expect(fmtCompactCurrency(45000, 'GBP', 'en-GB')).toMatch(/£45K/i)
  })
})

describe('fmtDate', () => {
  it('formats ISO YYYY-MM-DD dates in UTC without day shift', () => {
    expect(fmtDate('2026-07-07', 'en-US')).toBe('Jul 7, 2026')
    expect(fmtDate('2026-07-07', 'en-GB')).toBe('7 Jul 2026')
  })

  it('returns invalid strings unchanged', () => {
    expect(fmtDate('not-a-date', 'en-US')).toBe('not-a-date')
  })
})

describe('i18n initialization', () => {
  it('initializes synchronously with bundled en resources for common, nav, and kiosk', () => {
    expect(i18n.isInitialized).toBe(true)
    expect(i18n.language).toBe('en')
    expect(i18n.t('items.sos', { ns: 'nav' })).toBe('SOS')
    expect(i18n.t('items.coverage', { ns: 'nav' })).toBe('Coverage')
    expect(i18n.t('signOut', { ns: 'nav' })).toBe('Sign out')
    expect(i18n.t('punches.clock_in.label', { ns: 'kiosk' })).toBe('Clock In')
    expect(i18n.t('punches.lunch_start.label', { ns: 'kiosk' })).toBe('Start Lunch')
    expect(i18n.t('state.in', { ns: 'kiosk' })).toBe('On the clock')
    expect(i18n.t('actions.save', { ns: 'common' })).toBe('Save')
  })

  it('resolves es, fr, en-GB, and en-AU bundles cleanly via getFixedT without changing default language', () => {
    const tEsKiosk = i18n.getFixedT('es-US', 'kiosk')
    expect(tEsKiosk('punches.clock_in.label')).toBe('Registrar entrada')
    expect(tEsKiosk('punches.lunch_start.label')).toBe('Iniciar almuerzo')
    expect(tEsKiosk('punches.lunch_end.label')).toBe('Terminar almuerzo')
    expect(tEsKiosk('punches.clock_out.label')).toBe('Registrar salida')
    expect(tEsKiosk('state.in')).toBe('En turno')
    expect(tEsKiosk('pin.enterPrompt')).toBe('Ingrese su PIN de 4–6 dígitos')
    expect(i18n.getFixedT('es', 'common')('actions.save')).toBe('Guardar')
    expect(i18n.getFixedT('es', 'nav')('items.employees')).toBe('Empleados')

    const tFrKiosk = i18n.getFixedT('fr-CA', 'kiosk')
    expect(tFrKiosk('punches.clock_in.label')).toBe("Pointage d'entrée")
    expect(tFrKiosk('punches.lunch_start.label')).toBe('Début du dîner')
    expect(tFrKiosk('punches.lunch_end.label')).toBe('Fin du dîner')
    expect(tFrKiosk('punches.clock_out.label')).toBe('Pointage de sortie')
    expect(tFrKiosk('state.in')).toBe('En service')
    expect(tFrKiosk('pin.enterPrompt')).toBe('Entrez votre NIP de 4 à 6 chiffres')
    expect(i18n.getFixedT('fr', 'common')('actions.save')).toBe('Enregistrer')
    expect(i18n.getFixedT('fr', 'nav')('items.employees')).toBe('Employés')

    const tGbNav = i18n.getFixedT('en-GB', 'nav')
    expect(tGbNav('items.gl')).toBe('Nominal Ledger')
    expect(tGbNav('items.arap')).toBe('Debtors & Creditors')
    expect(tGbNav('items.schedule')).toBe('Weekly Rota')
    // Non-overridden keys fall back cleanly to base 'en'.
    expect(tGbNav('items.sos')).toBe('SOS')

    const tAuNav = i18n.getFixedT('en-AU', 'nav')
    expect(tAuNav('items.arap')).toBe('Payables & Receivables')
    expect(tAuNav('items.schedule')).toBe('Weekly Roster')
    expect(tAuNav('items.sos')).toBe('SOS')

    // Global active language remains 'en'.
    expect(i18n.language).toBe('en')
  })

  it('resolves de, de-DE, de-AT, and de-CH bundles cleanly via getFixedT without changing default language', () => {
    for (const lng of ['de', 'de-DE', 'de-AT', 'de-CH'] as const) {
      const tKiosk = i18n.getFixedT(lng, 'kiosk')
      expect(tKiosk('punches.clock_in.label')).toBe('Einstempeln')
      expect(tKiosk('punches.lunch_start.label')).toBe('Pause starten')
      expect(tKiosk('punches.lunch_end.label')).toBe('Pause beenden')
      expect(tKiosk('punches.clock_out.label')).toBe('Ausstempeln')
      expect(tKiosk('state.in')).toBe('Im Dienst')
      expect(tKiosk('pin.enterPrompt')).toBe('4–6-stellige PIN eingeben')
      expect(i18n.getFixedT(lng, 'common')('actions.save')).toBe('Speichern')
      expect(i18n.getFixedT(lng, 'nav')('items.employees')).toBe('Mitarbeitende')
      expect(i18n.getFixedT(lng, 'nav')('items.gl')).toBe('Hauptbuch')
    }

    // Global active language remains 'en'.
    expect(i18n.language).toBe('en')
  })
})

describe('pct', () => {
  it('renders one decimal place', () => {
    expect(pct('7842.2775', '10456.3700')).toBe('75.0%')
    expect(pct('2614.0925', '10456.3700')).toBe('25.0%')
  })

  it('returns n/a on zero total', () => {
    expect(pct('0.0000', '0.0000')).toBe('n/a')
  })
})

describe('fmtImbalance', () => {
  it('names the first side on a positive delta, at full precision', () => {
    expect(fmtImbalance('0.0001', 'debits', 'credits')).toBe('debits over by 0.0001')
    expect(fmtImbalance('66.3700', 'debits', 'credits')).toBe('debits over by 66.3700')
  })

  it('names the second side on a negative delta, delta unsigned', () => {
    expect(fmtImbalance('-0.0001', 'assets', 'liabilities and equity')).toBe(
      'liabilities and equity over by 0.0001',
    )
  })
})

describe('fmtStat', () => {
  it('trims trailing fractional zeros only', () => {
    expect(fmtStat('95.5000')).toBe('95.5')
    expect(fmtStat('11.0000')).toBe('11')
    expect(fmtStat('100')).toBe('100')
    expect(fmtStat('0.0000')).toBe('0')
  })

  it('renders null as empty', () => {
    expect(fmtStat(null)).toBe('')
  })
})
