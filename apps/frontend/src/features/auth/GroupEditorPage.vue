<template>
  <section>
    <q-toolbar class="settings-detail-toolbar q-px-none q-mb-md">
      <SettingsDetailHeading :title="title" back-label="Zurück zu den Gruppen" :disable="saving" :to="{ name: 'admin-groups' }" />
      <div v-if="!missing && !readOnly && tab === 'rights'" class="settings-scope-actions row items-center q-gutter-xs">
        <q-btn flat no-caps label="Abbrechen" :disable="saving" :to="{ name: 'admin-groups' }" />
        <q-btn unelevated no-caps color="primary" :icon="creating ? 'add' : 'save'" :label="creating ? 'Anlegen' : 'Speichern'"
          :disable="!name.trim() || (!creating && !dirty)" :loading="saving" @click="form.submit()" />
      </div>
    </q-toolbar>
    <q-banner v-if="missing" rounded class="app-surface-tonal">Die Gruppe wurde nicht gefunden.</q-banner>
    <template v-else>
      <SettingsSection v-if="!creating" v-model="tab" aria-label="Gruppe">
        <q-tab name="rights" icon="security" label="Berechtigungen" :disable="saving" />
        <q-tab name="members" icon="group" :label="`Mitglieder (${group.members.length})`" :disable="saving" />
      </SettingsSection>
      <q-form v-if="tab === 'rights'" ref="form" @submit="save">
        <q-card flat class="app-surface">
          <q-card-section>
            <q-input v-if="!systemGroup" v-model="name" outlined dense label="Gruppenname" maxlength="80"
              :disable="saving" :autofocus="creating" :rules="[value => Boolean(value.trim()) || 'Gib einen Gruppennamen ein.']" />
            <div class="text-body2 app-muted">
              <div v-if="readOnly">Die Rechte der Gruppe Admin sind geschützt. Ihre Mitglieder verwalten die Instanz.</div>
              <template v-else>
                <div v-if="copyId">Nur die Rechte von „{{ sourceGroup.name }}“ werden kopiert, nicht die Mitglieder oder Administratorrechte.</div>
                <div v-if="creating">Mitglieder kannst du nach dem Anlegen hinzufügen.</div>
                <div v-if="groupId === 'user'">Neue Konten werden standardmäßig dieser Gruppe zugewiesen.</div>
                Instanz- und Profileinstellungen können die erlaubten Zugriffe weiter einschränken.
              </template>
            </div>
            <q-btn v-if="!creating" flat no-caps color="primary" icon="table_chart" label="Rechteübersicht öffnen"
              class="q-mt-sm" :disable="saving || dirty" :to="{ name: 'admin-agents', query: { tab: 'integrations', groupId } }" />
            <div v-if="!creating && dirty" class="text-caption app-muted">Speichere die Änderungen, um die Rechteübersicht zu öffnen.</div>
          </q-card-section>
          <q-list separator>
            <q-expansion-item
              v-for="section in sections" :key="section.label" :duration="0"
              :icon="section.icon" :label="section.label" :caption="summary(section)"
            >
              <div class="column q-px-md q-pb-md">
                <q-toggle v-for="(label, key) in section.flags" :key="key" v-model="permissions[key]" :label="label" :disable="readOnly || saving" />
                <template v-if="section.resource">
                  <div class="text-subtitle2 q-mt-sm">{{ section.resourceLabel }}</div>
                  <q-toggle
                    v-model="allowAll[section.resource]" label="Alle, auch zukünftige"
                    :aria-label="`${section.resourceLabel}: Alle, auch zukünftige`" :disable="readOnly || saving"
                  />
                  <template v-if="!allowAll[section.resource]">
                    <AppSelect
                      v-if="users.resources[section.resource].length || permissions[section.resource].length"
                      v-model="permissions[section.resource]" outlined multiple use-chips emit-value map-options
                      :options="users.resources[section.resource]" option-value="id" option-label="name"
                      :label="`${section.resourceLabel} auswählen`" :disable="readOnly || saving"
                    />
                    <div v-if="!permissions[section.resource].length" class="text-caption app-muted">Keine freigegeben.</div>
                  </template>
                </template>
              </div>
            </q-expansion-item>
          </q-list>
        </q-card>
      </q-form>
      <q-banner v-else-if="dirty" rounded class="app-surface-tonal">
        Speichere oder verwirf zuerst die geänderten Berechtigungen.
        <template #action><q-btn flat no-caps color="primary" label="Zu den Berechtigungen" @click="tab = 'rights'" /></template>
      </q-banner>
      <GroupMembers v-else :group="group" />
    </template>
  </section>
</template>

<script setup>
import SettingsSection from 'src/features/settings/SettingsSection.vue'
import { computed, reactive, ref } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRoute, useRouter } from 'vue-router'
import { useQuasar } from 'quasar'
import { useUsersStore } from 'stores/users'
import { useConfirm } from 'src/composables/confirm'
import AppSelect from 'src/shared/ui/AppSelect.vue'
import SettingsDetailHeading from 'src/features/settings/SettingsDetailHeading.vue'
import GroupMembers from './GroupMembers.vue'
import { computerWarning } from './useGroupAssignment'

const route = useRoute()
const router = useRouter()
const $q = useQuasar()
const { confirm } = useConfirm()
const users = useUsersStore()
const groupId = route.params.groupId
const creating = route.name === 'admin-group-create'
const copyId = creating && route.query.copy
const group = computed(() => users.groupsWithMembers.find(item => item.id === groupId))
const sourceGroup = copyId ? users.groups.find(item => item.id === copyId) : group.value
const missing = (!creating || copyId) && !sourceGroup
const form = ref(null)
const tab = ref('rights')
const saving = ref(false)
const readOnly = groupId === 'admin'
const systemGroup = readOnly || groupId === 'user'
const title = computed(() => creating ? (copyId ? 'Gruppe duplizieren' : 'Gruppe anlegen') : group.value?.name || 'Gruppe')
const name = ref(copyId && sourceGroup ? Array.from(`Kopie von ${sourceGroup.name}`).slice(0, 80).join('') : sourceGroup?.name || '')
const sections = [
  {
    label: 'Computer', icon: 'computer',
    flags: { personalComputers: 'Eigene Computer verbinden und nutzen', integratedComputer: 'Integrierten Computer nutzen' }
  },
  {
    label: 'Provider und Modelle', icon: 'dns', resource: 'providers', resourceLabel: 'Globale Provider',
    flags: { personalProviders: 'Eigene Provider verwalten', modelDefaults: 'Standardmodelle festlegen' }
  },
  {
    label: 'Agenten und Tools', icon: 'smart_toy', resource: 'profiles', resourceLabel: 'Globale Agentenprofile',
    flags: { personalProfiles: 'Eigene Agentenprofile verwalten', personas: 'Eigene Personas', skills: 'Eigene Skills', toolRules: 'Tool-Regeln anpassen' }
  },
  {
    label: 'Web und Integrationen', icon: 'extension', resource: 'integrations', resourceLabel: 'Globale Integrationen',
    flags: { web: 'Websuche und Webabrufe', personalIntegrations: 'Eigene Integrationen verwalten', personalMcp: 'Eigene MCP-Server verwalten' }
  },
  {
    label: 'Arbeitsbereich', icon: 'work_outline',
    flags: { sessionTemplates: 'Eigene Sessionvorlagen', automations: 'Automationen', projects: 'Projekte', memory: 'Memory', variables: 'Variablen und Secrets' }
  }
]

const permissions = reactive({})
const allowAll = reactive({})
const source = sourceGroup?.permissions || {}
for (const { flags, resource } of sections) {
  for (const key of Object.keys(flags)) permissions[key] = source[key] === true
  if (resource) {
    allowAll[resource] = source[resource] === null
    permissions[resource] = [...(source[resource] || [])]
  }
}

function summary({ flags, resource, resourceLabel }) {
  const keys = Object.keys(flags)
  const enabled = keys.filter((key) => permissions[key]).length
  const text = `${enabled} von ${keys.length} erlaubt`
  if (!resource) return text
  const access = allowAll[resource] ? 'alle' : permissions[resource].length || 'keine'
  return `${text} · ${resourceLabel}: ${access}`
}

const payload = computed(() => {
  const rights = { ...permissions }
  for (const key of Object.keys(allowAll)) if (allowAll[key]) rights[key] = null
  return { name: name.value.trim(), permissions: rights }
})
const saved = ref(JSON.stringify(payload.value))
const dirty = computed(() => saved.value !== JSON.stringify(payload.value))
let original = sourceGroup

function confirmLeave() {
  return !saving.value && (!dirty.value || confirm('Ungespeicherte Änderungen gehen verloren.', 'Änderungen verwerfen?', { okLabel: 'Verwerfen' }))
}
onBeforeRouteLeave(confirmLeave)
onBeforeRouteUpdate(confirmLeave)

async function save() {
  if (readOnly || saving.value || (!creating && !dirty.value)) return
  const count = group.value?.members.length || 0
  if (count && !await confirm(
    `Die Änderungen betreffen ${count} ${count === 1 ? 'Mitglied' : 'Mitglieder'}. Bisherige Zugriffe können entfallen.` +
      computerWarning(original.permissions, permissions),
    'Gruppe ändern', { okLabel: 'Speichern', okColor: 'primary' }
  )) return
  saving.value = true
  let result
  try {
    result = await users.saveGroup(groupId, payload.value, original)
    original = result
    name.value = result.name
    saved.value = JSON.stringify(payload.value)
  } catch {
    // The central API interceptor displays the error; keep the draft open.
    return
  } finally {
    saving.value = false
  }
  $q.notify({ type: 'positive', message: creating ? 'Gruppe angelegt' : 'Gruppe gespeichert' })
  if (creating) await router.replace({ name: 'admin-group-edit', params: { groupId: result.id } })
}
</script>
