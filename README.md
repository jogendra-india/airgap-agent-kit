# Airgap Agent Kit

**Pack a coding agent and an open model into one folder. Carry it to a Linux machine with no internet. Install it with one command, then prove that nothing tries to leave.**

![A stock agent gets stuck behind a closed network because it tries to reach three sites. The same agent installed from this kit fixes a bug, and nothing tries to leave.](docs/demo.svg)

"Runs with a local model" is not the same as "runs with no internet". Coding agents fetch things in the background: model lists, plugins, even the search tool they depend on. On a machine with no way out, that shows up as an agent that freezes, or loses its search tools, without saying why.

This kit gives you a bundle where those downloads are already inside or switched off, and a recorder that shows it.

## Quick start

On a Linux machine **with** internet (Python 3.9 or later, no Docker needed):

```bash
pip install git+https://github.com/jogendra-india/airgap-agent-kit
airgap-kit pack
```

It prints what it is about to download and under which licences, checks every file against a pinned checksum, and ends with this:

```
Bundle ready: airgap-agent-bundle (3.0 GB)
Fingerprint:  add55f7c...

Copy the whole directory to the offline machine, then run there:
  ./install.sh --expect add55f7c...
```

On the machine **without** internet (Linux x86_64, no root needed):

```bash
./install.sh --expect add55f7c...
airgap-agent check
cd your-project && airgap-agent
```

`airgap-agent` opens the agent in your project. For a single task, use `airgap-agent run "The tests fail. Find the bug and fix it."`

## What is in the bundle

| Part | What it is | Licence |
|---|---|---|
| Agent | [opencode](https://opencode.ai) 1.19.6 | MIT |
| Search tool | [ripgrep](https://github.com/microsoft/vscode-ripgrep), which opencode otherwise downloads on first use | MIT |
| Model server | [llama.cpp](https://github.com/ggml-org/llama.cpp) for CPUs, with the C library it was built against | MIT, plus the licences of the system libraries |
| Model | [Qwen3.5 4B](https://huggingface.co/Qwen/Qwen3.5-4B) by default, or [another one](#choosing-a-model) | Apache-2.0 |
| Kit | installer, launcher and network recorder, all plain scripts you can read | MIT |

This repository holds none of those programs or models. `airgap-kit pack` fetches them from npm and Docker Hub to your machine. Their licence texts go into the bundle, next to a `manifest.json` with the source and digest of every part.

## Seeing what an agent tries to reach

The recorder is useful by itself. It runs any command with no network and lists every host the command tried to contact:

```bash
airgap-kit watch -- opencode run "Say goodbye instead of hello"
```

These are results for opencode 1.19.6, with a scripted stand-in for the model that makes the agent read, search, edit and run a command:

| Setup | Tried to reach | Result |
|---|---|---|
| Stock, ripgrep not installed | `models.opencode.ai`, `registry.npmjs.org`, `github.com` | freezes at its first search* |
| Stock, ripgrep installed | `models.opencode.ai`, `registry.npmjs.org` | finishes |
| This kit | nothing | finishes |

\* This is what happens where packets vanish without an answer, as behind many firewalls. On a machine with no network at all, stock opencode does finish, but its two search tools fail.

`airgap-agent check` repeats the last row on your own machine, so you don't have to take this table's word for it.

How it works: the command gets its own Linux network namespace whose only way out is a virtual device that the recorder reads. Name lookups get a made-up answer, so a connection is listed under the name it was meant for. No packet leaves the machine. It is [one Python file](src/airgap_agent_kit/bundle/egress.py) with no dependencies.

## Choosing a model

```bash
airgap-kit models                        # the list
airgap-kit pack --model qwen3.5-9b       # one from the list
airgap-kit pack --model ai/gpt-oss:20b   # other GGUF models in a container registry
airgap-kit pack --gguf my-model.gguf     # a file you already have
airgap-kit pack --no-model               # no model: your site already runs a server
```

With `--no-model`, or to share one GPU server between many people, point the install at any OpenAI-compatible server on the closed network:

```bash
./install.sh --endpoint http://10.0.0.5:8000/v1 --endpoint-model my-model
```

If a model's licence is not one of the common permissive ones, packing stops and asks you to read it first.

For a FAT32 drive, which can't hold files over 4 GB, add `--split 3900M`. The installer joins the parts.

## What was tested

Everything here ran on one 4-core Intel Xeon server at 2.1 GHz with no GPU, on 24 December 2026. The offline runs were in containers started with `--network none`, so there was no route out at all. It has not been tried on a separate physical machine with a USB drive yet.

| What | Result |
|---|---|
| Qwen3.5 4B fixes the bug in [`examples/discount-bug`](examples/discount-bug) offline | 4 of 4 runs, about 3 to 5 minutes each. Three were on builds just before this version, one on this version |
| Qwen3.5 4B, writing speed | about 5 tokens per second |
| Qwen3.5 2B on the same bug | failed: it was still going round in circles after 10 minutes, in the one run tried. Use it to try the kit, not to fix code |
| Qwen3.5 2B, writing speed | about 10 tokens per second |
| Install and `airgap-agent check` as an ordinary user, on Ubuntu 18.04 and CentOS 7, with Qwen3.5 2B | files and model pass; the network check is skipped, since it needs Python 3.8 |
| Install on Debian 11, Ubuntu 24.04 and Rocky Linux 8 | installs, and all three programs start |
| `--endpoint`, with the model server in another container on a closed network | connects, and `check` passes |
| `--split`, joined again by the installer | works |

Not run yet: the 9B and 35B models, other models passed with `--model`, a GPU server behind `--endpoint`, and llama.cpp images passed with `--server-image`. If you try one, an issue with the result helps.

The unit tests need no downloads. [`tests/full_check.sh`](tests/full_check.sh) repeats the main offline run from packing to the fixed bug.

## Limits

- **Small models make small-model mistakes.** A 4B model can fix a contained bug. It is not a replacement for a large hosted model. Review what it changes.
- **It is slow on a CPU.** Reading its instructions takes the 4B model about a minute on the test machine, once per server start. After that, each step takes 10 to 30 seconds.
- Bundles are for Linux on x86_64 with glibc. There is no ARM, macOS, Windows or Alpine bundle, and the packed server does not use a GPU. For a GPU, use `--endpoint`.
- The fingerprint tells you that a bundle is the one you packed. It says nothing about whether the programs inside are safe. That is still your review to do.
- The recorder sees what happens while it watches. It can't see a connection that a program would only make another day, or one made for it by a different service through a Unix socket.
- The recorder needs unprivileged user namespaces or root. On Ubuntu 24.04, run `sudo airgap-agent check` or skip that step.
- A project with its own `.opencode` folder makes opencode look for a plugin package on npm. With no network, that fails in the background and does no harm.
- Your own commands and tools can still use the network if the machine has one. The kit makes the agent work without internet. It does not build a firewall.

## How it differs from other projects

- **[code-stick](https://github.com/MuhammadUsmanGM/code-stick)** also uses opencode, and runs it with Ollama straight from a USB stick on Windows, macOS and Linux. Choose it to carry an agent between personal computers. This kit installs on one Linux machine instead, and its focus is evidence: pinned digests, a manifest, licence texts, and a test that shows what tries to leave.
- **Doing it by hand** works. It means finding each background download, moving it over and switching it off, and doing that again for each release. The recorder in this kit is how its own list was made.
- **Ollama or llama.cpp alone** give you the model server. This kit adds the agent, the settings that keep it offline, and the check.

## Commands on the offline machine

```
airgap-agent                open the agent in the current directory
airgap-agent run "TASK"     do one task and exit
airgap-agent check          test the files, the model and the network isolation
airgap-agent watch -- CMD   list what any command tries to reach
airgap-agent start | stop | status | logs
airgap-agent licenses
airgap-agent uninstall
```

The model server listens on 127.0.0.1 only, with a random key made for each user. It keeps running after the agent exits, so the next start is quick. `airgap-agent stop` ends it.

Settings such as context size and threads are in `~/.config/airgap-agent/settings`.

## Development

```bash
python3 -m unittest            # about 15 seconds, no network
tests/full_check.sh            # real programs, real model, in a container with no network
```

## Licence

[MIT](LICENSE) for this repository. The parts that `airgap-kit pack` downloads keep their own licences. If you pass a bundle on to someone else, those licences apply to you too, including the LGPL and GPL terms of a few system libraries.
