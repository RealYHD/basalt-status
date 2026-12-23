/**
 * Basalt Status — desktop half (statusbar chip).
 *
 * Polls the plugin's gateway backend (ctx.rest → /api/plugins/basalt-status/)
 * while the focused turn is busy, and once the wait passes the show-after
 * threshold renders *why* the local Basalt engine is slow: slot contention,
 * conversation-cache restore, prompt reading, or model wake. The backend
 * short-circuits to a cheap file read when no call is in flight, so idle
 * polling costs the engine nothing.
 *
 * The cause tracking itself lives agent-side (per-call hooks stamp a small
 * registry); this half is a dumb renderer. It never touches the transcript,
 * never edits Hermes source, and hides itself on any error.
 *
 * Install: <hermes home>/desktop-plugins/basalt-status/plugin.js, or ship it
 * as the unified package half at <hermes home>/plugins/basalt-status/desktop/
 * plugin.js. Reload with ⌘K → "Reload desktop plugins".
 */

import { cn, host, Tip, usePluginI18n, useValue, useQuery } from '@hermes/plugin-sdk'
import { jsx } from 'react/jsx-runtime'

const ID = 'basalt-status'
const SHOW_AFTER_MS = 2000
const POLL_MS = 1000
const CAUSES = ['queued', 'restoring', 'reading', 'waking']

function StatusChip({ rest }) {
  const t = usePluginI18n(ID)
  const focusedSessionId = useValue(host.state.focusedSessionId)
  const activeSessionId = useValue(host.state.activeSessionId)
  const busy = useValue(host.state.busy)
  const sessionId = focusedSessionId || activeSessionId
  // Poll only while the focused chat is working (or when `busy` is missing on
  // an older SDK — then poll always; the backend is cheap when idle).
  const polling = Boolean(sessionId) && busy !== false

  const { data } = useQuery({
    queryKey: [ID, 'wait-state', sessionId],
    queryFn: () => rest(`/wait-state?session_id=${encodeURIComponent(sessionId || '')}`),
    enabled: polling,
    refetchInterval: polling ? POLL_MS : false,
    retry: 0,
    staleTime: 0,
  })

  if (!polling || !data || !data.in_flight || !data.cause) return null
  if (!CAUSES.includes(data.cause)) return null
  const elapsedMs = Number(data.elapsed_ms || 0)
  if (elapsedMs < SHOW_AFTER_MS) return null
  const seconds = Math.max(1, Math.round(elapsedMs / 1000))

  return jsx(Tip, {
    label: t('tooltip', data.detail || {}),
    children: jsx('span', {
      className: cn(
        'inline-flex h-full items-center gap-1 px-1.5 text-[0.6875rem]',
        'text-(--ui-text-tertiary)',
      ),
      children: `${t(data.cause)} · ${t('seconds', seconds)}`,
    }),
  })
}

export default {
  id: ID, // must match the folder name
  name: 'Basalt Status',
  description: 'Names why the local Basalt engine is slow during a wait.',
  register(ctx) {
    // Ship our own strings; `usePluginI18n` resolves them against the active
    // locale, falling back to `en`, then the raw key.
    ctx.i18n.register({
      en: {
        queued: 'provider is currently busy',
        restoring: 'restoring conversation',
        reading: 'provider is reading transcript',
        waking: 'waking model',
        seconds: (n) => `${n}s`,
        tooltip: (d) => {
          const parts = [
            `queue ${d.queued ?? 0}`,
            `running ${d.running ?? 0}`,
            `reading ${d.reading_slots ?? 0}`,
            `generating ${d.generating_slots ?? 0}`,
          ]
          if (d.prefill_ratio != null) parts.push(`prefill ${Math.round(d.prefill_ratio * 100)}%`)
          if (d.model) parts.push(String(d.model))
          return parts.join(' · ')
        },
      },
    })

    const rest = (path, opts) => ctx.rest(path, opts)
    ctx.register({
      id: 'chip',
      area: 'statusBar.right',
      order: 130,
      render: () => jsx(StatusChip, { rest }),
    })
  },
}