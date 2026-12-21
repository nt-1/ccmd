# Cloud chats: claude.ai and ChatGPT

Cloud chats (claude.ai on the web, in projects and on mobile, and ChatGPT)
call MCP servers from their providers' servers, so they cannot reach
`localhost`. CCMD therefore runs a second copy of the API in **public mode**,
reached through a tunnel, with sign-in in front of it (plan step 4b).

```
claude.ai / ChatGPT ──https──▶ Tailscale Funnel ──▶ api-public :8788 ──┐
                               (yourmac.tailnet.ts.net)                ├─▶ Postgres
Claude Code / Codex ──────────────────────────────▶ api :8787 ─────────┘
```

Both APIs share the same Postgres, so every agent sees the same memory and
handoffs. Your local agents are unchanged. The tunnel only ever points at the
public API, which serves sign-in and `/mcp`, and nothing else.

## How sign-in works

CCMD checks the ID itself; Google only confirms who you are.

1. You add `https://<your address>/mcp` as a connector. The chat app calls it,
   gets "sign in required" (401) and finds CCMD's sign-in pages from there.
2. The app introduces itself, either by registering (Dynamic Client
   Registration) or with a public URL describing it (Client ID Metadata
   Document). Neither needs anything from you.
3. A CCMD page opens: *"Claude wants to use your CCMD"*, with where you go back
   afterwards. You press **Continue with Google**.
4. Google asks you to pick your account. Only emails in `CCMD_ALLOWED_EMAILS`
   get in; anyone else sees "Not allowed".
5. The app gets a one-hour access token and a refresh token. It renews by
   itself; each refresh token works once, and if an old one is ever reused
   the whole sign-in is cancelled.

Tokens are stored as hashes. They open `/mcp` only, never the REST API.
CCMD never keeps your Google tokens; it uses Google only to learn your email.
The agent is named after the app (`claude-ai`, `chatgpt`), and the person is
`CCMD_PERSON`.

## One-time setup

### 1. Tailscale Funnel (your fixed public address)

1. Install Tailscale on the Mac (`brew install --cask tailscale`) and sign in.
2. In the [admin console](https://login.tailscale.com/admin/dns), turn on
   **MagicDNS** and **HTTPS certificates**. The first `make tunnel` asks you
   to allow Funnel for this machine and prints a link if needed.
3. Your address is `https://<machine name>.<tailnet name>.ts.net`
   (`tailscale status --json | grep DNSName` shows it, without the final dot).

### 2. A Google OAuth client (for "Sign in with Google")

In the [Google Cloud console](https://console.cloud.google.com/), any project:

1. **APIs & Services → OAuth consent screen**: user type *External*, app name
   *CCMD*, your email. Leave it in *Testing* and add your Google account under
   *Test users*. Scopes: none needed beyond the defaults (`openid`, `email`).
2. **Credentials → Create credentials → OAuth client ID**: type *Web
   application*. Authorized redirect URI:
   `https://<your address>/oauth/google/callback`.
3. Copy the client ID and secret.

### 3. `.env`

```sh
CCMD_PUBLIC_URL=https://yourmac.yourtailnet.ts.net
GOOGLE_CLIENT_ID=....apps.googleusercontent.com
GOOGLE_CLIENT_SECRET=...
CCMD_ALLOWED_EMAILS=you@gmail.com
CCMD_PERSON=<same person name as ccmd uses on your Mac>
```

`.env` is ignored by git; keep the secret there only.

### 4. Start it

```sh
make up        # the usual local stack, if not running
make public    # the public API on 127.0.0.1:8788
make tunnel    # Tailscale Funnel: https://<your address> -> 127.0.0.1:8788
```

Check from anywhere: `curl https://<your address>/healthz`.
`make tunnel-off` and `make public-down` stop them.

## Connect the apps

**claude.ai** (also covers the desktop and mobile apps and projects):
Settings → Connectors → **Add custom connector**. Name *CCMD*, URL
`https://<your address>/mcp`. Leave the advanced OAuth fields empty. Press
Connect and sign in with Google. In a chat, turn CCMD on from the tools menu.

**ChatGPT** (web): go to chatgpt.com/plugins → **+** → **Add custom MCP
server**, URL `https://<your address>/mcp`, authentication OAuth. Then
install it and turn it on in a chat. Availability depends on your plan.

In cloud chats there is no project folder, so name the project: *"recall what
we decided for ccmd"*, *"hand this to Codex for ccmd"*.

## Good to know

- It works only while the Mac is awake and the stack is running.
- Sign out everywhere: remove the email from `CCMD_ALLOWED_EMAILS` and
  `make public` again. Existing tokens stop working at once.
- Production (always on) comes after a few days of testing; the same
  container runs there with a real domain instead of the tunnel.
