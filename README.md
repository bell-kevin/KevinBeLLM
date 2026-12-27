<a name="readme-top"></a>

# KevinBeLLM: private local AI

A private AI chat that runs at home. A 27B model on two consumer graphics cards
answers your questions, looks things up when it needs to, and shows its sources.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshots/chat-dark.webp">
  <img src="docs/assets/screenshots/chat-light.webp" alt="KevinBeLLM in a browser on a computer. It answers &quot;Do I need an umbrella in Seattle tomorrow?&quot; and lists its two weather sources under the answer.">
</picture>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshots/phone-answer-dark.webp">
    <img src="docs/assets/screenshots/phone-answer-light.webp" width="36%" alt="KevinBeLLM on a phone. It says what petrichor means and lists Wiktionary as its source.">
  </picture>
  &nbsp;
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshots/phone-start-dark.webp">
    <img src="docs/assets/screenshots/phone-start-light.webp" width="36%" alt="The start page on a phone, with four example questions to tap.">
  </picture>
</p>

<sub>Pictures from a test copy of the app. The same 27B model answered, in its smaller preset (IQ4_XS).</sub>

https://bell-kevin.github.io/KevinBeLLM/

https://assistant.kevin-bell.com/

## Run it on your own computer

You need:

- A 64-bit Intel or AMD computer with Ubuntu 24.04 or 26.04.
- An NVIDIA card, with 16 GB of memory or more for good speed. Two cards count together.
- 16 GB of RAM, or 32 GB if the model doesn't fit on your cards.
- About 35 GB of free disk space.

The model comes in two sizes. Pick one by the memory on your cards:

| Card memory | Preset | What to expect |
| --- | --- | --- |
| 24 GB or more | `27b-q5_k_s` | The whole model fits on the cards. This is the one the project's own server uses. |
| 16 GB to 23 GB | `27b-iq4_xs` | All or nearly all of it fits on the cards. |
| 8 GB to 15 GB | `27b-iq4_xs` | Part of it runs on the processor, so answers come much slower. |

**1. Check the card.** This should list it. If the command is missing, run
`sudo ubuntu-drivers install` and restart.

```bash
nvidia-smi
```

**2. Install the tools.**

```bash
sudo apt update
sudo apt install -y git curl openssl build-essential cmake ninja-build podman pipx
pipx install podman-compose
```

Then the CUDA compiler. RTX 50 cards need version 12.8 or newer, which comes
[from NVIDIA](https://developer.nvidia.com/cuda-downloads) instead.

```bash
sudo apt install -y --no-install-recommends nvidia-cuda-toolkit
```

**3. Get KevinBeLLM and build llama.cpp**, the program that runs the model. The build is
made for your processor and cards, and can take half an hour.

```bash
git clone https://github.com/bell-kevin/KevinBeLLM.git
cd KevinBeLLM
./scripts/cluster/install-llama-cpp.sh
```

**4. Download the model**, with the preset you picked. It is 14 to 19 GB. If the download
stops, run the same line again and it goes on.

```bash
./scripts/cluster/download-model.sh --preset 27b-q5_k_s
```

**5. Start it.** The first start also builds the app and its search engine.

```bash
./scripts/cluster/install-services.sh --enable-now
./scripts/start.sh
./scripts/show-login.sh
```

Open <http://127.0.0.1:3000> and sign in with the email and password that the last line
shows. Change the password with **Change password** in the side menu.

Good to know:

- **Something isn't working:** `./scripts/doctor.sh` checks every part, and
  `journalctl --user -u kevinbellm-llama.service -e` shows what the model server says.
- **Start with the computer:** run `./scripts/install-autostart.sh` once.
- **Stop:** `./scripts/stop.sh`, then `systemctl --user stop kevinbellm-llama.service` to
  free the cards.
- **Update:** `git pull --ff-only`, then `./scripts/start.sh`.
- **From your phone:** the app only answers on the computer it runs on. The
  [remote access guide](infra/cloudflare/README.md) opens it to you alone, with a domain of
  your own.
- **Docker instead of Podman:** leave out `podman` and `podman-compose`, and run
  `./scripts/select-container-engine.sh docker` before `start.sh`.
- **No NVIDIA card:** leave out step 1 and the CUDA compiler, add `--cpu-only` to
  `install-llama-cpp.sh`, and pick `27b-iq4_xs`. That is only good for a look around: an
  answer can take ten minutes or more, or run out of time.
- **Other settings:** `~/.config/kevinbellm-cluster/standalone.env` holds the model, the
  cards, and how much of their memory to leave free.

## How the project's own server is set up

KevinBeLLM is an AGPL-licensed, self-hosted AI workspace served from owned
Ubuntu hardware. The everyday architecture is deliberately simple:

```text
Remote browser
  -> Cloudflare Access
  -> outbound-only Cloudflare Tunnel
  -> Server host: KevinBeLLM login + app + standalone llama-server
                  Qwen3.8-27B Q5_K_S layer-split over an RTX 3060 12 GiB
                  and an RTX 3070 8 GiB in the same host
```

Both GPUs sit in the server: the RTX 3070 occupies its PCIEX1_1 slot on a riser,
so the everyday model spans the two cards without a network hop. The app and
model API are not published directly to the LAN or Internet; SSH is the only
LAN-facing administration service, and remote web traffic arrives through an
outbound Cloudflare Tunnel.

The public [GitHub Pages site](https://bell-kevin.github.io/KevinBeLLM/) is only a static project landing
page. It has no login form, runtime probe, model-health indicator, analytics, or
private configuration. Authorized users enter the actual assistant at
<https://assistant.kevin-bell.com/>, first through Cloudflare Access and then
through KevinBeLLM's own login.

## Hardware and model

| Role | GPU | Nominal VRAM | Link | Workload |
| --- | --- | ---: | --- | --- |
| Server, primary | NVIDIA GeForce RTX 3060 | 12 GiB | PCIe 2.0 x16 | App, and layers 0-n of the everyday model |
| Server, secondary | NVIDIA GeForce RTX 3070 | 8 GiB | PCIe 2.0 x1 riser | Remaining layers of the same model |

Both GPUs are Ampere devices with CUDA compute capability 8.6, so they share the
same pinned llama.cpp source revision and CUDA build configuration. Their 20 GiB
of nominal VRAM is about 19.3 GiB usable by llama.cpp and remains two separate
memory pools: capacity adds, bandwidth does not, and CUDA contexts, compute
buffers, KV cache, and display use consume part of each card.

The x1 riser costs far less than it looks like it should. Layer splitting moves
only one hidden-state vector per boundary, so against the 3070 alone the split
loses about 11% of prefill and 7% of decode. Prefill remains the link-sensitive
part. The earlier IQ4_XS sweep found that raising `--ubatch-size` from 512 to
1024 reduced prefill from 470 to 458 tokens/second and 2048 exhausted VRAM. The
larger deployed Q5_K_S quant uses the separately tested, tighter batch 512 and
ubatch 128 configuration.

`CUDA_DEVICE_ORDER=PCI_BUS_ID` is set on the service because CUDA otherwise
orders devices fastest-first, which silently makes `CUDA0` the smaller 3070.

The server's deployed model is preset `27b-q5_k_s`:
`Qwen3.8-27B-UD-Q5_K_S.gguf`
from `unsloth/Qwen3.8-27B-GGUF`, pinned at immutable revision
`4ca720788d1e01f1bff70c033e0d0028fd02e502`, verified against its exact
18,665,753,504-byte size and
SHA-256 `d8d62ffcf84d42658dd6ccf9782b4d0404700af78b26d750507510c7597b5bfe`,
with mismatched files refused. Every model layer remains on the GPUs, split
`--tensor-split 67,33` across the two cards, with a per-tensor override that
moves layer 43's three feed-forward matrices onto the 3070 so the 45,056-token
context fits.

The download helper supports two checksum-pinned presets at that revision. The
deployed `27b-q5_k_s` preset is the measured everyday configuration;
`27b-iq4_xs` remains the smaller, checksum-verified rollback preset.

On the same original 14-case quality corpus and seed `424242`, IQ4_XS passed
13/14 (92.86%) and the stable all-GPU Q5_K_S configuration passed 14/14 (100%).
Q5_K_S gained the instruction-following case, lost none, and introduced no
regression in the protected calibration or long-context categories. This is a
useful same-hardware regression result, not a statistically broad estimate of
general intelligence. The corpus has since grown to 16 cases; the current
45,056-token result is recorded under the quality harness below.

The checked-in fixed-corpus throughput benchmark runs Qwen's official
non-thinking sampler (`temperature=0.7`, `top_p=0.8`, `top_k=20`, `min_p=0`,
`presence_penalty=1.5`, and `repeat_penalty=1`) with a fixed seed, one warm-up,
three measured repetitions, and exactly 128 output tokens per request.
On that benchmark's 128-token outputs the deployed Q5_K_S configuration
measures about 20-21 decode tokens/second with MTP acceptance near 0.6, while
longer real answers have reached about 30-33; a 15,395-token prompt evaluated
at 377 tokens/second and a cold 43,104-token prompt at 353. These are
observations from the deployment, not guarantees across output types or other
hosts.

For historical comparison, rebuilding llama.cpp for the FX-8370's actual
`bdver2` ISA (with its unavailable LWP instruction explicitly disabled) raised
the former IQ4_XS tool-schema path's median decode from 27.90 to 29.00
tokens/second (+4.0%). Its already GPU-sampled Fast path remained effectively
flat at 34.38 to 34.53 tokens/second (+0.4%), and its cold 14,879-token prompt
prefilled at about 466 tokens/second. Output hashes were identical across those
baseline and optimized IQ4_XS builds.

Speculative draft depth was separately swept over 1, 2, 3, 4, and 6; depth 2 is
the peak, while deeper drafts lose badly on this model. Raising the draft
probability threshold also reduced both sampling paths, so the service retains
`--spec-draft-n-max 2 --spec-draft-p-min 0` with Q5_K_S.

The earlier IQ4_XS cache probe measured about 1.6 s to first token for a short
prompt. On an 8.3k-token divergent prefix, `--ctx-checkpoints 8 --cache-ram
4096` restored 8,249 tokens and reduced its measured time to first token from
about 17.3 s to 1.8-1.9 s. The system prompt therefore stamps only the UTC
*date*; a per-request timestamp there would invalidate the reusable prefix on
every turn.

Run the same sequential Fast and tool-schema corpus through an SSH-forwarded
loopback endpoint with:

```bash
python3 scripts/cluster/benchmark-inference.py \
  --base-url http://127.0.0.1:18080
```

The harness rejects incomplete output and unexpected prompt-cache hits, reports
time to first token, prefill/decode rates, MTP acceptance, and output hashes, and
can emit JSON for before/after comparisons. Use `--help` for long-context and
explicit cache-reuse probes.

Throughput is not intelligence. Run the separate deterministic, exact-answer
quality corpus before and after a model or inference change:

```bash
python3 scripts/cluster/evaluate-quality.py \
  --base-url http://127.0.0.1:18080 \
  --profile reasoning --json > /tmp/kevinbellm-quality-baseline.json

python3 scripts/cluster/evaluate-quality.py \
  --base-url http://127.0.0.1:18080 \
  --profile reasoning \
  --compare /tmp/kevinbellm-quality-baseline.json \
  --fail-on-regression
```

The 14 original cases cover reasoning, coding, instruction following,
calibration, grounded tool use, and long-context retrieval. Two long-thinking
reasoning cases added on 2026-09-02, an integer-area triangle count and a
five-house logic grid, each need roughly 9,000 to 10,500 tokens of `xhigh`
thinking at seed `424242`, so the 16-case gate now exercises the Think ceiling
and the forced-answer reasoning budget that the shorter cases never reach; each
result records whether llama.cpp had to force the answer. The harness uses
the production `xhigh` thinking profile, output ceiling, and reasoning budget
by default, scores only the answer after its required `FINAL:` marker, and
refuses non-loopback endpoints. Its **Local
Quality Score** is a regression signal for this deployment, not an Artificial
Analysis Intelligence Index score.

The 45,056-token configuration scored 15/16 at seed `424242` on 2026-09-03
against the 32,768 baseline's 16/16. Both long-thinking cases passed: the
triangle count needed 20,511 tokens and was correctly forced to answer by the
reasoning budget, and the logic grid took 14,360. The one miss, the
instruction-following string transform, is a coin flip for this model under
either configuration: it passed 9 of 24 seeds at 45,056 and 10 of 24 at
32,768, so the gate's single-seed regression flag reflects seed noise rather
than the context change.

The Q5_K_S deployment uses a `q4_0` K/V cache to retain a 45,056-token context
while keeping every model layer on the GPUs. The layer split can only move
whole layers, and layer 43 alone weighs 498 MiB, so the unit also moves that
layer's three 58 MiB feed-forward matrices to the 3070 with a per-tensor
override; layer 44 already runs there, so the move adds no PCIe hop. Measured
on 2026-09-03, 49,152 tokens ran out of memory on the 3060 at every split, and
36,864 without the override left it only 18 MiB. After the full quality run at
45,056, peak memory was 11,850/12,288 MiB on the RTX 3060 and 7,615/8,192 MiB
on the RTX 3070. That leaves little primary-GPU margin, which is why the
measured batch, ubatch, cache precision, `67,33` split, and override belong to
this quant as one tested configuration rather than independent knobs.
Throughput did not move: the same benchmark measured 19.9 and 20.1 decode
tokens/second (fast and tool-schema paths) before the change and 21.0 and 20.4
after, with prefill at 91 and 259 versus 92 and 248 tokens/second on its short
prompts, and a cold 43,104-token prompt prefilled at 353 tokens/second.

After the 2026-09-30 in-place upgrade to Ubuntu 26.04 LTS, the same benchmark
on 2026-10-25 measured 21.9 and 21.4 decode and 99 and 245 prefill
tokens/second with byte-identical fixed-seed outputs, and each GPU kept about
120 MiB free at the benchmark's peak. The
[cluster helper guide](infra/cluster/README.md) has the memory details and
upgrade notes.

## Cold boots and remote availability

The server uses full-disk encryption. After power loss or shutdown, someone must
physically switch on the server and enter its LUKS passphrase; Wake-on-LAN and
SSH cannot bypass that pre-boot step. Once it is unlocked, enabled user services
can restore inference, the app, and the outbound connector without a graphical
login.

This repository intentionally does not publish current uptime, unlock state,
model availability, internal addresses, or service health.

## Deployment and administration

For your own computer, follow [Run it on your own computer](#run-it-on-your-own-computer).
[The cluster helper guide](infra/cluster/README.md) describes how the project's own
server is run. It covers:

- physical inventory and encrypted-boot behavior;
- stable router DHCP reservations without public port forwarding;
- fingerprint-verified, key-based SSH from Windows, plus optional password
  sign-in from other computers on the home LAN;
- the pinned llama.cpp source and CUDA configuration;
- the standalone llama.cpp systemd user service;
- checksum-verified model installation;
- KevinBeLLM startup, validation, benchmarking, and rollback;
- an outbound Cloudflare Tunnel protected by Cloudflare Access.

The checked-in cluster helpers and ignored private environment files are
documented in [infra/cluster/README.md](infra/cluster/README.md).

For private LAN maintenance from the Windows administration laptop:

```powershell
ssh kevinbellm-a
```

To open a laptop-local UI tunnel without publishing a LAN port:

```powershell
.\scripts\windows\Open-KevinBeLLMForward.ps1
```

For daily Zoo Code use, install the per-user automatic forward once:

```powershell
.\scripts\windows\Install-KevinBeLLMAutoForward.ps1
```

It starts in the background at Windows logon, reconnects after network or sleep
interruptions, and stores no SSH password or Zoo API token. Check it with
`Get-KevinBeLLMAutoForwardStatus.ps1`; remove it with
`Uninstall-KevinBeLLMAutoForward.ps1`. The task runs without elevation and
references this checkout by absolute path, so rerun the installer if the
repository moves.

Then visit <http://127.0.0.1:3000>. Direct forwarding of the llama API is
available only as an explicit foreground diagnostics option:

```powershell
.\scripts\windows\Open-KevinBeLLMForward.ps1 -ForwardLlamaApi
```

On the server, the application lifecycle is:

```bash
./scripts/start.sh
./scripts/status.sh
./scripts/doctor.sh
./scripts/stop.sh
```

The deployed application uses the local llama.cpp OpenAI-compatible endpoint:

```dotenv
INFERENCE_BASE_URL=http://127.0.0.1:8080
DEFAULT_MODEL=kevinbellm-27b
PREFERRED_MODELS=kevinbellm-27b
```

The inference address is required to remain on loopback.

## Zoo Code for VS Code

KevinBeLLM now exposes a Bearer-authenticated OpenAI Chat Completions adapter for
the official Zoo Code extension. A signed-in user re-enters their password to
create a named per-installation token, then configures Zoo Code's **OpenAI
Compatible** provider with the displayed Base URL, token, and model ID. Tokens
are shown once, stored only as digests on the server, expire, can be revoked
individually, and are revoked wholesale on password change.

The adapter authenticates both `/v1/models` and `/v1/chat/completions`, preserves
Zoo's native streamed tool calls, and reuses KevinBeLLM's model allowlist, GPU
queue, deadlines, response bounds, and per-user rate limit. It never exposes the
raw llama.cpp listener.

Follow [the complete Zoo Code guide](docs/ZOO_CODE.md) for Marketplace
installation, token creation, exact provider settings, the recommended SSH path,
the Cloudflare Service Auth path, rotation, and safe coding-agent permissions.
Never point Zoo Code at port 8080 or the diagnostic port 18080.

## Assistant behavior

Answers stream from llama.cpp as the model produces them, so visible text starts
at the model's time to first token instead of after the whole generation. The
terminating message carries the authoritative answer, so the live preview can
never diverge from the stored reply.

Under the message box is one choice: `Think` reasons first, and `Fast` answers right
away. Every lookup works in both. The page starts with `Think`, and remembers the last
choice in that browser.

`Fast` keeps sampling on the GPUs. Tool schemas require a grammar, which llama.cpp
currently samples on the CPU, so a Fast request carries none. The app describes the tools
in the prompt instead, in the wording of the model's own chat template, and reads the
calls from the model's text (`services/assistant-web/app/tool_text.py`). On the former
IQ4_XS configuration, a fixed-seed 256-token probe without a schema improved from 23.13
to 34.24 tokens/s (48%) with identical output. On the current Q5_K_S configuration the two
paths are close, at 21.9 and 21.4 tokens/s, so what makes `Fast` quicker there is that it
does not think first. `Think` sends the schema, and llama.cpp's grammar guarantees that a
call is well formed. In both, tool markup is kept out of the streamed answer.

The Zoo Code gateway defaults omitted reasoning effort to Qwen's deepest
official `xhigh` tier, preserves assistant reasoning across agent turns, and
selects the GPU sampling path automatically for plain-text requests with no
active tool or JSON grammar, including requests that explicitly set
`tool_choice: "none"`. Native tool-call requests retain the grammar-capable CPU
sampling path. Zoo's `high` and `max` names map to `xhigh`; an explicit `none`
selects non-thinking mode.

The model is told to look facts up before it answers, because its memory for names,
dates, numbers, and sums is less reliable than these tools:

| Tool | What it answers | Where it asks |
| --- | --- | --- |
| `web_search`, `news_search`, `fetch_web_page` | Current pages and reporting | SearXNG, Wikipedia, and the page itself |
| `wikipedia` | An article's introduction, or one of its sections | Wikipedia |
| `define_word` | What a word means | Wiktionary |
| `get_weather` | Conditions, forecast, sun times, UV, air quality, US alerts | Open-Meteo, National Weather Service |
| `calculate` | Exact arithmetic | Nowhere: worked out on this server |
| `convert` | Units; currencies at the latest reference rate | Units on this server; Frankfurter (European Central Bank) |
| `date_time` | Weekdays, US holidays, days between dates, time elsewhere, a time in another zone | This server; Open-Meteo's place search for a named place |
| `sports_scores` | Results, games being played, and coming games | SportScore; nflverse and SportsDataverse |
| `earthquakes` | Recent earthquakes near a place or worldwide | US Geological Survey |
| `on_this_day` | Historical events on a day | Wikipedia |
| `find_books` | Who wrote a book, or an author's books | Open Library |
| `search_huggingface_models` | Open AI models that are trending or most used now, with release dates | Hugging Face Hub |

The browser sends its time zone with each question. The server uses it for "today" and
to tell same-named towns apart (Aurora is in Colorado for a device on Mountain Time and
in Illinois for one on Central Time), and never passes it to a provider. A state or
country counts when somebody in the conversation named it. One that the model adds by
itself is only a hint, for a name that no nearby town has. A currency conversion sends
the two currency codes and not the amount. The calculator and the converter refuse
notation that people read in two ways, such as `80 + 15%`, and tell the model how to
write it instead.

An explanation of how something works, or why it happens, starts with the Wikipedia
article about it, with `Fast` and with `Think`. The rules alone did not get `Fast` to do
that, so the app adds a short note for the model beside a question whose words could ask
for an explanation. The page shows the question without it. A lookup only checks what the
article says, so a detail that is not in it still comes from the model's memory.

Times come out in the user's own zone. The server puts it in front of every time in a page
or a search result whose zone is known, so the model reads `5:30 PM MT (7:30 p.m. ET)`
and has no sum to do. That covers a table's column such as "Time (EST)" and a page that
says "All times Eastern". A time whose zone nobody states stays as it is, and so do
encyclopedia articles, weather, and the local time of another place.

Scores are read straight from sources that need no key, so they do not depend on the
search engines:

| Leagues | Source | How recent |
| --- | --- | --- |
| NBA, WNBA, college basketball, soccer | [SportScore](https://sportscore.com/) | Games being played included |
| NFL | [nflverse](https://github.com/nflverse/nflverse-data) | Soon after a game is over |
| College football, MLB | [SportsDataverse](https://github.com/sportsdataverse/sportsdataverse-data) | About once a day |

Bowl games come without their names, which the model looks up on the web. Hockey is
missing, because no open source of its results was found. The NHL's, NBA's,
MLB's, and ESPN's own feeds are left out, since their terms do not allow automated use.

A web page opens only at an address that the user gave or that a lookup returned in the
same conversation, so the model searches for a page instead of guessing where it is. Up
to 2 MB of a page is read, and what is about its subject comes ahead of what surrounds
it, without the menus. The chat template's own markup is taken out of every result before
the model reads it.

Search engines refuse a server that asks often. So searches go out one at a time, the
same words are not searched again within ten minutes, and an engine that refused is left
alone for as long, while the others are still asked. A search whose engines gave little
or no answer goes on with the news engines and with Wikipedia's own search, which is
open to everyone, and tells the model which engines failed.

The bounded tool loop's deployed limits are 20 calls over 12 rounds
(`MAX_TOOL_CALLS`, `MAX_TOOL_ROUNDS`), set above the 6-11 calls measured on
representative research questions so a harder one is not cut off mid-investigation;
a question that finishes sooner pays nothing for the headroom. Tool use sends
queries or URLs to public upstream services, then feeds their returned data into
local inference. Conversation history is retained only in the signed-in browser's
memory; a bounded history is sent with each chat request, and the app does not
persist transcripts in its database.

An answer keeps going when the browser loses its connection, such as when a phone
locks or changes networks. The page reconnects by itself and gets the rest, or the
finished answer, also after a reload. For that the server holds the last question
and its answer in memory, never on disk, and only for the session that asked. The
page has the server drop it once it has the whole answer. Otherwise a running
answer that no page reads stops after 10 minutes, or after 2 if another chat needs
the model, and a finished one is dropped after 30 minutes. Stop, signing out, and
changing the password end it at once. New conversation leaves it for `Undo` until the
next question goes out. Of an answer, the browser stores only its random id.

While the model looks something up, the page says "Looking it up…" and nothing about the
tools. Finished answers render as Markdown in the browser. The model may cite a tool's
public URL inline when it relies on that source; the app does not mechanically append a
`Sources` list to the answer. A separate citation card lists only the pages that the
answer used: the ones it links, and what the model looked up by name, such as a
Wikipedia article or a forecast. Search results that the answer left out are not listed,
nor is an article about a town under an answer about its weather. The renderer is a
deferred script that degrades safely: if it fails to load, answers remain readable as
the plain streamed text and the citation card is dropped rather than rendered through an
unvetted URL check.

Qwen3.8's extended thinking is **on** by default and uses its deepest official
`xhigh` effort. Artificial Analysis reports an Intelligence Index of
[35 in non-reasoning mode](https://artificialanalysis.ai/models/qwen3-8-27b-non-reasoning)
and [52 at `xhigh`](https://artificialanalysis.ai/models/qwen3-8-27b) for its
hosted Qwen3.8-27B configurations. Those are provider benchmark results, **not**
scores for this local Q5_K_S deployment or its IQ4_XS fallback; only the local
quality harness can compare these deployment configurations.

The browser sends Qwen's official thinking sampler (`temperature=1`,
`top_p=0.95`, `top_k=20`, `min_p=0`, `presence_penalty=0`, and
`repeat_penalty=1`) with explicit `xhigh` effort and preserved thinking. `Fast`
selects the separate official non-thinking sampler documented above for answer-first
latency. The page says which of the two it wants with every question, so
`DEFAULT_REASONING` only applies to a request that does not. The standalone server starts
with `--reasoning-effort xhigh --reasoning-preserve` so the default is explicit.

When thinking is on, its text streams into a collapsible block above the answer.
The current trace is fed into later rounds of the bounded tool loop; after the
answer, at most 12,000 characters are retained in the signed-in browser's
in-memory conversation and may be sent with a later turn. It is never written
to the account database, but preserved reasoning does share the model's context
budget.

Each Fast llama.cpp completion is capped at 4,096 output tokens and each
Think completion at 24,576 (`ANSWER_MAX_TOKENS` and `REASONING_MAX_TOKENS`).
These are ceilings, not targets: the model stops at its own stop token, so a
larger budget costs nothing on answers that never reach it and only removes
mid-sentence truncation on long code and multi-part analysis. A tool-enabled
browser request can invoke several completions across the bounded loop. The
llama.cpp context is 45,056 tokens, which the 24,576-token Think ceiling shares
with the prompt, leaving 20,480 tokens of prompt room.
Typical requests fit, but the app bounds browser history by 48,000 characters
rather than pre-tokenizing it, so an unusually token-dense history is not
guaranteed to fit the model context.

The Think ceiling was raised from 12,288 after measuring the deployed Q5_K_S
model at `xhigh` on 2026-09-02: an ordinary "write a function and ten tests"
request generated 12,999 tokens, about 12,200 of them reasoning, before its
correct answer, and a harder counting problem exhausted 12,288 tokens while
still thinking and returned empty content. The context was then raised from
32,768 to 45,056 tokens, the most the two GPUs hold once one layer's
feed-forward weights move to the 3070 (see the memory notes above), so the
ceiling could grow to 24,576 without shrinking the prompt room below its
former 20,480. Every Think request also
carries a per-request reasoning budget (`REASONING_BUDGET_TOKENS`, default
`REASONING_MAX_TOKENS` minus `ANSWER_MAX_TOKENS`) and a budget message
(`REASONING_BUDGET_MESSAGE`). llama.cpp counts only thinking tokens against the
budget; when it runs out it injects the message, closes the thinking block, and
lets the model write the answer with the remaining allowance, so a hard question
ends in a best-effort answer rather than nothing. The standalone unit leaves
`--reasoning-budget` unrestricted, which is what makes llama.cpp honor the
per-request fields.

## Project layout

- `services/assistant-web/` — authenticated FastAPI assistant with a llama.cpp
  backend adapter and a Bearer-authenticated Zoo Code compatibility gateway.
- `services/live-tools/` — small read-only FastAPI tool service: weather, air
  quality, and alerts, Wikipedia and Wiktionary, earthquakes, books, exchange
  rates, sports scores, and Hugging Face model discovery. It has no shell, filesystem,
  model-download, email, or account tools.
- `scripts/` — server lifecycle helpers: setup, start, status, doctor, stop,
  autostart installation, and container-engine selection.
- `scripts/cluster/` — Ubuntu preparation, SSH hardening, pinned builds, model
  download, service installation, status checks, and GPU lighting control.
- `systemd/cluster/` — the hardened inference unit templates: the measured two-card
  layout, and one that fits the model to whatever cards a computer has.
- `scripts/windows/` — administration-laptop SSH setup and private forwarding.
- `infra/cluster/` — non-secret examples; active environment files are ignored.
- `infra/search/` — loopback-only SearXNG built from a pinned image digest, used
  both as a browser UI and as the model's search tool.
- `infra/cloudflare/` — the named-tunnel adapter for authenticated remote
  access; its token file and environment are ignored.
- `docs/` — source for the static
  [GitHub Pages landing site](https://bell-kevin.github.io/KevinBeLLM/).

KevinBeLLM retains Argon2 password hashing, hashed sessions, CSRF and origin
checks, a bounded tool loop, SearXNG integration, live-data tools, and a
rootless-container layout. Cloudflare Access supplements this application
login; it does not replace it. A browser stays signed in for 30 days
(`SESSION_TTL_HOURS`). `Sign out` ends that sooner, and changing the password ends it in
every browser. Cloudflare Access has its own session duration.

## Tests and checks

GitHub Actions runs on pull requests and on pushes to `main`, with pinned action
digests and no persisted credentials. It installs the assistant's locked test
dependencies with `--require-hashes` and then runs:

- `pytest` for the assistant service. This includes
  [Schemathesis](https://github.com/schemathesis/schemathesis), which sends a few
  thousand generated requests to every route and fails if one crashes the server or
  gets past the sign-in. It calls the app in memory with a temporary database and a
  stand-in model, blocks network connections, and sends the same requests every run.
  The app still publishes no OpenAPI description;
- `pytest` for the live-data service, against recorded shapes of its providers' answers,
  so no test depends on a website being up;
- `node --check` for the browser scripts and `node --test` for the Markdown
  renderer;
- `bash -n` over every tracked shell script, and a PowerShell parse check over
  the Windows administration scripts;
- `scripts/check-standalone-contract.sh`, which pins the standalone units'
  inference settings, local-only build, and loopback endpoint so retuning
  inference fails the build until the expected values are updated deliberately;
- `scripts/check-public-tree.sh`, which fails if a private runtime file, model,
  database, key, host-trust file, or tunnel-token-shaped credential is ever
  tracked.

The full CI definition is [`.github/workflows/ci.yml`](.github/workflows/ci.yml).
CI runs on Ubuntu 24.04. To reproduce every check from the repository root, use
Ubuntu 24.04 or an equivalent environment with Python 3.13, Node.js, Bash and
standard POSIX utilities, PowerShell, Git, and `systemd-analyze`. Install the
locked Python test dependencies, then run:

```bash
python -m pip install --require-hashes -r services/assistant-web/requirements-dev.txt
(cd services/assistant-web && python -m pytest -q)
(cd services/live-tools && python -m pytest -q)
git ls-files -z '*.sh' | xargs -0 -n1 bash -n
node --check services/assistant-web/static/app.js
node --check services/assistant-web/static/login.js
node --check services/assistant-web/static/markdown.js
node --test services/assistant-web/tests/markdown.test.mjs
./scripts/check-standalone-contract.sh
./scripts/check-public-tree.sh
```

Run the same PowerShell parser check used by CI:

```powershell
$failed = $false
Get-ChildItem scripts/windows -Filter *.ps1 | ForEach-Object {
  $tokens = $null
  $errors = $null
  [void][System.Management.Automation.Language.Parser]::ParseFile(
    $_.FullName,
    [ref]$tokens,
    [ref]$errors
  )
  if ($errors.Count -gt 0) {
    $errors | ForEach-Object { Write-Error $_.Message }
    $failed = $true
  }
}
if ($failed) { exit 1 }
```

## License and public source

The project is licensed `AGPL-3.0-or-later`; see [LICENSE](LICENSE) and
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). Models, llama.cpp, Cloudflare,
and other dependencies retain their own licenses and terms.

When the modified application is offered over a network, publish the
corresponding source and set `SOURCE_URL` to this exact public repository.
Never commit private environment files, passwords, SSH keys, Cloudflare tunnel
credentials, model files, account databases, logs, or chat exports.

https://bell-kevin.github.io/KevinBeLLM/

https://assistant.kevin-bell.com/

<p align="left"><a href="#readme-top">back to top</a></p>
