import { useId, useState } from 'react'
import { Check, Copy, KeyRound, Puzzle } from 'lucide-react'
import { errorMessage } from '@/api/client'
import { Button } from '@/components/ui/Button'
import { Card, CardBody, CardHeader } from '@/components/ui/Card'
import { confirmDialog } from '@/components/ui/dialogs'
import { Input } from '@/components/ui/Input'
import { formatWhen } from '@/lib/format'
import { t } from '@/lib/i18n'
import { KeyAccess, McpAccess, type Permissions } from './McpAccess'
import { useCreateToken, useRevokeToken, useTokens } from './api'

/** The token just created: shown once, here, until the card is left. */
function NewToken({ token, clientId, onDone }: { token: string; clientId?: string; onDone: () => void }) {
  const [copied, setCopied] = useState(false)
  const copy = async () => {
    await navigator.clipboard.writeText(token)
    setCopied(true)
  }
  return (
    <div className="flex flex-col gap-2 rounded-control border border-border bg-surface-2 p-3" role="status">
      {clientId && (
        <div className="text-sm">
          <strong>{t('OAuth client ID')}</strong>
          <code className="mt-1 block break-all select-all rounded-md bg-surface p-2">{clientId}</code>
        </div>
      )}
      <div className="text-sm font-medium">
        {clientId ? t('OAuth client secret · Copy it now. It is shown only once.') : t('Copy the token now: it is shown only this once.')}
      </div>
      <div className="flex items-center gap-2">
        <code className="min-w-0 flex-1 break-all rounded-md bg-surface px-2 py-1.5 font-mono text-xs" data-testid="new-token">
          {token}
        </code>
        <Button size="sm" icon={copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />} onClick={copy}>
          {copied ? t('Copied') : t('Copy')}
        </Button>
      </div>
      <p className="text-xs text-muted">
        {token.startsWith('mcp_') ? (
          <>
            {clientId ? t('Enter both values in the OAuth settings of your connected app.') : t('Use this key as a Bearer token with Streamable HTTP.')}
            <code className="mt-1 block break-all">{window.location.origin}/api/external/mcp</code>
          </>
        ) : t('Paste it into Anemo Companion (or the device it is for). Anyone with this token can use your workspace, except changes that need your password, until you revoke it here.')}
      </p>
      <div>
        <Button size="sm" variant="ghost" onClick={onDone}>{t('Done')}</Button>
      </div>
    </div>
  )
}

const noAccess: Permissions = { notes: 'off', tasks: 'off', memories: 'off', calendar: 'off' }

export function TokensCard() {
  const tokens = useTokens()
  const create = useCreateToken()
  const revoke = useRevokeToken()
  const [name, setName] = useState('')
  const [mcp, setMcp] = useState(false)
  const [permissions, setPermissions] = useState(noAccess)
  const [oauth, setOauth] = useState(false)
  const [redirect, setRedirect] = useState('')
  const useOauth = mcp && oauth
  const disabled = !name.trim() || (useOauth && !redirect.trim()) || (mcp && Object.values(permissions).every((level) => level === 'off'))
  const nameId = useId()
  const [shown, setShown] = useState<{ token: string; clientId?: string } | null>(null)

  const submit = (e: React.FormEvent) => {
    e.preventDefault()
    if (disabled) return
    create.mutate({ name: name.trim(), mcp_only: mcp, ...(mcp && { mcp_permissions: permissions }), ...(useOauth && { oauth_redirect_uri: redirect.trim() }) }, {
      onSuccess: (made) => {
        setShown({ token: made.token, clientId: made.oauth_redirect_uri ? made.id : undefined })
        setRedirect('')
        setName('')
        setPermissions(noAccess)
      },
    })
  }

  const askRevoke = async (id: string, label: string) => {
    const ok = await confirmDialog({
      title: t('Revoke “{name}”?', { name: label }),
      message: t('Whatever uses this token is signed out at once (for the extension: it goes back to its setup screen).'),
      confirmLabel: t('Revoke'),
      danger: true,
    })
    if (ok) revoke.mutate(id)
  }

  return (
    <Card>
      <CardHeader
        title={t('Extension and device tokens')}
        description={t('Long-lived logins for Anemo Companion (the browser extension) or other devices. Each is shown once when created and can be revoked here.')}
      />
      <CardBody className="flex flex-col gap-4">
        {shown ? (
          <NewToken {...shown} onDone={() => setShown(null)} />
        ) : (
          <form onSubmit={submit} className="flex flex-col">
            <label htmlFor={nameId} className="mb-1.5 block text-sm font-medium">
              {t('Name')}
            </label>
            {/* The button sits on the input's row (the hint goes under both), so they line up. */}
            <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
              <Input id={nameId} aria-describedby={`${nameId}-hint`} className="sm:max-w-md" value={name} maxLength={100} onChange={(e) => setName(e.target.value)} placeholder={t('Chrome on my laptop')} />
              <Button type="submit" variant="primary" className="shrink-0" icon={<KeyRound className="h-3.5 w-3.5" />} disabled={disabled} loading={create.isPending}>
                {useOauth ? t('Create OAuth client') : t('Create token')}
              </Button>
            </div>
            <span id={`${nameId}-hint`} className="mt-1 block text-xs text-muted">
              {t('Where it will be used, e.g. “Chrome on my laptop”.')}
            </span>
            <label className="mt-3 flex items-center gap-2 text-sm">
              <input type="checkbox" checked={mcp} onChange={(e) => setMcp(e.target.checked)} />
              {t('MCP only · Choose access for an external assistant')}
            </label>
            {mcp && (
              <>
                <label className="mt-3 flex items-center gap-2 text-sm">
                  <input type="checkbox" checked={oauth} onChange={(e) => setOauth(e.target.checked)} />
                  {t('Use OAuth for Gemini or another connected app')}
                </label>
                {oauth && (
                  <label className="mt-3 text-sm">
                    {t('Redirect URI')}
                    <Input type="url" required maxLength={2048} value={redirect} onChange={(e) => setRedirect(e.target.value)} />
                    <span className="text-xs text-muted">
                      {t('In Gemini, use Copy redirect URI and paste the exact HTTPS address here.')}
                    </span>
                  </label>
                )}
                <McpAccess value={permissions} onChange={setPermissions} />
              </>
            )}
          </form>
        )}
        {create.isError && <p className="text-sm text-error">{errorMessage(create.error)}</p>}
        {(tokens.data?.length ?? 0) > 0 && (
          <div className="flex flex-col divide-y divide-border">
            {tokens.data?.map((tok) => (
              <div key={tok.id} className="flex items-center gap-3 py-3">
                <Puzzle className="h-4 w-4 shrink-0 text-muted" />
                <div className="min-w-0 flex-1">
                  <div className="truncate text-sm font-medium">
                    {tok.name} {tok.oauth_redirect_uri ? '(MCP OAuth)' : tok.prefix.startsWith('mcp_') && '(MCP)'} <span className="font-mono text-xs text-subtle">{tok.prefix}…</span>
                  </div>
                  {tok.mcp_permissions && <KeyAccess id={tok.id} name={tok.name} value={tok.mcp_permissions} />}
                  <div className="text-xs text-muted">
                    {t('created {when}', { when: formatWhen(tok.created_at) })} ·{' '}
                    {tok.last_used_at
                      ? tok.last_used_ip
                        ? t('last used {when} from {ip}', { when: formatWhen(tok.last_used_at), ip: tok.last_used_ip })
                        : t('last used {when}', { when: formatWhen(tok.last_used_at) })
                      : t('never used')}
                  </div>
                </div>
                <Button size="sm" variant="ghost" onClick={() => void askRevoke(tok.id, tok.name)}>
                  {t('Revoke')}
                </Button>
              </div>
            ))}
          </div>
        )}
      </CardBody>
    </Card>
  )
}
