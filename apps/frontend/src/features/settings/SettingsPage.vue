<template>
  <AppPage
    class="settings-page column no-wrap"
    :title="admin ? 'Administration' : 'Einstellungen'"
    :subtitle="admin ? 'Zentrale Verwaltung der MatoLoop-Instanz.' : 'Personalisierung, persönliche Provider, Computer, Integrationen, Kanäle und Funktionen verwalten.'"
  >

    <AppSelect class="settings-category-picker q-mb-md" outlined label="Bereich"
      :model-value="current" :options="navigation" option-value="label" @update:model-value="item => router.push(item.to)">
      <template v-if="current" #prepend><q-icon :name="current.icon" /></template>
    </AppSelect>

    <div class="settings-layout row no-wrap items-stretch col">
      <nav class="settings-category-nav scroll q-py-xs q-pr-md" :aria-label="admin ? 'Administrationsbereiche' : 'Einstellungskategorien'">
        <q-list class="settings-category-list">
          <q-item
            v-for="item in navigation"
            :key="item.label"
            clickable
            v-ripple
            class="q-mb-xs"
            :to="item.to"
            :active="item === current"
            active-class="app-nav-item--active"
          >
            <q-item-section avatar><q-icon :name="item.icon" /></q-item-section>
            <q-item-section>{{ item.label }}</q-item-section>
          </q-item>
        </q-list>
      </nav>

      <q-separator vertical class="settings-category-separator q-mr-lg" />

      <main class="settings-category-content col q-pr-sm">
        <q-tabs v-if="tabs.length > 1" :key="current.label" dense no-caps align="left" active-color="primary"
          indicator-color="primary" mobile-arrows outside-arrows class="q-mb-lg" :aria-label="current.label">
          <q-route-tab v-for="tab in tabs" :key="tab.label" :label="tab.label" :to="tab.to" />
        </q-tabs>
        <router-view />
      </main>
    </div>
  </AppPage>
</template>

<script setup>
import { computed, provide } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import AppPage from 'src/shared/ui/AppPage.vue'
import AppSelect from 'src/shared/ui/AppSelect.vue'
import { settingsNavigation, settingsSectionKey } from './navigation'
import { useAuthStore } from 'stores/auth'

defineOptions({ name: 'SettingsPage' })

const { admin } = defineProps({ admin: { type: Boolean, default: false } })
const auth = useAuthStore()
const route = useRoute()
const router = useRouter()
const navigation = computed(() => settingsNavigation(admin, auth))
const current = computed(() => navigation.value.find(item =>
  item.tabs.some(tab => route.matched.some(record => record.name === tab.to.name))
))
provide(settingsSectionKey, current)
// Editors keep the category highlighted but own their toolbar and tabs.
const tabs = computed(() => current.value?.tabs.some(tab => tab.to.name === route.name) ? current.value.tabs : [])
</script>
