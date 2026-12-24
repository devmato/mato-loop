<template>
  <SidebarNavItem icon="link" label="Session-Link kopieren" v-close-popup @click="copy(true)" />
  <SidebarNavItem icon="content_copy" label="Session-ID kopieren" v-close-popup @click="copy(false)" />
</template>

<script setup>
import { ClosePopup as vClosePopup, copyToClipboard, useQuasar } from 'quasar'
import { useRouter } from 'vue-router'
import { serverOrigin } from 'src/mobile/client'
import SidebarNavItem from 'src/shared/ui/SidebarNavItem.vue'
import { sessionTabTarget } from '../session-tabs-store'

const props = defineProps({ sessionId: { type: String, required: true }, projectId: String })
const router = useRouter()
const $q = useQuasar()

async function copy(link) {
  const label = link ? 'Session-Link' : 'Session-ID'
  try {
    const text = link ? new URL(router.resolve(sessionTabTarget(props)).href, serverOrigin()).href : props.sessionId
    await copyToClipboard(text)
    $q.notify({ type: 'positive', message: `${label} kopiert.` })
  } catch {
    $q.notify({ type: 'negative', message: `${label} konnte nicht kopiert werden.` })
  }
}
</script>
