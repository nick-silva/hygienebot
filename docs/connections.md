# Connections

The bot needs three connections to do its job: chat, a tracker and a language model. This page says which ones can be made today and how.

| Connection | Today |
| --- | --- |
| Language model | A local model through [Ollama](https://ollama.com). Hosted providers with an API key come later in milestone M0. |
| Slack | Not built yet. Demo mode uses a stand-in. |
| Jira Cloud | Not built yet. Demo mode uses a stand-in. |

The [roadmap](roadmap.md) shows the order.

## Settings come from the environment, for now

Until the setup wizard exists, a connection's settings are environment variables named `HYGIENEBOT_<CONNECTION>_<SETTING>`. The wizard will store the same settings in the bot's database.

## A local model

You need Ollama running, and a model pulled into it.

| Variable | Meaning | Default |
| --- | --- | --- |
| `HYGIENEBOT_LLM_MODEL` | The model's name, as the model server lists it | None. Setting it is what connects the model. |
| `HYGIENEBOT_LLM_BASE_URL` | The address of the model server | `http://127.0.0.1:11434` |
| `HYGIENEBOT_LLM_PROVIDER` | `ollama`, the only provider built so far | `ollama` |

Then ask the bot to check it. In bash:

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
  [OK]      Language model (required): llama3.2 on Ollama returned valid structured output. It took 11 seconds, 6 of them loading the model. The model is entirely on the GPU.
```

`doctor` still ends with "at least one required connection needs attention" and exit code 1, because Slack and Jira cannot be connected yet.

The first run creates the bot's data directory. See [Security and keys](security.md) for where that is and what it holds.

### What the check does

1. **Asks the GPU guard**, if this machine has one. See the next section.
2. **Reaches the model server** and reads its list of installed models.
3. **Makes one small call** that must come back in a fixed structure: two named fields with the right types. The bot's real work depends on this ability, so a model that cannot do it fails the check.
4. **Reports the speed**, and how much of the model is on the GPU. A model that does not fit on the graphics card spills onto the processor and answers many times slower. That is the usual cause of a slow local model.

The connector uses Ollama's own interface and passes the required structure as a JSON schema, which the server enforces while the model writes. Some local models write out their reasoning before they answer. The connector ignores that text, but those models take longer for the same answer.

### When the check fails

| The report says | What to do |
| --- | --- |
| Nothing answered at the address | Start Ollama, or correct `HYGIENEBOT_LLM_BASE_URL`. |
| The model is not installed | Run `ollama pull` with the model's name, or pick one from the list the report shows. |
| The server did not answer the way Ollama does | The address belongs to some other service. Correct it. |
| It answered, but not in the requested structure | Choose a model that supports structured output. |
| The model was not called, because of the GPU guard | Run the check through the guard, as below. |
| The settings are not valid | The report names the setting. Correct it or add the one that is missing. |

## When the graphics card is shared

If a container on the same machine uses the same GPU, set up the [GPU guard](gpu-guard.md). On a machine with a guard file, the bot calls a local model only inside a guarded run:

```sh
uv run hygienebot gpu run -- uv run hygienebot doctor
```

The guard stops the listed containers first, and afterwards unloads the model and starts them again. Outside a guarded run the check fails without calling the model, and says so.

A model server on another machine is not guarded, because its GPU is not this machine's.

## What is sent to the model

The check sends one fixed sentence that asks for the sum of two and two. Nothing about your team is sent, because nothing about your team exists in the bot yet. With a local model, nothing leaves the machine at all.
