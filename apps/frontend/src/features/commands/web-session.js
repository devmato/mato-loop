import { isNavigationFailure, NavigationFailureType } from 'vue-router'
import { Dialog } from 'quasar'
import { sessionDisplayTitle } from '../chat/session-groups'
import { api } from 'src/boot/axios'

const sessionIdPattern = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/iu
const actions = {
  work: async ({ stillHere }) => {
    const { data } = await api.get('/sessions/work')
    if (stillHere()) Dialog.create({ title: 'Aufgaben', message: data, ok: 'Schließen' })
  },
  personal: ({ router }) => router.push({ name: 'chat', query: { personal: null } }),
  new: ({ router, projectId }) => router.push({ name: 'chat', query: { ...(projectId ? { project: projectId } : {}), new: '1' } }),
  sessions: ({ search }) => search.openDialog(),
  use: ({ router }, id) => router.push({ name: 'chat', query: { session: id.toLowerCase() } }),
  current: ({ chat, notify }) => notify(chat.current
    ? `Aktuelle Session: ${sessionDisplayTitle(chat.current.title, chat.current.id, chat.personalChatSessionId)} (${chat.current.id})` : 'Keine Session ausgewählt.'),
  stop: ({ chat, notify }) => chat.running ? chat.stop() : notify('Keine laufende Antwort.'),
  help: ({ showHelp }) => showHelp()
}

export function parseWebSessionCommand(text) {
  const match = /^\/([a-z]+)(?:\s+([\s\S]*))?$/iu.exec(text.trim())
  const name = match?.[1].toLowerCase()
  return Object.hasOwn(actions, name) ? { name, argument: match[2] || '' } : null
}

export async function runWebSessionCommand({ name, argument }, context) {
  if (name === 'use' ? !sessionIdPattern.test(argument) : Boolean(argument)) {
    context.notify(name === 'use' ? 'Nutze /use <vollständige Session-ID>.' : `/${name} erwartet keine Argumente.`, 'warning')
    return false
  }
  const result = await actions[name](context, argument)
  return !isNavigationFailure(result) || isNavigationFailure(result, NavigationFailureType.duplicated)
}
