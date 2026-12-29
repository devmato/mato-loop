import { defineStore } from 'pinia'
import { api } from 'src/boot/axios'
import { notifyError } from 'src/utils/notifications'

const hexColor = /^#[0-9a-f]{6}$/i

function customThemeStylesheet(theme) {
  function block(selector, colors) {
    const variables = {
      '--q-primary': colors?.primary,
      '--q-secondary': colors?.secondary,
      '--q-accent': colors?.accent,
      '--q-dark': colors?.surface,
      '--q-dark-page': colors?.pageBackground,
      '--q-positive': colors?.positive,
      '--q-negative': colors?.negative,
      '--q-info': colors?.info,
      '--q-warning': colors?.warning,
      '--app-page-bg': colors?.pageBackground,
      '--app-shell-bg': colors?.shellBackground,
      '--app-surface': colors?.surface,
      '--app-text': colors?.text,
      '--app-muted': colors?.muted,
      '--app-code-bg': colors?.codeBackground,
      '--app-code-text': colors?.codeText,
      '--app-code-keyword': colors?.negative,
      '--app-code-string': colors?.info,
      '--app-code-comment': colors?.muted,
      '--app-code-function': colors?.accent,
      '--app-code-number': colors?.primary
    }
    // Server data may supply colors only; the bundle owns every CSS token.
    if (!Object.values(variables).every(value => hexColor.test(value))) {
      throw { error: { code: 'appearance.themeLoadFailed' } }
    }
    Object.assign(variables, {
      '--app-surface-tonal': 'color-mix(in srgb, var(--q-primary) 5%, transparent)',
      '--app-surface-border': 'color-mix(in srgb, var(--app-text) 9%, transparent)',
      '--app-hover': 'color-mix(in srgb, var(--q-primary) 6%, transparent)',
      '--app-active': 'color-mix(in srgb, var(--q-primary) 10%, transparent)',
      '--app-scrollbar-size': '10px',
      '--app-scrollbar-thumb': 'color-mix(in srgb, var(--app-text) 30%, transparent)',
      '--app-scrollbar-thumb-hover': 'color-mix(in srgb, var(--app-text) 46%, transparent)',
      '--app-scrollbar-track': 'transparent'
    })
    return `${selector} {\n${Object.entries(variables).map(([name, value]) => `  ${name}: ${value};`).join('\n')}\n}`
  }
  return `${block(':root', theme.light)}\n\n${block('body.body--dark', theme.dark)}\n`
}

export function applyCustomTheme(theme) {
  const style = document.createElement('style')
  style.textContent = customThemeStylesheet(theme)
  document.getElementById('appearance-theme')?.remove()
  style.id = 'appearance-theme'
  document.head.append(style)
}

export async function applyTheme(url) {
  const previous = document.getElementById('appearance-theme')
  if (previous?.getAttribute('href') === url) {
    document.head.append(previous)
    return
  }
  const link = document.createElement('link')
  link.rel = 'stylesheet'
  link.href = url
  link.media = 'not all'
  await new Promise((resolve, reject) => {
    const timer = setTimeout(failed, 10000)
    function failed() {
      clearTimeout(timer)
      link.remove()
      reject({ error: { code: 'appearance.themeLoadFailed' } })
    }
    link.onload = () => { clearTimeout(timer); resolve() }
    link.onerror = failed
    document.head.append(link)
  })
  previous?.remove()
  link.id = 'appearance-theme'
  link.media = 'all'
}

export function applyBranding(appearance, unreadCount = 0) {
  document.title = unreadCount > 0 ? `(${unreadCount > 99 ? '99+' : unreadCount}) ${appearance.appName}` : appearance.appName
  for (const [name, content] of [['description', appearance.description], ['apple-mobile-web-app-title', appearance.appName]]) {
    document.querySelector(`meta[name="${name}"]`)?.setAttribute('content', content)
  }
  for (const icon of document.querySelectorAll('link[rel="icon"]')) {
    icon.href = unreadCount > 0 && !appearance.customLogo ? '/icons/matoloop-unread.svg' : appearance.logoUrl
    icon.type = appearance.customLogo ? 'image/png' : 'image/svg+xml'
    icon.sizes = 'any'
  }
  const apple = document.querySelector('link[rel="apple-touch-icon"]')
  if (apple) apple.href = appearance.customLogo ? appearance.logoUrl : '/apple-touch-icon.png'
}

export const useAppearanceStore = defineStore('appearance', {
  state: () => ({
    appName: 'MatoLoop', description: 'Deine selbst gehostete AI-Chat- und Agent-Harness',
    logoUrl: '/icons/matoloop.svg', customLogo: false,
    defaultThemeId: 'matoloop', effectiveThemeId: 'matoloop', appliedThemeId: 'matoloop',
    stylesheetUrl: '/themes/matoloop/theme.css', themes: [], themeDefaults: { light: {}, dark: {} },
    loaded: false, loading: false, loadFailed: false, saving: false
  }),
  actions: {
    async assignAppearance(data) {
      Object.assign(this, data)
      try {
        const custom = this.themes.find(theme => theme.custom && theme.id === this.effectiveThemeId)
        if (custom) applyCustomTheme(custom)
        else await applyTheme(this.stylesheetUrl)
        this.appliedThemeId = this.effectiveThemeId
      } catch (error) { notifyError(error) }
    },
    async fetchAppearance() {
      this.loading = true
      this.loadFailed = false
      try {
        const { data } = await api.get('/appearance', { timeout: 5000 })
        await this.assignAppearance(data)
        this.loaded = true
      } catch (error) {
        this.loadFailed = true
        throw error
      } finally { this.loading = false }
    },
    async saveBranding(payload) {
      return this.save(() => api.put('/appearance/branding', payload))
    },
    async saveThemes(payload) {
      return this.save(() => api.put('/appearance/themes', payload))
    },
    async createTheme(payload) {
      return this.save(() => api.post('/appearance/themes/custom', payload))
    },
    async updateTheme(id, payload) {
      return this.save(() => api.put(`/appearance/themes/custom/${id}`, payload))
    },
    async deleteTheme(id) {
      return this.save(() => api.delete(`/appearance/themes/custom/${id}`))
    },
    async uploadLogo(file) {
      const data = new FormData()
      data.append('file', file)
      return this.save(() => api.put('/appearance/logo', data))
    },
    async resetLogo() {
      return this.save(() => api.delete('/appearance/logo'))
    },
    async save(request) {
      this.saving = true
      try {
        const { data } = await request()
        await this.assignAppearance(data)
      } finally { this.saving = false }
    }
  }
})
