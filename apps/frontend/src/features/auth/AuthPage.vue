<template>
  <q-layout view="hHh lpR fFf" class="auth-shell">
    <q-page-container>
      <q-page class="column flex-center q-pa-lg">
        <q-card flat class="app-surface auth-card">
          <q-card-section class="text-center q-pb-none">
            <AppLogo :size="64" />
            <h1 class="text-h5 text-weight-bold q-mb-xs">{{ appearance.appName }}</h1>
            <p v-if="appearance.description" class="app-muted q-mt-none">{{ appearance.description }}</p>
            <p class="app-muted q-mt-none">
              {{ auth.setupRequired ? 'Richte deinen lokalen Benutzer ein.' : 'Melde dich in deinem Workspace an.' }}
            </p>
          </q-card-section>
          <q-form @submit.prevent="submit">
            <q-card-section class="q-gutter-md">
              <q-input dense v-model="username" outlined label="Benutzername" autocomplete="username" autofocus />
              <q-input dense
                v-model="password"
                outlined
                type="password"
                label="Passwort"
                :hint="auth.setupRequired ? 'Mindestens 10 Zeichen' : undefined"
                :autocomplete="auth.setupRequired ? 'new-password' : 'current-password'"
              />
            </q-card-section>
            <q-card-actions align="right" class="q-pa-md q-pt-none">
              <q-btn
                type="submit"
                color="primary"
                unelevated
                no-caps
                :loading="loading"
                :label="auth.setupRequired ? `${appearance.appName} einrichten` : 'Anmelden'"
              />
            </q-card-actions>
          </q-form>
          <template v-if="!auth.setupRequired && externalProviders.length">
            <q-separator class="q-mx-md" />
            <q-card-section>
              <q-btn
                outline
                no-caps
                v-for="provider in externalProviders"
                :key="provider.id"
                class="full-width q-mb-sm"
                color="primary"
                :href="signInUrl(provider)"
              >
                <svg v-if="provider.type === 'entra'" class="q-mr-sm" width="18" height="18" viewBox="0 0 23 23" aria-hidden="true" focusable="false">
                  <path fill="#f25022" d="M0 0h11v11H0z" />
                  <path fill="#7fba00" d="M12 0h11v11H12z" />
                  <path fill="#00a4ef" d="M0 12h11v11H0z" />
                  <path fill="#ffb900" d="M12 12h11v11H12z" />
                </svg>
                <span>Mit {{ provider.name }} anmelden</span>
              </q-btn>
            </q-card-section>
          </template>
          <q-banner v-if="authError" rounded dense class="q-ma-md bg-negative text-white">
            {{ authError }}
          </q-banner>
          <q-card-actions v-if="device" align="center">
            <q-btn flat no-caps icon="dns" label="Serververbindung" @click="device.open({ screen: 'settings' })" />
          </q-card-actions>
        </q-card>
      </q-page>
    </q-page-container>
  </q-layout>
</template>

<script setup>
import { device } from 'src/mobile/client'
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import AppLogo from 'src/shared/ui/AppLogo.vue'
import { useAppearanceStore } from 'src/features/settings/appearance-store'
import { useAuthStore } from 'stores/auth'

defineOptions({ name: 'AuthPage' })

const auth = useAuthStore()
const appearance = useAppearanceStore()
const route = useRoute()
const router = useRouter()
const username = ref('')
const password = ref('')
const loading = ref(false)
const externalProviders = ref([])
function signInUrl(provider) {
  const redirect = typeof route.query.redirect === 'string' ? route.query.redirect : '/'
  return `${provider.signInUrl}?redirect=${encodeURIComponent(redirect)}`
}
const authError = computed(() => ({
  'auth.externalAccountUnavailable': 'Dieses externe Konto ist keinem aktiven MatoLoop-Konto zugeordnet.',
  'auth.externalIdentityConflict': 'Dieses externe Konto ist bereits einem anderen Konto zugeordnet.',
  'auth.externalLoginFailed': 'Die Anmeldung mit dem externen Anbieter konnte nicht abgeschlossen werden.'
}[route.query.authError] || ''))

onMounted(async () => {
  try {
    const providers = await auth.fetchOptions()
    externalProviders.value = providers.filter((provider) => provider.id !== 'local')
  } catch {
    // The central API interceptor displays the error as a toast.
  }
})

async function submit() {
  loading.value = true
  try {
    const credentials = { username: username.value, password: password.value }
    if (auth.setupRequired) await auth.setup(credentials)
    else await auth.login(credentials)
    await router.replace(route.query.redirect || '/')
  } catch {
    // The central API interceptor displays the error as a toast.
  } finally {
    loading.value = false
  }
}
</script>
