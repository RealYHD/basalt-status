/**
 * Basalt Status — desktop half (statusbar chip).
 *
 * Persistent chip: by default it shows the local Basalt engine's slot
 * readiness (e.g. `2/3 local slots ready · 1 queued`); while your call is
 * actually waiting past the show-after threshold it also names *why* the
 * engine is slow — slot contention, conversation-cache restore, prompt
 * reading, or model wake (e.g. `provider is currently busy · 4s · 2/3 local
 * slots ready`).
 *
 * Polls the plugin's gateway backend (ctx.rest → /api/plugins/basalt-status/)
 * once per second; the backend de-duplicates its Basalt reads with a short
 * TTL cache, so extra tabs cost the engine nothing.
 *
 * The cause tracking itself lives agent-side (per-call hooks stamp a small
 * registry); this half is a dumb renderer. It never touches the transcript,
 * never edits Hermes source, and hides itself on any error.
 *
 * Install: <hermes home>/desktop-plugins/basalt-status/plugin.js, or ship it
 * as the unified package half at <hermes home>/plugins/<id>/desktop/plugin.js.
 * After installing, check the in-app toggle under Settings → Plugins (the
 * desktop enable decision is per-device and separate from the gateway's
 * plugins.enabled), then reload the page / app.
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
  const sessionId = focusedSessionId || activeSessionId
  const chipClass = cn(
    'inline-flex h-full items-center gap-1 px-1.5 text-[0.6875rem]',
    'text-(--ui-text-tertiary)',
  )

  // Persistent chip: poll always. The backend de-duplicates engine reads and
  // answers cheaply, so idle polling is not a load on the engine.
  const { data } = useQuery({
    queryKey: [ID, 'wait-state', sessionId],
    queryFn: () => rest(`/wait-state?session_id=${encodeURIComponent(sessionId || '')}`),
    enabled: true,
    refetchInterval: POLL_MS,
    retry: 0,
    staleTime: 0,
  })

  if (!data) return null
  const d = data.detail || {}
  const total = Number(d.slots_total || 0)
  if (!total) {
    return jsx(Tip, {
      label: t('unreachableTip'),
      children: jsx('span', { className: chipClass, children: t('unreachable') }),
    })
  }

  const ready = Number(d.slots_ready ?? 0)
  const queued = Number(d.queued || 0)
  const slotLine =
    queued > 0 ? t('slotsQueued', { ready, total, queued }) : t('slotsReady', { ready, total })

  let text = slotLine
  const waiting =
    data.in_flight && CAUSES.includes(data.cause) && Number(data.elapsed_ms || 0) >= SHOW_AFTER_MS
  if (waiting) {
    const seconds = Math.max(1, Math.round(Number(data.elapsed_ms) / 1000))
    text = `${t(data.cause)} · ${t('seconds', seconds)} · ${slotLine}`
  }

  return jsx(Tip, {
    label: t('tooltip', d),
    children: jsx('span', { className: chipClass, children: text }),
  })
}

export default {
  id: ID, // must match the folder name
  name: 'Basalt Status',
  description: 'Persistent statusbar chip: Basalt slot readiness, plus the cause of a slow wait.',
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
        slotsReady: ({ ready, total }) => `${ready}/${total} local slots ready`,
        slotsQueued: ({ ready, total, queued }) => `${ready}/${total} local slots ready · ${queued} queued`,
        unreachable: 'basalt unreachable',
        unreachableTip: 'The Basalt Status backend could not read the engine.',
        tooltip: (d) => {
          const parts = [
            `slots ${d.slots_ready ?? '?'}/${d.slots_total ?? '?'}`,
            `queued ${d.queued ?? 0}`,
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