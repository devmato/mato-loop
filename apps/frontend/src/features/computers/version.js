export function agentVersionLabel(version, referenceVersion) {
  const pattern = /^(\d{4}-\d{2}-\d{2})-[0-9a-f]{8}(-dirty)?$/
  const agent = pattern.exec(version || '')
  const reference = pattern.exec(referenceVersion || '')
  if (agent?.[2]) return 'Lokal verändert'
  if (!agent || !reference) return 'Stand unbekannt'
  if (reference[2]) return 'Abweichender Stand · MatoLoop lokal verändert'
  if (version === referenceVersion) return 'Versionen stimmen überein'
  if (agent[1] < reference[1]) return 'Abweichender Stand · älterer Commit'
  if (agent[1] > reference[1]) return 'Abweichender Stand · neuerer Commit'
  return 'Abweichender Stand'
}
