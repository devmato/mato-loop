import { unifiedMergeView } from '@codemirror/merge'

export const diffOptions = { collapseUnchanged: { margin: 3, minSize: 8 }, diffConfig: { timeout: 100 } }
export const unifiedDiff = original => unifiedMergeView({ original, mergeControls: false, ...diffOptions })
