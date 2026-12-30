import i18n from 'i18next'
import { initReactI18next } from 'react-i18next'

import commonEn from './locales/en/common.json'
import navEn from './locales/en/nav.json'
import kioskEn from './locales/en/kiosk.json'

export const resources = {
  en: {
    common: commonEn,
    nav: navEn,
    kiosk: kioskEn,
  },
} as const

if (!i18n.isInitialized) {
  void i18n.use(initReactI18next).init({
    resources,
    lng: 'en',
    fallbackLng: 'en',
    defaultNS: 'common',
    ns: ['common', 'nav', 'kiosk'],
    interpolation: {
      escapeValue: false,
    },
  })
}

export default i18n
