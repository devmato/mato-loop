<template>
  <q-card flat class="app-surface">
    <q-card-section>
      <p class="text-body2 app-muted">Jedes Konto gehört genau einer Gruppe an. Ein Wechsel gilt sofort nach deiner Bestätigung.</p>
      <AppSelect
        v-if="candidates.length" :model-value="null" outlined use-input :input-debounce="0"
        label="Mitglied hinzufügen" :options="options" :disable="Boolean(assigningId)"
        @filter="filterUsers" @update:model-value="option => assignGroup(option.user, group.id)"
      >
        <template #no-option><q-item><q-item-section>Kein passendes Konto</q-item-section></q-item></template>
      </AppSelect>
      <div v-else class="app-muted">Alle Konten gehören bereits dieser Gruppe an.</div>
    </q-card-section>
    <q-list v-if="group.members.length" separator>
      <q-item v-for="member in group.members" :key="member.id">
        <q-item-section>
          <q-item-label class="settings-list-name text-weight-medium">{{ member.username }}</q-item-label>
          <q-item-label v-if="!member.isActive" caption>Deaktiviert</q-item-label>
          <q-item-label v-else-if="member.id === auth.userId" caption>Du</q-item-label>
        </q-item-section>
        <q-item-section side>
          <q-btn flat no-caps no-wrap color="primary" label="Verschieben" icon-right="arrow_drop_down"
            :aria-label="`${member.username} in andere Gruppe verschieben`" :loading="assigningId === member.id" :disable="Boolean(assigningId)">
            <AppMenu>
              <q-list>
                <q-item-label header>Zielgruppe</q-item-label>
                <q-item v-for="target in targets" :key="target.id" clickable v-close-popup @click="assignGroup(member, target.id)">
                  <q-item-section class="settings-list-name">{{ target.name }}</q-item-section>
                </q-item>
              </q-list>
            </AppMenu>
          </q-btn>
        </q-item-section>
      </q-item>
    </q-list>
    <q-card-section v-else class="app-muted">Noch keine Mitglieder.</q-card-section>
  </q-card>
</template>

<script setup>
import { computed, ref } from 'vue'
import { useAuthStore } from 'stores/auth'
import { useUsersStore } from 'stores/users'
import AppMenu from 'src/shared/ui/AppMenu.vue'
import AppSelect from 'src/shared/ui/AppSelect.vue'
import { useGroupAssignment } from './useGroupAssignment'

const props = defineProps({ group: { type: Object, required: true } })
const users = useUsersStore()
const auth = useAuthStore()
const { assigningId, assignGroup } = useGroupAssignment()
const targets = computed(() => users.groups.filter(item => item.id !== props.group.id))
const candidates = computed(() => users.items.filter(user => user.groupId !== props.group.id).map(user => ({
  user, value: user.id, label: user.username,
  caption: [targets.value.find(item => item.id === user.groupId)?.name, user.isActive ? '' : 'Deaktiviert'].filter(Boolean).join(' · ')
})))
const search = ref('')
const options = computed(() => candidates.value.filter(option => option.label.toLowerCase().includes(search.value)))

function filterUsers(value, update) {
  update(() => { search.value = value.trim().toLowerCase() })
}
</script>
