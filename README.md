# bot

Discord bot, one application per environment. Runs in `platform/bot` on each cluster.

Features:

- **oncall**: mention the bot in the alert channel, or reply to one of its messages. It answers with a placeholder
  reply, opens a thread on it and streams its work there live (thinking, each command with a short output preview),
  then edits the placeholder into the final answer. Read-only tools cover the cluster, Prometheus, Alertmanager,
  Argo CD, recent deploys (Argo CD history + the control-plane commit and app commits behind each image change) and
  the code of every repo the GitHub App can read. Images, PDFs and text files you attach go to the model; the bot can
  reply with files (raw logs, charts, notes).
- **health**: posts a daily health report (alerts and restarts in the last 24h, headroom, deploys and Argo CD) to
  `HEALTH_REPORT_CHANNEL_ID` at `HEALTH_REPORT_TIME` (`HEALTH_REPORT_TIMEZONE`). Off when the channel is empty. The same
  checks are the oncall tool `health_snapshot`.

## Layout

```
bot/
  __main__.py        entry point: python -m bot
  client.py          Bot: loads core and FEATURES extensions, owns Services and the handler registry
  config.py          settings from env vars (environs; reads .env locally)
  core/              Discord plumbing shared by every feature
    access.py          Policy: allowed channels, roles and users
    mentions.py        one on_message listener; routes a mention to the first feature whose Policy allows it
    conversation.py    rebuilds the conversation from the reply chain (stateless)
    live.py            LiveLog: streams progress into a thread, editing messages and rolling over at 2000 chars
    attachments.py     Discord attachments -> parts (images, PDFs, text), parts -> discord.File
    reply.py           splits long answers, adds the footer, edits the placeholder into the answer
    redact.py          strips secrets and emails before anything reaches the model
    health.py          GET /healthz on HEALTH_PORT
  ai/                provider-facing code
    tools.py           @tool, Toolbox, ToolResult (text, images for the model, files for Discord)
    agent.py           streaming Claude tool loop with a tool-call cap; reports progress to an Observer
  services/          clients shared by features: Kubernetes, Prometheus, Alertmanager, Celery Redis, charts,
                     GitHub App, repos (blobless clones under REPOS_DIR, fetched every REPOS_SYNC_INTERVAL seconds)
  insights/          checks shared by features: recent changes, health snapshot
  features/
    oncall/            handler, prompt, cluster tools, code tools, command strings shown in the live log
    health/            daily report task
```

Dependencies point one way: `features -> ai, services, core`. `core` knows nothing about Claude or Kubernetes.

## Conversations

On each mention the bot follows the reply pointers up from your message (at most `HISTORY_LIMIT` messages), oldest
first: its own answers are the assistant side (footer removed), people's messages the user side, and webhook alerts
are included with their embed text. Only that chain counts; nothing is stored. The live log lives in threads, outside
the chain.

## Adding a feature

1. Create `bot/features/<name>/__init__.py` with `async def setup(bot)` (a discord.py extension).
2. For mention-driven features, register a handler with a `name`, a `policy` and `async def handle(message)`:
   `bot.handlers.register(MyHandler(bot))`. Handlers are tried in load order; the first whose policy allows the
   message answers. Reuse `LiveLog` and `deliver` for the same live-thread experience.
3. For slash commands, add a `commands.Cog` with `app_commands` and set `DISCORD_GUILD_IDS` so they sync.
4. Give the feature its own tools and policy. Production tools stay inside `oncall`.
5. Add it to `FEATURES`.

The bot keeps no state, but a Discord token allows only one connection per shard: run one replica (`Recreate`).

## Environment

See `.env.example`. Secrets come from Infisical `/platform/bot`: `DISCORD_TOKEN`, `ANTHROPIC_API_KEY`,
`ONCALL_CHANNEL_IDS`, `ONCALL_ROLE_IDS`, `ONCALL_USER_IDS`, `GITHUB_APP_ID`, `GITHUB_APP_PRIVATE_KEY`,
`HEALTH_REPORT_CHANNEL_ID`. `ANTHROPIC_THINKING=adaptive` shows summarized thinking;
`disabled` turns it off. `ANTHROPIC_EFFORT` (`low` … `max`) is optional.

## GitHub App

Create an org App with repository permissions **Contents: Read** and **Metadata: Read** only, no webhook, and install
it on all repositories (or set `GITHUB_REPOS`). Put its ID and private key in Infisical and set `GITHUB_OWNER`. The
bot finds the installation itself and refreshes tokens hourly. Files that may hold secrets (`local_settings.py`,
`.env`, keys, Terraform state) are never read, and everything else is redacted before it reaches the model.

## Discord setup

Bot tab: turn on **Message Content Intent**. Invite with the `bot` scope and permissions View Channel, Send Messages,
Create Public Threads, Send Messages in Threads, Read Message History, Attach Files.

## Local run

```
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python -m pytest
python -m bot
```

Locally it uses your kubeconfig; port-forward Prometheus, Alertmanager and Redis to use those tools.
