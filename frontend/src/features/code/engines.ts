/** Which coding engines a computer offers. Pure: no React, no IO. */
import type { CodeDevice, CodeEngine } from './api'

export const CODE_ENGINES: readonly CodeEngine[] = ['claude', 'antigravity', 'opencode']

export function supportsEngine(d: CodeDevice | undefined, engine: CodeEngine): boolean {
  if (!d) return false
  if (engine === 'antigravity') return Boolean(d.engines_known && d.engines?.includes('antigravity'))
  if (engine === 'opencode') return Boolean(d.opencode_supported && d.engines_known && d.engines?.includes('opencode'))
  return !d.engines_known || Boolean(d.engines?.includes('claude'))
}
