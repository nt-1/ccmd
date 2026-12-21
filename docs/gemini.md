# Gemini web: handoffs through the Gemini Notebook

Gemini web cannot add custom connectors outside the US yet (Dec 2026), so
CCMD cannot talk to it directly. It can read your **Gemini Notebook**
notebooks, so every handoff for Gemini goes there:

1. Any agent hands work to Gemini ("continue this in Gemini", or
   `ccmd handoff --to gemini ...`).
2. CCMD adds the briefing to your notebook **CCMD handoffs** as a source named
   `<date> · hof_… · <goal>`, and marks the handoff picked up by Gemini.
3. From the CLI or Claude Code, Gemini web opens with the request on the
   clipboard. Paste it, or type: *@Gemini Notebook pick up hof_… from CCMD
   handoffs*.

When you are done in Gemini, ask it for a summary and pass it on with
`ccmd handoff --to <agent>`.

## One-time setup (about 10 minutes)

Use your personal Google account (Workspace accounts are not supported by
the Gemini Notebook API yet).

1. Open [notebook.google.com](https://notebook.google.com) once and sign in.
2. Install the Google Cloud CLI and sign in:
   ```sh
   brew install --cask gcloud-cli
   gcloud auth login
   ```
3. Pick a Google Cloud project (any; the one you use for CCMD's Google
   sign-in is fine) and turn on the API:
   ```sh
   PROJECT=your-project-id      # gcloud projects list
   gcloud services enable notebook.googleapis.com --project $PROJECT
   ```
4. Give CCMD your sign-in with the notebook permission:
   ```sh
   gcloud auth application-default login --scopes=openid,https://www.googleapis.com/auth/userinfo.email,https://www.googleapis.com/auth/cloud-platform,https://www.googleapis.com/auth/notebook
   gcloud auth application-default set-quota-project $PROJECT
   ```
5. Restart CCMD so it sees the sign-in, then check:
   ```sh
   make up
   ccmd notebook
   ```
   It answers *Gemini Notebook "CCMD handoffs" is ready* and creates the
   notebook if needed. `ccmd doctor` checks it too.

In Gemini web, make sure the **Gemini Notebook** app is on (Settings →
Connected apps).

## Good to know

- The briefing includes the goal, decisions, constraints, what was tried,
  open questions and project memory. Personal memory is never sent.
- If adding fails (sign-in expired, Google down), the handoff stays open and
  CCMD tells you why. Fix it, then `ccmd notebook push hof_…`.
- CCMD cannot delete sources, so old handoffs stay in the notebook. Delete
  them in Gemini Notebook when you like; the newest is first by date.
- CCMD reads `~/.config/gcloud/application_default_credentials.json`
  (mounted read-only) and only trades it for short access tokens. To revoke:
  `gcloud auth application-default revoke`.
- To use another notebook name, set `CCMD_GEMINI_NOTEBOOK` in `.env`.
- When Gemini web custom apps reach the UK, it can use CCMD's `/mcp`
  connector directly instead (docs/remote.md).
