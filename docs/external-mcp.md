# Use Anemo from an external AI assistant

The Anemo API includes a Streamable HTTP MCP server at `/api/external/mcp`.
The assistant runs in your chosen client. These tools call Anemo's workspace
services directly and don't start a model turn or Antigravity job. Existing Anemo
automations can still react to changes and incur their own usage. Your client and
provider determine which subscription, quota or API billing applies.

## Connect a client

1. In **Settings → General → Extension and device tokens**, enter the client name,
   select **MCP only**, choose access for each category and click **Create token**.
   Confirm your password if asked.
2. Copy the endpoint and the one-time key. Store the key in the client's secret
   store. Use a separate key for each client. A regular device token will fail.
3. Select **Streamable HTTP** and supply the key as a bearer token. For a custom
   header, use `Authorization: Bearer <key>`. Never put the key in a URL, chat,
   repository or shared client configuration.
4. With notes and tasks set to at least **Read and create**, refresh tools and ask “List my Anemo notes matching Weekend.” Then try
   “Create a note called Weekend with a packing list and add a task to buy sunscreen.”
   Check the changes in Documents and Tasks. Revoke keys on the same settings card.

For a hosted client, the client must be able to reach your Anemo server over HTTPS.
Set `PUBLIC_URL` to the external origin, e.g. `https://anemo.example.com`. Preserve the
Host and Authorization headers at the reverse proxy. No optional MCP host container
is needed. A local client can use the local development server.

### Gemini CLI

Merge this example into the local `mcpServers` configuration in
`~/.gemini/settings.json`. Replace the hostname and supply `ANEMO_MCP_KEY` through
the environment of the CLI process.

```json
{
  "mcpServers": {
    "anemo": {
      "httpUrl": "https://anemo.example.com/api/external/mcp",
      "headers": { "Authorization": "Bearer ${ANEMO_MCP_KEY}" }
    }
  }
}
```

### Claude Code

Use a local HTTP MCP configuration, for example in a private local configuration
that supports environment variable expansion.

```json
{
  "mcpServers": {
    "anemo": {
      "type": "http",
      "url": "https://anemo.example.com/api/external/mcp",
      "headers": { "Authorization": "Bearer ${ANEMO_MCP_KEY}" }
    }
  }
}
```

### Native Gemini, ChatGPT and Claude apps

Check whether your particular app and account support custom remote MCP servers
with bearer authentication and write tools. CLI support does not imply native app
support. If the app offers only OAuth or anonymous access, direct connection with
this key won't work. Use a compatible client or a trusted gateway that authenticates
users and keeps the key server-side. Anemo does not provide an OAuth issuer here.

## Permissions

Use **Edit access** next to an MCP key to change its permissions without issuing a
replacement. Changes apply on the next request. Refresh tool discovery if the
client caches its list. Revoke the key to disable all access.

Each category starts **Off** in the form. Higher levels include the preceding levels.
Permissions cover every supported item in the category. They cannot be limited to
one project or folder. The server filters tool discovery and enforces the same
permissions on direct calls.

| Category | Read only | Read and create | Read, create and edit |
| --- | --- | --- | --- |
| Markdown notes | `list_notes`, `read_note`, `search_notes` | `create_note` | `update_note`, `append_note`, `move_note` |
| Tasks | `list_tasks` | `create_task` | `update_task` |
| Memories | `search_memories` | `create_memory` | `update_memory` |
| Calendar | `list_events`, `check_availability` | `create_event` | `reschedule_event` |

Calendar has one additional level, **Read, create, edit and cancel**, which adds
`cancel_event`. There are no delete tools for notes, tasks or memories.

**Example** — To let an assistant plan your day, grant read access to memories
and calendar, creation access to notes and edit access to tasks. It can use
`workspace_context` to recall relevant memories, find notes, list open tasks and
see upcoming events in one call. Disabled sections are omitted. The optional
`query` filters memories and notes. Calendar defaults to the next seven days.

- Notes support keyword search with excerpts, plus title and path filtering.
  Use the hash from `read_note` as `base_hash` when replacing Markdown. Reread
  and merge on conflict. Appends are verbatim. Moving can also rename a note.
- Tasks support priority 0–3, local due date and time, reminders in minutes,
  parent IDs for subtasks and recurrence rules such as `FREQ=WEEKLY`.
  Set status to `done` to complete a task.
- Memories are active long-term records. Searches match a phrase. Empty queries
  return pinned and recent memories. Grant write access carefully because stored
  memories can influence future assistant instructions.
- Use timestamps with UTC offsets for calendar ranges and timed meetings. Specify
  an IANA time zone for repeating meetings. Availability checks include all-day
  events. Creation and rescheduling support timed events. For a repeating series,
  pass `original_start` from `list_events` to move or cancel one occurrence.
  Sending invitations to attendees is outside this integration.

## Deployment and safety

Apply migration `0105` before starting the updated API. Existing MCP keys retain
edit access to notes and tasks only. For compatibility, creating a key through
the REST API with `mcp_only: true` and no permission object uses those same grants.
With an explicit `mcp_permissions` object, omitted categories are off. For example,
`{"name":"Planner","mcp_only":true,"mcp_permissions":{"calendar":"read","tasks":"create"}}`.
Permission changes require recent password confirmation. Revoke MCP keys before
downgrading to an older server that cannot enforce these restrictions.

Tool results are shared with the client. Keep client-side approval enabled for
writes and treat retrieved text as untrusted. Changes can appear as user edits
and trigger existing automations or indexing jobs. There is no separate approval
screen in Anemo for each call.

No shell, general REST access, settings or arbitrary file access is provided.
Anemo stores a hash of the key. A 401 means the key is missing, invalid, revoked
or has the wrong scope. For host or origin errors check `PUBLIC_URL` and proxy
headers. The endpoint speaks MCP JSON-RPC and is not an interactive browser page.
