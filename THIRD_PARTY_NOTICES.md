# Third-party notices

The original source, configuration, scripts, and documentation in this
repository are licensed under `AGPL-3.0-or-later`. The following independent
programs, model weights, data, and hosted services retain their own terms. They
are not relicensed by this repository.

The table inventories this deployment.

## Software and model components

| Component | Pinned/recommended version | Upstream license | Source |
|---|---|---|---|
| llama.cpp | `b10451` | MIT | <https://github.com/ggml-org/llama.cpp/tree/b10451> |
| Qwen3.8 27B weights | official base | Apache-2.0 | <https://huggingface.co/Qwen/Qwen3.8-27B> |
| Qwen3.8 27B UD-Q5_K_S GGUF (everyday) and UD-IQ4_XS GGUF (rollback) | `unsloth/Qwen3.8-27B-GGUF` revision `4ca720788d1e01f1bff70c033e0d0028fd02e502` | Apache-2.0 | <https://huggingface.co/unsloth/Qwen3.8-27B-GGUF/tree/4ca720788d1e01f1bff70c033e0d0028fd02e502> |
| SearXNG | commit `c01178d03` | AGPL-3.0-or-later | <https://github.com/searxng/searxng/tree/c01178d03> |
| hyper-h2 | 4.4.1 security overlay | MIT | <https://github.com/python-hyper/h2/tree/v4.4.1> |
| cloudflared client | 2026.10.6 | Apache-2.0 | <https://github.com/cloudflare/cloudflared/tree/2026.10.6> |
| Podman | Ubuntu 26.04 package 5.7.0 | Apache-2.0 | <https://github.com/containers/podman> |
| podman-compose | 1.6.0 (1.4.1 minimum) | GPL-2.0-only | <https://github.com/containers/podman-compose> |
| Python | 3.13.18 (assistant), 3.12.16 (tools) | PSF-2.0 | <https://www.python.org/> |
| pip | 26.3.1 (live-tools build bootstrap) | MIT | <https://github.com/pypa/pip/tree/26.3.1> |
| FastAPI | 0.168.4 | MIT | <https://github.com/fastapi/fastapi> |
| Starlette | 1.11.2 | BSD-3-Clause | <https://github.com/encode/starlette> |
| Uvicorn | 0.58.0 | BSD-3-Clause | <https://github.com/encode/uvicorn> |
| HTTPX | 0.29.0 | BSD-3-Clause | <https://github.com/encode/httpx> |
| aiosqlite | 0.22.1 | MIT | <https://github.com/omnilib/aiosqlite> |
| argon2-cffi | 25.1.0 | MIT | <https://github.com/hynek/argon2-cffi> |
| pytest (development only) | 9.2.0 | MIT | <https://github.com/pytest-dev/pytest> |
| Schemathesis (development only) | 4.36.5 | MIT | <https://github.com/schemathesis/schemathesis> |

The two Python base images are pinned by digest. Direct and transitive Python
packages are pinned with distribution hashes in each service's checked-in
`requirements.txt`; those files are the authoritative inventory of installed
Python package versions. Each dependency retains its upstream license.

The everyday GGUF is `Qwen3.8-27B-UD-Q5_K_S.gguf`, exactly 18,665,753,504
bytes with SHA-256
`d8d62ffcf84d42658dd6ccf9782b4d0404700af78b26d750507510c7597b5bfe`. The
rollback GGUF is `Qwen3.8-27B-UD-IQ4_XS.gguf`, exactly 14,252,845,984 bytes
with SHA-256
`40fac4050e940397dbf13087afd50f4734a11805bf9d65ef8ddd7483470e6199`.
The download helper pins its immutable repository revision and refuses the
artifact unless both its byte count and digest match.

The model repository metadata and exact GGUF artifact should be checked again
before redistributing model blobs. Every model discovered through Hugging Face
has its own license; a repository being public or downloadable does not make it
FLOSS. Missing, custom, research-only, or noncommercial model licenses require
separate review.

This service does not start or connect to llama.cpp RPC, and is not built with
its experimental RPC backend. Upstream calls that backend insecure, and the
pinned release is not represented here as a security fix for `CVE-2026-34159`. See `SECURITY.md` and recheck upstream
advisories before every pin change. A separately packaged GGUF retains both the
base model's license and any applicable packaging terms; record the exact
repository, filename, size, and SHA-256 digest used by a real deployment.

## Hosted service and data boundaries

- Cloudflare Tunnel and Access are optional hosted proprietary services. The
  `cloudflared` connector is FLOSS, but the remote path is not end-to-end
  self-hosted. A public VPS running a FLOSS reverse proxy, VPN, or tunnel can
  replace it.
- GitHub Pages is a hosted static-site service. It provides no origin proxy or
  server-side authentication and never receives secrets in this design.
- The Hugging Face Hub API is an external hosted catalog. Its returned model
  artifacts retain per-repository terms.
- Open-Meteo's server software is AGPLv3, while hosted forecast data is
  attributed under CC BY 4.0 and its free hosted API is non-commercial-only,
  with usage terms and limits.
  Weather responses include upstream links; deployments should visibly retain
  “Weather data by Open-Meteo.com.” See <https://open-meteo.com/en/terms>.
  Its air quality data comes from the Copernicus Atmosphere Monitoring Service (CAMS).
- Wikipedia and Wiktionary text is licensed under CC BY-SA 4.0. Answers link to the
  article. Requests identify this application, as the
  [Wikimedia user-agent policy](https://foundation.wikimedia.org/wiki/Policy:Wikimedia_Foundation_User-Agent_Policy)
  requires.
- National Weather Service alerts and US Geological Survey earthquake data are works of
  the US government in the public domain.
- Open Library is a free catalog run by the Internet Archive.
- Frankfurter is a free, open-source API that republishes the European Central Bank's
  euro reference rates, which are published for information only.
- SportScore's free API answers for basketball and soccer scores. Its
  [terms](https://sportscore.com/developers/terms/) ask for a visible “Powered by SportScore” link
  wherever its data shows, which the source list of an answer carries. Do not take that
  line out, and do not republish its data in bulk.
- NFL scores come from the games table of
  [nflverse](https://github.com/nflverse/nflverse-data), and college football and
  baseball scores from the tables of
  [SportsDataverse](https://github.com/sportsdataverse/sportsdataverse-data). Both are
  licensed under CC BY 4.0. This app shortens team and game entries and adds the winner.
- SearXNG queries third-party search engines. Those providers have their own
  service terms and receive the searches routed to them.

## Accepted upstream runtime findings

The August 12, 2026 release audit found no known advisories in either custom
Python application's locked dependency set. The official SearXNG image's
`h2` 4.4.0 finding is locally overlaid with fixed 4.4.1. The cloudflared
2026.7.3 build audited then embedded some scanner-flagged Go modules for hostile
HTTP/3 peer/server paths that this client-only Cloudflare topology does not
expose. No newer official release was available during the audit. These are
accepted low-reach upstream risks, not a claim of zero vulnerabilities;
monitor and update the exact upstream pins when fixes are published.

On October 30, 2026 the cloudflared pin moved to 2026.10.6. Releases before
2026.10.2 still trust eight eMudhra (emSign) intermediate certificates with
weak private keys, which Cloudflare disclosed on October 20, 2026; 2026.10.4
through 2026.10.6 add further upstream security fixes (VULN-176088,
VULN-183456 and VULN-184686).

Both images were rescanned that day with govulncheck 1.9.0 (Go vulnerability
database of October 27, 2026) and Grype 0.121.0 (database of October 30,
2026). In the 2026.7.3 binary govulncheck found the vulnerable functions of 25
advisories, among them GO-2026-6809, the Go standard library's distrust of the
compromised eMudhra intermediates. In 2026.10.6 it found none; its three
module-level matches are in `golang.org/x/net/html` and
`golang.org/x/crypto/openpgp`, which the binary does not link. Scanners that
match quic-go by its declared version tie 2026.7.3 (v0.52.0) to
CVE-2025-59530, CVE-2025-64702 and CVE-2026-40898: a peer-triggered panic and
two HTTP/3 QPACK memory exhaustions. All three are fixed in 2026.10.6, whose
quic-go fork is upstream v0.59.1 plus two Cloudflare commits, and neither
build links quic-go's HTTP/3 package or a QUIC listener. Grype's remaining 23
matches are Debian `libc6` and `zlib1g` entries in the distroless base image
that Debian has not fixed or will not fix. The cloudflared binary is
statically linked (`CGO_ENABLED=0`) and is the only program the container
runs, so it never loads either library.

The stack deliberately does not use Open WebUI v0.11.0 in its final design.
That release's branding-restricted license is source-available but not cleanly
OSI/FLOSS. The custom KevinBeLLM browser/server is AGPL-3.0-or-later.

The configured `SOURCE_URL` must resolve to the public, corresponding
KevinBeLLM source before a public deployment is offered. The GitHub repository,
Pages site, domain, Cloudflare Access policy, and tunnel credential are
deployment inputs; this repository does not create or embed them automatically.
