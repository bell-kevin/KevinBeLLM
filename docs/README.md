<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Public landing page

This directory is the GitHub Pages source for KevinBeLLM's public project
landing page. It is intentionally static and contains no analytics, credential
collection, runtime probes, model-health checks, or private configuration. Its
only script is `assets/theme.js`, which drives the light, dark, and
system-matching theme switch in the header; it keeps that single preference in
the browser's localStorage and makes no network requests.

The page explains the Qwen3.8-27B Q5_K_S service and its fully GPU-resident
model, xhigh reasoning profile, clearly qualified local quality measurements,
and RTX 3060 plus RTX 3070 deployment in the single owned host.

GitHub Pages does not host the assistant or perform authentication. The page
does not link to the assistant either: only its owner can sign in there, so the
link would lead visitors to a locked page.

The repository publishes from the `main` branch's `/docs` directory. Before
publishing, validate the page at narrow and wide viewport sizes.

Do not add uptime badges, unlock-state indicators, internal addresses, tunnel
identifiers, service logs, or client-side authentication to this public site.
Keep estimated intelligence figures visibly labeled as estimates, and never
present the local fixed-corpus regression result as a standardized benchmark.
