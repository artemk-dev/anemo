import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'

Element.prototype.hasPointerCapture ??= () => false
Element.prototype.releasePointerCapture ??= () => {}
Element.prototype.scrollIntoView ??= () => {}

const change = vi.fn()
const create = vi.fn()
const revoke = vi.fn()
vi.mock('./api', () => ({
  useChangeMcpAccess: () => ({ mutate: change, reset: vi.fn() }),
  useTokens: () => ({
    data: [
      { id: 't1', name: 'Chrome on laptop', prefix: 'anemo_abcd', created_at: '2026-11-01T10:00:00Z', last_used_at: null, last_used_ip: null, current: false },
    ],
  }),
  useCreateToken: () => ({
    isPending: false,
    isError: false,
    mutate: (body: { name: string; mcp_only: boolean; oauth_redirect_uri?: string }, opts: { onSuccess: (t: { token: string }) => void }) => {
      create(body)
      opts.onSuccess({ ...(body.oauth_redirect_uri && { id: 'client-id', oauth_redirect_uri: body.oauth_redirect_uri }), token: body.mcp_only ? 'mcp_secret' : 'anemo_secret-value' })
    },
  }),
  useRevokeToken: () => ({ mutate: revoke }),
}))
const confirm = vi.fn()
vi.mock('@/components/ui/dialogs', () => ({ confirmDialog: (...a: unknown[]) => confirm(...a) }))

const { KeyAccess } = await import('./McpAccess')
const { TokensCard } = await import('./TokensCard')

describe('the tokens card', () => {
  it('lists tokens by name and prefix, never the token', () => {
    render(<TokensCard />)
    expect(screen.getByText('Chrome on laptop')).toBeInTheDocument()
    expect(screen.getByText('anemo_abcd…')).toBeInTheDocument()
    expect(screen.getByText(/never used/)).toBeInTheDocument()
  })

  it('shows a new token once, until Done', async () => {
    render(<TokensCard />)
    const name = screen.getByLabelText('Name')
    expect(name).toHaveAccessibleDescription('Where it will be used, e.g. “Chrome on my laptop”.')
    await userEvent.type(name, 'Work laptop')
    await userEvent.click(screen.getByRole('button', { name: 'Create token' }))
    expect(create).toHaveBeenCalledWith({ name: 'Work laptop', mcp_only: false })
    expect(screen.getByTestId('new-token')).toHaveTextContent('anemo_secret-value')
    await userEvent.click(screen.getByRole('button', { name: 'Done' }))
    expect(screen.queryByTestId('new-token')).not.toBeInTheDocument()
  })

  it('creates a scoped MCP key and shows the endpoint', async () => {
    render(<TokensCard />)
    await userEvent.type(screen.getByLabelText('Name'), 'Gemini')
    await userEvent.click(screen.getByRole('checkbox', { name: /MCP only/ }))
    expect(screen.getByRole('button', { name: 'Create token' })).toBeDisabled()
    await userEvent.click(screen.getByRole('combobox', { name: 'Memories' }))
    await userEvent.click(screen.getByRole('option', { name: 'Read only' }))
    await userEvent.click(screen.getByRole('button', { name: 'Create token' }))
    expect(create).toHaveBeenCalledWith({
      name: 'Gemini', mcp_only: true,
      mcp_permissions: { notes: 'off', tasks: 'off', memories: 'read', calendar: 'off' },
    })
    expect(screen.getByText(window.location.origin + '/api/external/mcp')).toBeInTheDocument()
  })

  it('registers an OAuth client with an exact callback and separate credentials', async () => {
    render(<TokensCard />)
    await userEvent.type(screen.getByLabelText('Name'), 'Gemini')
    await userEvent.click(screen.getByRole('checkbox', { name: /MCP only/ }))
    await userEvent.click(screen.getByRole('checkbox', { name: /Use OAuth/ }))
    await userEvent.click(screen.getByRole('combobox', { name: 'Tasks' }))
    await userEvent.click(screen.getByRole('option', { name: 'Read only' }))
    const submit = screen.getByRole('button', { name: 'Create OAuth client' })
    expect(submit).toBeDisabled()
    await userEvent.type(screen.getByLabelText(/Redirect URI/), 'https://example.org/callback')
    await userEvent.click(submit)
    expect(create).toHaveBeenCalledWith(expect.objectContaining({ oauth_redirect_uri: 'https://example.org/callback' }))
    expect(screen.getByText('client-id')).toBeInTheDocument()
    expect(screen.getByText(/OAuth client secret/)).toBeInTheDocument()
    expect(screen.queryByText(/Bearer token/)).not.toBeInTheDocument()
  })

  it('edits permissions without replacing the MCP key', async () => {
    const access = { notes: 'read', tasks: 'off', calendar: 'off', memories: 'off' } as const
    render(<KeyAccess id="t2" name="Gemini" value={access} />)
    await userEvent.click(screen.getByRole('button', { name: 'Edit access' }))
    await userEvent.click(screen.getByRole('combobox', { name: 'Calendar' }))
    await userEvent.click(screen.getByRole('option', { name: 'Read, create and edit' }))
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(change).toHaveBeenCalledWith({ id: 't2', body: { ...access, calendar: 'edit' } }, expect.anything())
  })

  it('revokes only after confirming', async () => {
    render(<TokensCard />)
    confirm.mockResolvedValueOnce(false)
    await userEvent.click(screen.getByRole('button', { name: 'Revoke' }))
    expect(revoke).not.toHaveBeenCalled()
    confirm.mockResolvedValueOnce(true)
    await userEvent.click(screen.getByRole('button', { name: 'Revoke' }))
    expect(revoke).toHaveBeenCalledWith('t1')
  })
})
