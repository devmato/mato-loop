import { ref } from 'vue'
import { useQuasar } from 'quasar'
import { useConfirm } from 'src/composables/confirm'
import { useAuthStore } from 'stores/auth'
import { useUsersStore } from 'stores/users'

export function computerWarning(before, after) {
  return ['personalComputers', 'integratedComputer'].some(key => before[key] && !after[key])
    ? ' Computerverbindungen werden getrennt. Ungespeicherte Arbeit kann verloren gehen.' : ''
}

export function useGroupAssignment() {
  const users = useUsersStore()
  const auth = useAuthStore()
  const $q = useQuasar()
  const { confirm } = useConfirm()
  const assigningId = ref(null)

  async function assignGroup(user, groupId) {
    const group = users.groups.find(item => item.id === groupId)
    const previous = users.groups.find(item => item.id === user.groupId)
    if (assigningId.value || !group || !previous || groupId === user.groupId) return
    const effect = groupId === 'admin' ? 'Das Konto erhält Administratorrechte.'
      : user.groupId === 'admin' ? 'Das Konto verliert seine Administratorrechte. Ein vorhandener Debug-Zugang wird ungültig.'
        : 'Die Rechte der neuen Gruppe ersetzen die bisherigen Rechte.'
    if (!await confirm(
      `„${user.username}“ von „${previous.name}“ nach „${group.name}“ verschieben? ${effect}` +
        computerWarning(previous.permissions, group.permissions),
      'Gruppe wechseln', { okLabel: 'Zuweisen', okColor: 'primary' }
    )) return
    assigningId.value = user.id
    try {
      await users.update(user.id, { group_id: groupId })
      $q.notify({ type: 'positive', message: 'Gruppe zugewiesen' })
      if (user.id === auth.userId) await auth.fetchMe()
    } catch {
      // The central API interceptor displays failures. Only confirmed updates change membership.
    } finally {
      assigningId.value = null
    }
  }

  return { assigningId, assignGroup }
}
