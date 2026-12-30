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
  function page(key, label, tab) {
    const name = prefix + key
    const meta = routes.find(route => route.name === name)?.meta
    if (!meta || (meta.requiresAdmin && !auth.isAdmin) || auth.groupPermissions[meta.permission] === false) return null
    if (!settingsPageAllowed(name, auth.groupPermissions)) return null
    return { label: label || meta.settingsLabel, icon: meta.settingsIcon, to: tab ? { name, query: { tab } } : { name } }
  }

  function group(label, icon, ...pages) {
    const tabs = pages.filter(Boolean)
    if (!tabs.length) return null
    return { label, icon, tabs, to: tabs[0].to }
  }
  function single(key) {
    const entry = page(key)
    return entry && group(entry.label, entry.icon, entry)
  }

  const integrations = group('Integrationen', 'extension',
    page('integrations', 'Einstellungen'), page('integrations', 'Verbindungen', 'management'), page('mcp'))
  const overview = page('agents', admin ? 'Rechteübersicht' : 'Integrationsübersicht', 'integrations')
  const sections = admin ? [
    group('Allgemein', 'settings', page('general'), page('appearance'), page('appearance', 'Themes', 'themes'), page('notifications')),
    group('Benutzer & Zugriff', 'group', page('users'), page('groups'), page('login-providers')),
    group('Nutzung & Limits', 'analytics', page('token-usage'), page('instance-limits')),
    single('providers'),
    single('model-defaults'),
    single('computers'),
    group('Agenten', 'smart_toy', page('agents', 'Einstellungen'), page('agents', 'Agentenprofile', 'management'), page('personas'), overview),
    single('tools'),
    integrations,
    single('skills'),
    single('session-templates'),
    group('Kommunikation', 'forum', page('channels'), page('relay'))
  ] : [
    group('Allgemein', 'settings', page('general'), page('debug-access')),
    single('voice'),
    single('personalization'),
    group('Modelle & Nutzung', 'stars', page('model-defaults'), page('providers'), page('token-usage')),
    group('Agenten', 'smart_toy', page('agents', 'Agentenprofile'), page('skills'), page('session-templates'), overview),
    single('tools'),
    single('execution-agents'),
    integrations,
    single('memory'),
    single('channels')
  ]
  return sections.filter(Boolean)
}
