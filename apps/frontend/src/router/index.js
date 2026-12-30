import { defineRouter } from '#q-app/wrappers'
import { createMemoryHistory, createRouter, createWebHistory, START_LOCATION } from 'vue-router'

import routes from './routes'
import { settingsPageAllowed } from 'src/features/settings/navigation'
import { useAuthStore } from 'stores/auth'

export default defineRouter(() => {
  const createHistory = process.env.SERVER ? createMemoryHistory : createWebHistory

  const router = createRouter({
    history: createHistory(process.env.VUE_ROUTER_BASE),
    routes,
    scrollBehavior: () => ({ left: 0, top: 0 })
  })

  router.beforeEach(async (to, from) => {
    const auth = useAuthStore()
    if (!auth.statusLoaded) await auth.fetchStatus()
    if (to.meta.public) {
      if (to.name === 'login' && auth.authenticated) return { name: 'chat' }
      return true
    }
    if (!auth.authenticated) return { name: 'login', query: { redirect: to.fullPath } }
    if (to.name === 'chat' && (from === START_LOCATION || (from.name === 'login' && from.query.redirect === to.fullPath))) {
      to.meta.restoreSessionTabs = true
    }
    if (to.meta.requiresAdmin && !auth.isAdmin) return { name: 'settings-personalization' }
    if (to.meta.permission && auth.groupPermissions[to.meta.permission] === false) return { name: 'settings-personalization' }
    if (to.matched.some(record => !settingsPageAllowed(record.name, auth.groupPermissions))) {
      return { name: 'settings-personalization' }
    }
    return true
  })

  return router
})
