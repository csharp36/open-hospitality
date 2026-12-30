import i18n from 'i18next'
import { initReactI18next } from 'react-i18next'

import commonEn from './locales/en/common.json'
import navEn from './locales/en/nav.json'
import kioskEn from './locales/en/kiosk.json'
import navEnGB from './locales/en-GB/nav.json'
import navEnAU from './locales/en-AU/nav.json'
import commonEs from './locales/es/common.json'
import navEs from './locales/es/nav.json'
import kioskEs from './locales/es/kiosk.json'
import commonFr from './locales/fr/common.json'
import navFr from './locales/fr/nav.json'
import kioskFr from './locales/fr/kiosk.json'
import commonDe from './locales/de/common.json'
import navDe from './locales/de/nav.json'
import kioskDe from './locales/de/kiosk.json'

export const resources = {
  en: {
    common: commonEn,
    nav: navEn,
    kiosk: kioskEn,
  },
  'en-GB': {
    nav: navEnGB,
  },
  'en-AU': {
    nav: navEnAU,
  },
  es: {
    common: commonEs,
    nav: navEs,
    kiosk: kioskEs,
  },
  fr: {
    common: commonFr,
    nav: navFr,
    kiosk: kioskFr,
  },
  de: {
    common: commonDe,
    nav: navDe,
    kiosk: kioskDe,
  },
} as const

if (!i18n.isInitialized) {
  void i18n.use(initReactI18next).init({
    resources,
    lng: 'en',
    fallbackLng: 'en',
    supportedLngs: [
      'en', 'en-US', 'en-CA', 'en-GB', 'en-AU', 'en-NZ',
      'es', 'es-US', 'es-MX',
      'fr', 'fr-CA', 'fr-FR',
      'de', 'de-DE', 'de-AT', 'de-CH',
    ],
    load: 'all',
    nonExplicitSupportedLngs: true,
    defaultNS: 'common',
    ns: ['common', 'nav', 'kiosk'],
    interpolation: {
      escapeValue: false,
    },
  })
}

export default i18n
