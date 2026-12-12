# Connections

The bot needs three connections to do its job: chat, a tracker and a language model. Chat is Slack or Discord. This page says which ones can be made today and how.

| Connection | Today |
| --- | --- |
| Language model | A local model through [Ollama](https://ollama.com), or Anthropic, OpenAI, Google or any OpenAI-compatible endpoint with an API key. Only the local route has been run for real. |
| Slack | Both tokens, the permissions check, a Socket Mode connection and a test message, all run against a real workspace. The automated tests use a stand-in for Slack's Web API. |
| Discord | The bot token, the checks and the gateway connection, run against a stand-in for Discord only. Not yet run against Discord itself. |
| Jira Cloud | An API token on a bot account. Signing in, listing projects, reading and searching issues and reading their possible statuses have all been run against a real site. |

The [roadmap](roadmap.md) shows the order.

## Two ways to give the bot a connection

**From a terminal.** `uv run hygienebot connect slack` (or `connect llm`) asks for what the connection needs and saves it in the bot's data directory. A secret is hidden as you paste it and stored encrypted. The command tries your answers before it saves anything, then runs the check. `uv run hygienebot disconnect slack` removes what was saved.

**From the environment.** Every setting and secret can also be an environment variable named `HYGIENEBOT_<CONNECTION>_<NAME>`. This suits containers and automated setups. A variable wins over a saved value.

A setup wizard in the browser is planned for milestone M2. It will save the same things in the same place.

## A local model

You need Ollama running, and a model pulled into it.

| Variable | Meaning | Default |
| --- | --- | --- |
| `HYGIENEBOT_LLM_MODEL` | The model's name, as the model server lists it | None. Setting it is what connects the model. |
| `HYGIENEBOT_LLM_BASE_URL` | The address of the model server | `http://127.0.0.1:11434` |
| `HYGIENEBOT_LLM_PROVIDER` | `ollama` for a local model. See below for the others | `ollama` |
| `HYGIENEBOT_LLM_CONTEXT_TOKENS` | How many tokens one call may hold, prompt and reply together. At least 4096. See [How much one call can hold](#how-much-one-call-can-hold) | `8192` |

Either run `uv run hygienebot connect llm` and answer its questions, or set the variables and ask the bot to check. In bash:

```sh
export HYGIENEBOT_LLM_MODEL=llama3.2
uv run hygienebot doctor
```

In PowerShell:

```powershell
$env:HYGIENEBOT_LLM_MODEL = "llama3.2"
uv run hygienebot doctor
```

A model that works reports like this:

```text
  [OK]      Language model (required): llama3.2 on Ollama returned valid structured output. It took 11 seconds, 6 of them loading the model. The model is entirely on the GPU, with a context of 8,192 tokens.
```

`doctor` still ends with "at least one required connection needs attention" and exit code 1, until Slack and Jira are connected too.

The first run creates the bot's data directory. See [Security and keys](security.md) for where that is and what it holds.

### What the check does

1. **Asks the GPU guard**, if this machine has one. See the next section.
2. **Reaches the model server** and reads its list of installed models.
3. **Makes one small call** that must come back in a fixed structure: two named fields with the right types. The bot's real work depends on this ability, so a model that cannot do it fails the check.
4. **Reports the speed**, and how much of the model is on the GPU at the context size in use. A model that does not fit on the graphics card spills onto the processor and answers many times slower. That is the usual cause of a slow local model.

The connector uses Ollama's own interface and passes the required structure as a JSON schema, which the server enforces while the model writes. Some local models write out their reasoning before they answer. The connector never reads that text as the answer, whether the server passes it apart or leaves it in front of the answer. Those models take longer for the same answer, and their reasoning counts as part of the reply.

### How much one call can hold

The model reads the prompt and writes its reply in one space of a fixed size, its context. The bot sets that size on every call, 8,192 tokens unless `HYGIENEBOT_LLM_CONTEXT_TOKENS` or `hygienebot connect llm` says otherwise. It never leaves the size to the model server, whose default can be smaller than the prompt. A server given too long a prompt drops part of it without saying so, and the model then answers without some of its instructions or some of the tickets.

- **Half of the context is kept for the reply**, up to 4,096 tokens, reasoning included. A reply that runs out of room is cut off, and counts as an answer that could not be used.
- **A prompt that might not fit is not sent.** The bot guesses the prompt's size before each call, on the high side, because the exact count depends on each model's own way of splitting text. The update is then not read, and the bot says so, with the fix.
- **The server's own count is checked afterwards.** If the prompt and the reply filled the context, the answer is not used.

A larger context takes more of the graphics card's memory. After changing the size, run `hygienebot doctor` to see how much of the model is still on the GPU.

### When the check fails

| The report says | What to do |
| --- | --- |
| Nothing answered at the address | Start Ollama, or correct `HYGIENEBOT_LLM_BASE_URL`. |
| The model is not installed | Run `ollama pull` with the model's name, or pick one from the list the report shows. |
| The server did not answer the way Ollama does | The address belongs to some other service. Correct it. |
| It answered, but not in the requested structure | Choose a model that supports structured output. |
| The model was not called, because of the GPU guard | Run the check through the guard, as below. |
| The settings are not valid | The report names the setting. Correct it or add the one that is missing. |

## A model with an API key

Four providers take an API key. Anthropic is called through its own SDK, and the others through the OpenAI-style chat completions interface.

| Provider | What it needs |
| --- | --- |
| `anthropic` | A model name and an API key |
| `openai` | A model name and an API key |
| `google` | A model name and a Gemini API key |
| `openai_compatible` | A model name and the endpoint's address, which usually ends in `/v1`. A key only if the endpoint wants one |

`uv run hygienebot connect llm` asks for each of these and hides the key. From the environment, the settings are `HYGIENEBOT_LLM_PROVIDER`, `HYGIENEBOT_LLM_MODEL` and `HYGIENEBOT_LLM_BASE_URL`, and the key is `HYGIENEBOT_LLM_API_KEY`.

The check is the same one call that must come back in a fixed structure. The bot asks for strict structured output with a JSON schema, and treats an endpoint that cannot do that as unusable.

**How far this has been tried.** The OpenAI-style adapter was checked live against a local server that speaks the interface. Everything else here has only met scripted replies in each provider's documented shape. No adapter has been run against a paid hosted API. Calling one costs money and sends the text of the request to that provider.

An endpoint on this machine is a local model as far as the graphics card is concerned, so the GPU guard applies to it too.

## When the graphics card is shared

If a container on the same machine uses the same GPU, set up the [GPU guard](gpu-guard.md). On a machine with a guard file, the bot calls a local model only inside a guarded run:

```sh
uv run hygienebot gpu run -- uv run hygienebot doctor
```

The guard stops the listed containers first, and afterwards unloads the model and starts them again. Outside a guarded run the check fails without calling the model, and says so.

A model server on another machine is not guarded, because its GPU is not this machine's.

## Slack

Each workspace creates its own Slack app, so the tokens belong to your team and never to this project.

### 1. Create the app

```sh
uv run hygienebot slack manifest
```

The command prints a link. Open it in a browser where you are signed in to Slack, choose the workspace and press Create. If the form does not arrive filled in, choose "From a manifest" and paste the manifest the command also prints.

The app asks for the permissions today's features need and no more:

| Permission | Why |
| --- | --- |
| `chat:write` | Send messages as the bot. |
| `im:write` | Open a direct message with one person. |
| `channels:history` | Read messages in public channels the bot was added to. |
| `groups:history` | Read messages in private channels the bot was added to. |
| `im:history` | Read standup notes a person sends the bot by direct message. |

It also switches on Socket Mode. The bot opens the connection to Slack itself, so Slack never needs an address to reach the bot. When a later feature needs another permission, the manifest changes and the health check names what is missing.

An app created before the bot read notes by direct message lacks `im:history` and the `message.im` event. The bot still works without them, and the health check says that notes by direct message are off. To switch them on, run `hygienebot slack manifest`, paste the manifest into the app's App Manifest page, save, and reinstall the app when Slack asks. The tokens stay the same.

### 2. Install it and collect two tokens

On the app's pages at api.slack.com:

1. **Install App**, then **Install to Workspace**, then Allow.
2. **OAuth & Permissions**: copy the **Bot User OAuth Token**. It starts with `xoxb-`.
3. **Basic Information**, under **App-Level Tokens**: generate a token with the `connections:write` scope and copy it. It starts with `xapp-`.

### 3. Give the bot the tokens

```sh
uv run hygienebot connect slack
```

It asks for each token and hides what you paste, so nothing lands in your shell history. The tokens are stored encrypted in the data directory, and the command finishes with the check from step 4.

For a container or an automated setup, use environment variables instead. Do not type a token on a command line, where the shell would save it. Each of these asks for the value and hides it.

In bash:

```sh
read -rs HYGIENEBOT_SLACK_BOT_TOKEN && export HYGIENEBOT_SLACK_BOT_TOKEN
read -rs HYGIENEBOT_SLACK_APP_TOKEN && export HYGIENEBOT_SLACK_APP_TOKEN
```

In PowerShell:

```powershell
$env:HYGIENEBOT_SLACK_BOT_TOKEN = [System.Net.NetworkCredential]::new("", (Read-Host "Bot token" -AsSecureString)).Password
$env:HYGIENEBOT_SLACK_APP_TOKEN = [System.Net.NetworkCredential]::new("", (Read-Host "App-level token" -AsSecureString)).Password
```

Never put a token in a file inside this repository, in a chat, or in an issue. [Security and keys](security.md) says what to do if one leaks.

### 4. Check it and say hello

```sh
uv run hygienebot doctor
```

```text
  [OK]      Slack (required): Connected to Acme Sandbox as hygienebot. Socket Mode connects.
```

The check proves the bot token and compares the app's permissions with the manifest. Then it opens a Socket Mode connection with the app-level token, waits for Slack's greeting, and closes it again. That is the path every event will later travel. The report never shows a token.

Then send yourself a test message. Your member ID is in your Slack profile: the three dots, then **Copy member ID**. It is a capital U followed by letters and digits.

```sh
uv run hygienebot hello --to MEMBER_ID
```

The message arrives under **Apps** in Slack, from the bot.

### When the Slack check fails

| The report says | What to do |
| --- | --- |
| Slack did not accept the bot token | Copy the Bot User OAuth Token again. |
| The value is not a Slack bot token, or not an app-level token | The two tokens are probably swapped. |
| The app is missing a permission | Run `hygienebot slack manifest`, paste the manifest into the app's App Manifest page, and reinstall the app. |
| Socket Mode did not connect | Create the app-level token with the `connections:write` scope, and check that Socket Mode is on. If the report says Slack sent no greeting, something between the bot and Slack may be blocking WebSocket connections. |
| The Slack app was removed, or the token was revoked | Reinstall the app and use the new bot token. |

### What the Slack connection does

With `hygienebot serve` running, the bot keeps a Socket Mode connection open. Over it arrive the messages people write in the team's standup channel, their edits and deletions, and each Accept or Reject pressed under the bot's own messages. The bot reads only channels it was added to, and ignores joins and anything a bot posted.

When it starts, and every 15 minutes after that, the bot also asks Slack for the channel's recent history and for the replies in its threads, to take in whatever did not arrive over the connection. Both calls use the two history permissions above. If the bot was never added to the standup channel, `serve` says so: type `/invite` in the channel and choose the bot.

[Detection](detection.md) describes what the bot does with what it reads. It does not yet take a note with a Reject.

## Discord

Discord can be the chat system in place of Slack. An install talks to one of them, not both. Each team creates its own Discord app, so the token belongs to your team and never to this project.

The Discord connection has been run against a stand-in for Discord's HTTP API and its gateway, and its gateway code against a local WebSocket server. It has not yet been run against Discord itself.

`uv run hygienebot discord setup` prints these steps in short.

### 1. Create the app

Open <https://discord.com/developers/applications?new_application=true> in a browser where you are signed in to Discord. Give the app a name, such as Hygiene Bot, and press Create.

### 2. Let the bot read messages, and copy its token

Open the **Bot** page from the menu on the left.

1. Under **Privileged Gateway Intents**, switch on **Message Content Intent** and save. Without it Discord sends the bot messages with no words in them.
2. Under **Token**, press **Reset Token** and copy the token. Discord shows it once.

The bot needs no other switch on that page. It asks Discord for three kinds of event and no more:

| Event group | Why |
| --- | --- |
| Messages in servers | Read the standup channel. |
| Direct messages | Read standup notes a person sends the bot. |
| Message content | Read the words of both. |

### 3. Give the bot the token

```sh
uv run hygienebot connect discord
```

It asks for the token and hides what you paste. The token is stored encrypted in the data directory. The check that follows will say the bot is in no server yet, which is the next step.

For a container or an automated setup, use the environment variable `HYGIENEBOT_DISCORD_BOT_TOKEN`, set the same way as the Slack tokens above. Do not type a token on a command line.

### 4. Add the bot to your server

```sh
uv run hygienebot discord invite
```

The command prints a link. Open it, choose the server and press Authorize. You need the Manage Server permission there. The link asks for the three permissions the bot needs:

| Permission | Why |
| --- | --- |
| View Channels | See the standup channel. |
| Send Messages | Write the go-live announcement in it. |
| Read Message History | Take in what was written while the bot was off. |

If the standup channel is private, add the bot's role to it in the channel's settings.

### 5. Check it and say hello

```sh
uv run hygienebot doctor
```

```text
  [OK]      Discord (required): Connected to Acme Sandbox as hygienebot. The gateway connects.
```

The check proves the token, that the bot may read message content, and that it is in a server. Then it connects to the gateway, signs in, waits until Discord says the bot is ready, and leaves. The report never shows the token.

Discord names people and channels by numbers. To copy them, open **User Settings**, **Advanced**, and switch on **Developer Mode**. Then right-click a person and choose **Copy User ID**, or right-click a channel and choose **Copy Channel ID**. `hygienebot team set` takes these IDs where it takes Slack's.

```sh
uv run hygienebot hello --to USER_ID
```

The message arrives under **Direct Messages** in Discord, from the bot. Discord delivers it only to someone who shares a server with the bot and allows direct messages from that server's members.

### When the Discord check fails

| The report says | What to do |
| --- | --- |
| Discord did not accept the bot token | Press Reset Token on the Bot page and run `hygienebot connect discord` again. |
| The value is not a Discord bot token | The Client Secret or the Public Key was pasted. The bot token has three parts with dots between them. |
| The bot may not read what people write | Switch on Message Content Intent on the Bot page and save. |
| The bot is in no server yet | Run `hygienebot discord invite` and open the link. |
| The gateway did not connect | Try again. If it keeps happening, something between the bot and Discord may be blocking WebSocket connections. |

### What the Discord connection does

With `hygienebot serve` running, the bot keeps one connection to Discord's gateway open. The bot makes that connection itself, so Discord never needs an address to reach the bot. Over it arrive the messages people write, their edits and deletions, each button pressed under the bot's own messages, and each form sent. If the connection goes quiet the bot replaces it and picks up where it stopped.

When it starts, and every 15 minutes after that, the bot also asks Discord for the standup channel's recent history. Messages inside a thread are not read: a thread is a channel of its own in Discord.

Three things differ from Slack:

- A message holds at most four questions. More go in a second message.
- Discord takes one answer to a button press, within three seconds. The bot answers a Reject with the form that takes a note. If the bot is too slow to show the form, the Reject counts without a note.
- The form's button always reads Submit.

## Jira Cloud

Use a dedicated account for the bot, so its changes are easy to tell apart, and give that account access only to the team's projects.

1. Sign in to Atlassian as the bot account and create an API token under Security, API tokens. A token lasts at most 365 days.
2. Run `uv run hygienebot connect jira`. It asks for the site address, the account's email and the token, and hides the token as you paste it.

From the environment, the settings are `HYGIENEBOT_JIRA_SITE_URL`, `HYGIENEBOT_JIRA_EMAIL` and `HYGIENEBOT_JIRA_AUTH`, and the token is `HYGIENEBOT_JIRA_API_TOKEN`.

The check signs in and counts the projects the account can see. A token that is rejected, an account with no project, and a site address that is not Jira each get their own message. The client reads who the bot is, projects, issues, a bounded search that can leave out finished issues, and the statuses an issue may move to. It can also move an issue to an allowed status, confirming afterwards that it got there, add a comment, and create an issue. An accepted proposal uses the first two, and setting up a test team uses the third.

The bot account needs permission to move issues and to comment in the team's project. If it may not comment, an accepted change still moves the ticket, and the bot says that its comment is missing.

A scoped token, which a service account always has, must call Atlassian's gateway instead of the site. Choose `service_account` as the sign-in method and the client finds the right address itself.

## What is sent to the model

The check sends one fixed sentence that asks for the sum of two and two, and nothing about your team.

Reading a standup update sends the model that person's words and, for each ticket the update is compared with, its key, title and status and the statuses it may move to. With a local model, none of that leaves the machine. With a hosted provider, it goes to the provider.
