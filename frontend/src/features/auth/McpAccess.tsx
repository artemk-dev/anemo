import { useState } from 'react'
import { errorMessage } from '@/api/client'
import { Button } from '@/components/ui/Button'
import { Dialog } from '@/components/ui/Dialog'
import { useChangeMcpAccess } from './api'
import type { Schemas } from '@/api/client'
import { Select } from '@/components/ui/Select'
import { t } from '@/lib/i18n'

export type Permissions = Schemas['McpPermissions']

export function McpAccess({ value, onChange }: { value: Permissions; onChange?: (next: Permissions) => void }) {
  const categories = { notes: t('Markdown notes'), tasks: t('Tasks'), memories: t('Memories'), calendar: t('Calendar') }
  const levels = {
    off: t('Off'),
    read: t('Read only'),
    create: t('Read and create'),
    edit: t('Read, create and edit'),
    cancel: t('Read, create, edit and cancel'),
  }
  const keys = Object.keys(categories) as (keyof Permissions)[]
  if (!onChange) {
    return (
      <ul className="flex flex-wrap gap-2 text-xs text-muted">
        {keys.filter((key) => value[key] !== 'off').map((key) => (
          <li key={key} className="rounded-md bg-surface-2 px-2 py-1">{categories[key]} · {levels[value[key]]}</li>
        ))}
      </ul>
    )
  }
  return (
    <fieldset className="mt-3 grid gap-3 sm:grid-cols-2">
      <legend className="mb-2 text-xs text-muted">{t('Access applies to all items in each category. Choose at least one.')}</legend>
      {keys.map((key) => (
        <div key={key} className="min-w-0 text-sm">
          <div className="mb-1">{categories[key]}</div>
          <Select
            aria-label={categories[key]}
            value={value[key]}
            onValueChange={(level) => onChange({ ...value, [key]: level })}
            options={Object.entries(levels)
              .filter(([level]) => key === 'calendar' || level !== 'cancel')
              .map(([value, label]) => ({ value, label }))}
          />
        </div>
      ))}
    </fieldset>
  )
}

export function KeyAccess({ id, name, value }: { id: string; name: string; value: Permissions }) {
  const [draft, setDraft] = useState<Permissions | null>(null)
  const change = useChangeMcpAccess()
  return (
    <>
      <McpAccess value={value} />
      <Button variant="ghost" size="sm" onClick={() => { change.reset(); setDraft(value) }}>
        {t('Edit access')}
      </Button>
      {draft && (
        <Dialog open title={t('Edit access')} description={name} onOpenChange={(open) => { if (!open) setDraft(null) }}
          footer={
            <>
              <Button onClick={() => setDraft(null)}>{t('Cancel')}</Button>
              <Button
                variant="primary"
                disabled={Object.values(draft).every((level) => level === 'off')}
                loading={change.isPending}
                onClick={() => change.mutate({ id, body: draft }, { onSuccess: () => setDraft(null) })}
              >
                {t('Save')}
              </Button>
            </>
          }
        >
          <McpAccess value={draft} onChange={setDraft} />
          {change.isError && <p className="text-sm text-error">{errorMessage(change.error)}</p>}
        </Dialog>
      )}
    </>
  )
}
