import { adminRoutes, settingsRoutes } from './routes'

export const settingsSectionKey = Symbol('settingsSection')

export function settingsPageAllowed(name, rights) {
  if (name === 'settings-execution-agents') return rights.personalComputers !== false || rights.integratedComputer !== false
  // Shared servers may still require the user's own sign-in.
  if (name === 'settings-mcp') return rights.personalMcp !== false || rights.integrations?.length !== 0
  return true
}

export function settingsNavigation(admin, auth) {
  const routes = admin ? adminRoutes : settingsRoutes
  const prefix = admin ? 'admin-' : 'settings-'
  function page(key, { label, tab, icon } = {}) {
    const name = prefix + key
    const meta = routes.find(route => route.name === name)?.meta
    if (!meta || (meta.requiresAdmin && !auth.isAdmin) || auth.groupPermissions[meta.permission] === false) return null
    if (!settingsPageAllowed(name, auth.groupPermissions)) return null
    return { label: label || meta.settingsLabel, icon: icon || meta.settingsIcon, to: tab ? { name, query: { tab } } : { name } }
  }

  function group(label, icon, description, ...pages) {
    const tabs = pages.filter(Boolean)
    if (!tabs.length) return null
    return { label, icon, description, tabs, to: tabs[0].to }
  }
  function single(key) {
    const entry = page(key)
    return entry && group(entry.label, entry.icon, '', entry)
  }

  const integrations = group('Integrationen', 'extension', 'Externe Dienste für zusätzliche Agent-Funktionen verwalten.',
    page('integrations', { label: 'Einstellungen', icon: 'settings' }),
    page('integrations', { label: 'Verbindungen', icon: 'link', tab: 'management' }), page('mcp'))
  const overview = page('agents', {
    label: admin ? 'Rechteübersicht' : 'Integrationsübersicht', icon: admin ? 'security' : 'extension', tab: 'integrations'
  })
  const sections = admin ? [
    group('Allgemein', 'settings', 'Grundeinstellungen, Darstellung und Benachrichtigungen der Instanz anpassen.',
      page('general'), page('appearance'), page('appearance', { label: 'Themes', icon: 'style', tab: 'themes' }), page('notifications')),
    group('Benutzer & Zugriff', 'group', 'Benutzerkonten, Gruppen und Anmeldeanbieter verwalten.',
      page('users'), page('groups'), page('login-providers')),
    group('Nutzung & Limits', 'analytics', 'Tokenverbrauch prüfen und Grenzen für die Instanz festlegen.',
      page('token-usage'), page('instance-limits')),
    single('providers'),
    single('model-defaults'),
    single('computers'),
    group('Agenten', 'smart_toy', 'Globale Agentenprofile und Personas verwalten und ihre Berechtigungen prüfen.',
      page('agents', { label: 'Einstellungen', icon: 'settings' }),
      page('agents', { label: 'Agentenprofile', tab: 'management' }), page('personas'), overview),
    single('tools'),
    integrations,
    single('skills'),
    single('session-templates'),
    group('Kommunikation', 'forum', 'Kanäle und Weiterleitungen über MatoLoop Relay verwalten.', page('channels'), page('relay'))
  ] : [
    group('Allgemein', 'settings', 'Persönliche Grundeinstellungen und den Debug-Zugang verwalten.',
      page('general'), page('debug-access')),
    single('voice'),
    single('personalization'),
    group('Modelle & Nutzung', 'stars', 'Modelle und Provider verwalten und den eigenen Tokenverbrauch prüfen.',
      page('model-defaults'), page('providers'), page('token-usage')),
    group('Agenten', 'smart_toy', 'Eigene Agenten und ihre Arbeitsweise anpassen.',
      page('agents', { label: 'Agentenprofile' }), page('skills'), page('session-templates'), overview),
    single('tools'),
    single('execution-agents'),
    integrations,
    single('memory'),
    single('channels')
  ]
  return sections.filter(Boolean)
}
