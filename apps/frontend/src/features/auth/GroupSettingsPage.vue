<template>
  <div v-if="users.loadFailed" class="text-body2 app-muted" role="status">
    Gruppen und Mitglieder konnten nicht geladen werden.
    <q-btn flat dense no-caps color="primary" label="Erneut laden" @click="load" />
  </div>
  <div v-else-if="!users.loaded || users.loading" role="status" class="app-muted">Gruppen werden geladen …</div>
  <router-view v-else-if="route.name !== 'admin-groups'" :key="route.fullPath" />
  <section v-else>
    <header class="settings-section-header">
      <div>
        <h2 class="text-h6 text-weight-bold q-my-none">Gruppen</h2>
        <p class="text-body2 app-muted q-mb-none q-mt-xs">Berechtigungen festlegen und Mitglieder zuordnen.</p>
      </div>
      <q-btn color="primary" unelevated no-caps no-wrap icon="group_add" label="Gruppe anlegen"
        :disable="Boolean(removingId)" :to="{ name: 'admin-group-create' }" />
    </header>
    <q-list separator class="app-surface rounded-borders">
      <q-item v-for="group in visibleGroups" :key="group.id" class="q-py-md">
        <q-item-section>
          <q-item-label class="settings-list-name text-weight-medium">{{ group.name }}</q-item-label>
          <q-item-label caption>
            {{ group.members.length }} {{ group.members.length === 1 ? 'Mitglied' : 'Mitglieder' }}
            <template v-if="group.id === 'admin'"> · Administratorrechte</template>
            <template v-else-if="group.id === 'user'"> · Standard für neue Konten</template>
          </q-item-label>
          <q-item-label caption>{{ summary(group.permissions) }}</q-item-label>
        </q-item-section>
        <q-item-section side>
          <div class="row items-center no-wrap">
            <q-btn flat round dense color="primary" :icon="group.id === 'admin' ? 'manage_accounts' : 'edit'"
              :aria-label="`Gruppe ${group.name} verwalten`" :disable="Boolean(removingId)"
              :to="{ name: 'admin-group-edit', params: { groupId: group.id } }" />
            <q-btn flat round dense icon="more_vert" :aria-label="`Aktionen für ${group.name}`" :disable="Boolean(removingId)">
              <AppMenu>
                <q-list>
                  <q-item clickable v-close-popup :to="{ name: 'admin-group-create', query: { copy: group.id } }">
                    <q-item-section avatar><q-icon name="content_copy" /></q-item-section>
                    <q-item-section>Duplizieren</q-item-section>
                  </q-item>
                  <q-item v-if="group.id !== 'admin' && group.id !== 'user'" clickable v-close-popup
                    class="text-negative" :disable="group.members.length > 0" @click="removeGroup(group)">
                    <q-item-section avatar><q-icon name="delete_outline" /></q-item-section>
                    <q-item-section>
                      <q-item-label>Löschen</q-item-label>
                      <q-item-label v-if="group.members.length" caption>Weise zuerst alle Mitglieder anderen Gruppen zu.</q-item-label>
                    </q-item-section>
                  </q-item>
                </q-list>
              </AppMenu>
            </q-btn>
          </div>
        </q-item-section>
      </q-item>
    </q-list>
  </section>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useConfirm } from 'src/composables/confirm'
import AppMenu from 'src/shared/ui/AppMenu.vue'
import { withRemovalNotice } from 'src/utils/notifications'
import { useUsersStore } from 'stores/users'

const route = useRoute()
const users = useUsersStore()
const { confirm } = useConfirm()
const removingId = ref(null)
const visibleGroups = computed(() => users.groupsWithMembers.filter(group => group.id !== removingId.value))

function summary(permissions) {
  const flags = Object.values(permissions).filter(value => typeof value === 'boolean')
  const count = ids => ids === null ? 'alle' : ids.length || 'keine'
  return `${flags.filter(Boolean).length} von ${flags.length} Rechten · Provider: ${count(permissions.providers)} · Profile: ${count(permissions.profiles)} · Integrationen: ${count(permissions.integrations)}`
}

async function removeGroup(group) {
  if (removingId.value || group.members.length) return
  if (!await confirm(`Gruppe „${group.name}“ endgültig löschen?`, 'Gruppe löschen', { okLabel: 'Löschen' })) return
  removingId.value = group.id
  try {
    await withRemovalNotice(() => users.removeGroup(group.id), { success: 'Gruppe gelöscht' })
  } catch {
    // The central API interceptor displays the error; the group becomes visible again.
  } finally {
    removingId.value = null
  }
}

function load() {
  return users.fetchAll().catch(() => { /* Central API toast and inline retry. */ })
}

watch(() => route.fullPath, load, { immediate: true })
</script>
