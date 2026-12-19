import { Platform } from 'quasar'
import { boot } from 'quasar/wrappers'
import { applyBranding, useAppearanceStore } from 'src/features/settings/appearance-store'
import { mobile } from 'src/mobile/client'

export default boot(async ({ store }) => {
  if (mobile && Platform.is.iphone) {
    const viewport = document.querySelector('meta[name="viewport"]')
    viewport.content += ', viewport-fit=cover'
  }
  const appearance = useAppearanceStore(store)
  try {
    await appearance.fetchAppearance()
  } catch {
    // Keep bundled defaults available when the backend cannot be reached.
  }
  applyBranding(appearance)
})
