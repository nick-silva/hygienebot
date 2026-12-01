# GPU guard

A local model needs most of a graphics card's memory. If a container on the same machine uses that card too, running both at once fails in confusing ways. One of them runs out of memory, or the model quietly falls back to the processor and becomes very slow.

The GPU guard gives a local-model run the card to itself. It keeps one promise: **the local model and a listed container are never on the GPU at the same time.**

You need it only when all three of these are true:

- you use a local model, not a hosted one;
- the model server runs on the same machine as the bot;
- a container on that machine uses the same GPU.

Otherwise skip this page. Nothing here is switched on until you create the guard file.

## What a guarded run does

```sh
hygienebot gpu run -- COMMAND
```

1. **Checks** every container in the guard file. If one is in the middle of a job, or the guard cannot confirm what it is doing, the run is refused and nothing is stopped.
2. **Stops** each listed container that is running. This is a full `docker stop`, not a pause, so the container holds no GPU memory.
3. **Runs** the command.
4. **Unloads** every model from the model server, and waits until the server confirms it holds none.
5. **Starts** the containers it stopped.

Step 5 happens only after step 4 succeeds. If the model cannot be unloaded, the containers stay stopped and the command says so. A container that was not running before the command is never started.

Whenever something is unclear, the guard picks the outcome that keeps its promise: it refuses to start, or it leaves a container stopped and tells you.

## The bot's own calls

Once a guard file exists, the bot itself calls a local model on this machine only inside a guarded run. Outside one, a call is refused before it reaches the model server, and the message says to use `hygienebot gpu run`. Inside one, the bot still checks the listed containers before every call, so a container that someone starts halfway through is noticed.

This is what keeps the model from being left in memory after a stray call. A model server on another machine is not affected.

## The guard file

The file describes the machine, not one install, so it lives in your settings folder and survives a reset of the bot's data directory.

| System | Location |
| --- | --- |
| Windows | `%APPDATA%\hygienebot\gpu-guard.toml` |
| macOS and Linux | `~/.config/hygienebot/gpu-guard.toml`, or under `$XDG_CONFIG_HOME` when that is set |

Set `HYGIENEBOT_GPU_GUARD_FILE` to keep it somewhere else.

```toml
# Where the local model server listens. This is the default.
model_server = "http://127.0.0.1:11434"

[[container]]
name = "image-studio"
# Optional: an address that reports the container's work as JSON.
busy_url = "http://127.0.0.1:9000/queue"
# The container counts as busy when any of these fields is non-empty.
busy_fields = ["running", "pending"]

[[container]]
name = "upscaler"
```

| Setting | Meaning |
| --- | --- |
| `model_server` | The address of the local model server. The guard speaks [Ollama](https://docs.ollama.com/api)'s HTTP interface to list and unload models. |
| `name` | The container's name, exactly as `docker ps` shows it. |
| `busy_url` | An address that returns a JSON object describing the container's work. Leave it out if the container has none. |
| `busy_fields` | Fields of that object to look at. A non-empty list, a number above zero or `true` means work is in progress. |

Rules the guard enforces:

- **The file may not sit inside a git repository.** It names things on your machine, and this project's own repository is public.
- **A file that exists but cannot be used is an error.** A typing mistake stops the run. It never counts as "no guard".
- **`hygienebot gpu run` refuses to work without a file.** A missing file must not pass for a free GPU. When nothing shares the GPU, an empty file is enough.
- **A status address that fails counts as "cannot tell"**, and the run is refused. It never counts as idle.

A container with no `busy_url` is stopped without a busy check, because the guard has no way to see a job in progress.

## Commands

| Command | What it does | Changes anything? |
| --- | --- | --- |
| `hygienebot gpu status` | Shows each listed container, what the model server holds, and whether a guarded run could start | No |
| `hygienebot gpu run -- COMMAND` | Runs the command with the GPU to itself, as described above | Stops and starts listed containers, unloads models |
| `hygienebot gpu release` | Finishes a run that was interrupted: unloads models, then starts the containers that run left stopped | Yes |

`hygienebot gpu status` on a machine with one idle container:

```text
GPU guard file: ~/.config/hygienebot/gpu-guard.toml

Containers that share the GPU
  [RUNNING] image-studio: running; its status address reports no work in progress

Local model server at http://127.0.0.1:11434: running, with no model in memory

Result: a guarded run can start. It will stop image-studio first and start it again afterwards.
```

Exit codes of `hygienebot gpu run`:

| Code | Meaning |
| --- | --- |
| The command's own | The command ran, and the GPU was handed back |
| 2 | The guard file is missing or unusable, or no command was given |
| 3 | The run was refused. Nothing was stopped and the command did not start |
| 4 | The command succeeded, but the GPU could not be handed back cleanly |
| 126 | The command was found but could not be started |
| 127 | The command was not found |

## When something goes wrong

**"is in the middle of a job".** A listed container has work running or queued. Wait for it to finish and run the command again.

**"Could not tell whether the container … is running".** Docker did not give a clear answer. It may be starting, the account may lack access to it, or the container may be paused. A paused container still holds its GPU memory, so the guard will not treat it as stopped.

**A container shows as `[MISSING]`.** Docker has no container by that name. It may have been removed, or the name in the guard file may be misspelled. `hygienebot gpu status` lists the containers that are running, to compare.

**A run was interrupted.** If the terminal was closed or the machine restarted, the containers are still stopped. The guard wrote down which ones before it stopped them. `hygienebot gpu release` starts them again, and so does the end of the next guarded run.

**"Another guarded run is using the GPU".** Only one guarded run can hold the GPU. The lock belongs to the running process and disappears with it, so it cannot be left behind by a crash.

## Limits

- **It knows only the containers you list.** A container you did not list, or a program using the GPU outside a container, is not seen.
- **It needs the `docker` command and runs on the machine itself.** A bot running inside a container cannot stop its neighbors, and should not be given the access that would take.
- **It unloads every model the server holds**, not only the one the command used.
- **It guards the bot's own calls, not other programs.** Anything else on the machine that talks to the model server is outside its reach.
