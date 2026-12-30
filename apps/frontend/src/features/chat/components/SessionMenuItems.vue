<template>
  <template v-if="session.title != null">
    <SidebarNavItem v-if="tabsEnabled && !inTab" icon="tab" label="In neuem Tab öffnen" v-close-popup @click="openKeptSession(session)" />
    <SidebarNavItem
      v-if="showPin" icon="push_pin"
      :label="session.pinned ? 'Nicht mehr anheften' : 'Anheften'"
      :disable="pinningSessionId === session.id" v-close-popup @click="toggleSessionPinned(session)"
    />
    <SidebarNavItem icon="edit" label="Umbenennen" v-close-popup @click="openRenameDialog(session)" />
    <SidebarNavItem v-if="auth.groupPermissions?.projects !== false" icon="drive_file_move" label="Verschieben" v-close-popup @click="openMoveDialog(session)" />
    <SessionCopyItems v-if="session.id" :session-id="session.id" :project-id="session.projectId" />
    <q-separator class="q-my-xs" />
    <SidebarNavItem icon="archive" label="Archivieren" v-close-popup @click="archiveSession(session)" />
    <SidebarNavItem icon="delete_outline" label="Löschen" v-close-popup class="text-negative" @click="removeSession(session)" />
  </template>
  <q-item v-else><q-item-section>Session wird geladen …</q-item-section></q-item>
</template>

<script setup>
import { inject } from 'vue'
import { useAuthStore } from 'stores/auth'
import SidebarNavItem from 'src/shared/ui/SidebarNavItem.vue'
import SessionCopyItems from './SessionCopyItems.vue'
import { useSessionTabNavigation } from '../useSessionTabs'

const auth = useAuthStore()
const { enabled: tabsEnabled, openKeptSession } = useSessionTabNavigation()
const { pinningSessionId, toggleSessionPinned, openRenameDialog, openMoveDialog, archiveSession, removeSession } = inject('sessionActions')

defineProps({
  session: { type: Object, required: true },
  inTab: Boolean,
  showPin: Boolean
})
</script>
