# Model refresh, 2026-12-18

For fresh Codex spins, `astra` now selects `gpt-6.3-astra`. Pin 6.3 with
`6.3` or `6.3-astra`, or keep 6.2 with `6.2` or `6.2-astra`. Gemini gained
two Helium shortcuts. All four built-in harnesses keep their defaults.

This implements SKEIN brief `brief-20261218-97fp` against `2a70c10`. The
December 18 audit `finding-20261218-dn74` supplied the provider evidence and
local observations below. Implementation did not repeat the authenticated
catalog queries. External profile recommendations remain in that finding.

## Evidence and defaults

### Codex

The [OpenAI catalog](https://developers.openai.com/api/docs/models) and
[GPT-6.3 Astra documentation](https://developers.openai.com/api/docs/models/gpt-6.3-astra)
agree with the account catalog cached at 21:55:56 UTC on December 18.
The installed package, recorded spool version and cache all identified
Codex 0.170.0. The account endpoint
`https://chatgpt.com/backend-api/codex/models?client_version=0.170.0`
listed 6.3 Astra, 6.2 Astra and Sol, 6.1 Terra and Sol, 6 Astra, Sol and Luna,
Reserve and the three 5.6 tiers. The audit found no 6.3 Sol, Terra or Luna.
The default, `sol` and `codex` stay on 6.2 Sol.

[API deprecations](https://developers.openai.com/api/docs/deprecations)
give December 11, 2026 as the shutdown date for `gpt-5` and `gpt-5-mini`.
Spindle removed the two shortcuts. It still passes both full IDs through.
The shutdown dates for retained pins are January 14, 2027 for 4.1 and 4.1 Mini
and April 1, 2027 for 5.1, 5.3 Codex and 5.4 Nano. OpenAI still documents
[5.5](https://developers.openai.com/api/docs/models/gpt-5.5),
[5.5 Pro](https://developers.openai.com/api/docs/models/gpt-5.5-pro),
[5.4](https://developers.openai.com/api/docs/models/gpt-5.4) and
[5.4 Mini](https://developers.openai.com/api/docs/models/gpt-5.4-mini)
for API use. ChatGPT access to the 5.5 pair remains unconfirmed. An account
catalog alone cannot establish API retirement.

### Gemini

The [changelog](https://aistudio.google.com/docs/changelog) and
[latest model guidance](https://aistudio.google.com/docs/latest-model)
announce `gemini-helium` on December 18 and recommend it for general use.
The authenticated `GET https://generativelanguage.googleapis.com/v1beta/models?pageSize=1000`
returned every retained target and both Helium IDs, with no next page.
Both advertise `generateContent`. They have separate request IDs and the
audit did not establish that they use identical weights.

Pending a successful Helium CLI test, the default remains 3.1 Pro Preview.
The three Pro shortcuts explicitly select that model independently of the
default. Flash and video remain on 3.8 Flash and Flash-Lite on 3.5 Flash-Lite.

Spindle preserves the requested IDs for [Google's redirects and restrictions](https://aistudio.google.com/docs/deprecations).

- Since December 15, 2026, Argon requests from existing projects use Carbon
  at Carbon rates. New projects cannot use Argon.
- Since December 1, 2026, 2.5 Pro routes to 3.8 Flash and 2.5 Flash routes to
  3.5 Flash-Lite. Only prior users can request 2.5 Flash-Lite.
- 3.5 Flash routes to 3.6 Flash and 3.7 Flash routes to 3.8 Flash.
- Google schedules 3.1 Flash-Lite shutdown for May 7, 2027.

### Claude Code

The [model overview](https://platform.claude.com/docs/en/models/overview),
[model deprecations](https://platform.claude.com/docs/en/about-claude/model-deprecations)
and [CLI configuration](https://code.claude.com/docs/en/model-config)
support keeping the existing pins and CLI-managed rolling aliases.
The installed CLI was 2.1.353. Direct Anthropic resolves Fable to 5.2 and
Opus, Sonnet and Haiku to 5.5. Provider overrides can differ. Spindle still
defaults to `sonnet`. Sonnet 4.5 retired November 30 and had no shortcut here.
The explicit context spellings remain for compatibility.

### Kimi Code

The [November 20 migration](KIMI_CODE_2.md) to Code 2.x supersedes the
[November 19 report](MODEL_REFRESH_2026_11_19.md) for Kimi. The
[subscription catalog](https://www.kimi.com/code/docs/en/kimi-code/models.html)
and managed entries in `~/.kimi-code/config.toml` matched on six IDs.
K3.1 Pro remains the default. The two coding IDs referred to K2.8 Preview
and K2.7 Code Highspeed at verification. The provider
[warns about unintended routing](https://www.kimi.com/code/docs/en/third-party-tools/claude-code.html).
Spindle still requires an allowed ID and matching registration. Requests for
`k2.6`, `k2.7` and `k2.7-code` still fail before launch.

K3 and K3 256K are retiring. An indexed provider excerpt gave December 18 at
20:00 UTC+8, while the live pages still listed both with no firm cutoff.
Registration dates to November and the audit had no fresh authenticated
subscription list. Both pins remain without substitution.

## Complete alias audit

These are the request strings Spindle sends on a fresh spin. Claude, Codex
and Gemini pass through unrecognized names. With ChatGPT auth, explicit
`gpt-5.6` still selects `gpt-5.6-sol`. With API-key or unknown auth that name
passes through unchanged. Kimi retains the subscription checks above.

### Claude

- Retained `haiku` → `haiku`
- Retained `sonnet` → `sonnet`
- Retained `opus` → `opus`
- Retained `fable` → `fable`
- Retained `fable-5.2` → `claude-fable-5-2`
- Retained `opus-5.5` → `claude-opus-5-5`
- Retained `sonnet-5.5` → `claude-sonnet-5-5`
- Retained `haiku-5.5` → `claude-haiku-5-5`
- Retained `fable-5.1` → `claude-fable-5-1`
- Retained `sonnet-5` → `claude-sonnet-5`
- Retained `haiku-4.5` → `claude-haiku-4-5`
- Retained `fable-5` → `claude-fable-5`
- Retained `opus-5` → `claude-opus-5`
- Retained `opus-4.8` → `claude-opus-4-8`
- Retained `opus-4.7` → `claude-opus-4-7`
- Retained `opus-4.6` → `claude-opus-4-6`
- Retained `sonnet-4.6` → `claude-sonnet-4-6`
- Retained `opus-4.7-1m` → `claude-opus-4-7[1m]`
- Retained `opus-1m` → `claude-opus-4-7[1m]`

### Codex

- Moved `astra` from `gpt-6.2-astra` to `gpt-6.3-astra`
- Added `6.3` → `gpt-6.3-astra`
- Added `6.3-astra` → `gpt-6.3-astra`
- Retained `sol` → `gpt-6.2-sol`
- Retained `codex` → `gpt-6.2-sol`
- Retained `terra` → `gpt-6.1-terra`
- Retained `luna` → `gpt-6-luna`
- Retained `6.2` → `gpt-6.2-astra`
- Retained `6.2-astra` → `gpt-6.2-astra`
- Retained `6.2-sol` → `gpt-6.2-sol`
- Retained `6.1-sol` → `gpt-6.1-sol`
- Retained `6.1-terra` → `gpt-6.1-terra`
- Retained `6` → `gpt-6-astra`
- Retained `6-astra` → `gpt-6-astra`
- Retained `6-sol` → `gpt-6-sol`
- Retained `6-luna` → `gpt-6-luna`
- Retained `reserve` → `gpt-reserve`
- Retained `5.6` → `gpt-5.6-sol`
- Retained `5.6-sol` → `gpt-5.6-sol`
- Retained `5.6-terra` → `gpt-5.6-terra`
- Retained `5.6-luna` → `gpt-5.6-luna`
- Retained `5.5` → `gpt-5.5`
- Retained `5.5-pro` → `gpt-5.5-pro`
- Retained `5.3-codex` → `gpt-5.3-codex`
- Retained `5.4` → `gpt-5.4`
- Retained `5.4-mini` → `gpt-5.4-mini`
- Retained `5.4-nano` → `gpt-5.4-nano`
- Removed `5` → `gpt-5`
- Removed `5-mini` → `gpt-5-mini`
- Retained `5.1` → `gpt-5.1`
- Retained `4.1` → `gpt-4.1`
- Retained `4.1-mini` → `gpt-4.1-mini`

### Gemini

- Added `helium` → `gemini-helium`
- Added `4-helium` → `gemini-4-helium`
- Retained `carbon` → `gemini-4-carbon`
- Retained `4-carbon` → `gemini-4-carbon`
- Retained `neon` → `gemini-4-neon`
- Retained `4-neon` → `gemini-4-neon`
- Retained `hydrogen` → `gemini-4-hydrogen`
- Retained `4-hydrogen` → `gemini-4-hydrogen`
- Retained `argon` → `gemini-4-argon`
- Retained `4-argon` → `gemini-4-argon`
- Retained `flash` → `gemini-3.8-flash`
- Retained `pro` → `gemini-3.1-pro-preview`
- Retained `video` → `gemini-3.8-flash`
- Retained `flash-lite` → `gemini-3.5-flash-lite`
- Retained `2.5-flash` → `gemini-2.5-flash`
- Retained `2.5-pro` → `gemini-2.5-pro`
- Retained `2.5-flash-lite` → `gemini-2.5-flash-lite`
- Retained `3-pro` → `gemini-3.1-pro-preview`
- Retained `3-flash` → `gemini-3-flash-preview`
- Retained `3.1-pro` → `gemini-3.1-pro-preview`
- Retained `3.1-flash-lite` → `gemini-3.1-flash-lite`
- Retained `3.1-customtools` → `gemini-3.1-pro-preview-customtools`
- Retained `3.5-flash` → `gemini-3.5-flash`
- Retained `3.5-flash-lite` → `gemini-3.5-flash-lite`
- Retained `3.6-flash` → `gemini-3.6-flash`
- Retained `3.7-flash` → `gemini-3.7-flash`
- Retained `3.8-flash` → `gemini-3.8-flash`
- Retained `gemma-4` → `gemma-4-31b-it`
- Retained `gemma-4-mini` → `gemma-4-26b-a4b-it`

### Kimi

- Retained `latest` → `kimi-code/k3.1-pro`
- Retained `thinking` → `kimi-code/k3.1-pro`
- Retained `code` → `kimi-code/kimi-for-coding`
- Retained `k3` → `kimi-code/k3`
- Retained `k3-256k` → `kimi-code/k3-256k`
- Retained `k3.1` → `kimi-code/k3.1-pro`
- Retained `k3.1-pro` → `kimi-code/k3.1-pro`
- Retained `k3.1-pro-highspeed` → `kimi-code/k3.1-pro-highspeed`
- Retained `highspeed` → `kimi-code/k3.1-pro-highspeed`
- Retained `k2.7-code-highspeed` → `kimi-code/kimi-for-coding-highspeed`

## Launch evidence and limits

Before this change, turn metadata showed a 6.2 launch for the old `astra`
shortcut and a successful explicit 6.3 Astra launch. Both continuations ran
on 6.3. A resumed turn cannot establish the original alias resolution. See
`finding-20261218-k81n` for that separate issue. No resume behavior changed.

No new model inference, video test or login ran for this refresh. In
particular, the catalog does not establish Helium availability in Gemini
CLI 0.39.1 or video support through the CLI.

## Files changed

- `spindle/__init__.py` updates the Codex and Gemini maps shared by discovery
  and launch, the evidence comments, the `spin` docstring and CLI help.
- `tests/test_spindle.py` checks discovery, command arguments and saved models
  for the new shortcuts, retained pins, provider redirects and full IDs.
  It also checks that discovery omits retired and undocumented shortcuts.
- `README.md`, `docs/CODEX_SETUP.md` and `docs/MULTI_HARNESS_GUIDE.md` explain
  rolling selections, pins and account limits. Only the current-use note
  changed in `docs/GEMINI_VIDEO.md`.
- `CHANGELOG.md` records the refresh and this report documents the evidence
  and verification.

## Verification

Both runs used Linux CPython 3.12.0 with `os.pidfd_open` and bubblewrap
0.4.0. The PID namespace probe passed. The checkout stayed writable and
an empty read-only directory masked the live spool store. The unchanged
shard at `2a70c10` ran first, then the same commands ran after the edits.
The focused tests preceded each full suite.

```bash
mkdir -p /tmp/spindle-empty-spools
timeout 1800 bwrap --ro-bind / / --bind /tmp /tmp --bind "$PWD" "$PWD" \
  --ro-bind /tmp/spindle-empty-spools "$HOME/.spindle/spools" \
  --dev /dev --proc /proc --chdir "$PWD" -- \
  env PYTHONPATH=. PYTHONDONTWRITEBYTECODE=1 \
  python -m pytest tests/test_spindle.py -p no:cacheprovider -q --tb=short -ra -k 'gemini_model_aliases or gemini_spin_resolves_alias or codex_advertises or codex_removes_only_confirmed_retired_aliases or codex_aliases_and_default_reach_command_and_spool or explicit_gpt_56 or claude_rolling_aliases or claude_code_default_model or kimi_model_aliases'

timeout 1800 bwrap --ro-bind / / --bind /tmp /tmp --bind "$PWD" "$PWD" \
  --ro-bind /tmp/spindle-empty-spools "$HOME/.spindle/spools" \
  --dev /dev --proc /proc --chdir "$PWD" -- \
  env PYTHONPATH=. PYTHONDONTWRITEBYTECODE=1 \
  python -m pytest tests/ -p no:cacheprovider -q --tb=short -ra
```

- Base focused run in 14.86 s — 51 passed, 0 failed, 0 skipped, 1,059 deselected.
- Changed focused run in 13.18 s — 64 passed, 0 failed, 0 skipped, 1,059 deselected.
- Base full suite in 736.11 s — 3,376 passed, 4 failed, 0 skipped, 0 deselected.
- Changed full suite in 611.74 s — 3,388 passed, 5 failed, 0 skipped, 0 deselected.

Both full suites exited 1. The same four real Codex probes failed on both.

- `tests/test_codex_containment.py::test_real_codex_research_profile_reaches_loopback_and_writes_only_its_target`
- `tests/test_codex_containment.py::test_real_codex_probe_refuses_a_widened_research_write_set`
- `tests/test_codex_containment.py::test_real_codex_sandbox_starts_inside_shard_wrapper`
- `tests/test_spindle.py::TestCodexSandboxEnforcesProbe::test_real_codex_binary_enforces`

The first three reported that the app-server socket directory must be
user-owned with mode 0700. The outer sandbox exposes `/tmp/codex-daemon-1000`
with mode 000. The fourth reported that the read-only probe could run no
known CLI shape and returned false. These probes need verification outside
the enclosing Codex sandbox. The full bubblewrap command itself ran to
completion both times.

The additional failure in the changed suite was
`tests/test_spool_archive.py::test_reservation_checks_racing_a_concurrent_archiver_see_a_healthy_idle_store`.
One of 44 checks counted a running spool in an idle store, with no unhealthy
reports. The test concurrently archives settled records and checks ownership
and capacity. Those paths do not resolve models and were unchanged.

For isolated reruns I used the same bubblewrap command, replacing `tests/`
with the node ID above, in the changed shard and in a writable extraction
of `git archive 2a70c10`. The first five runs on each tree passed. Additional
base runs used the same node ID or the file and `-k` with the test name.
Pytest collected just one case per invocation even when the same argument
was repeated. Totals across these reruns were as follows.

- Base — 19 passed, 0 failed, 0 skipped, 160 deselected (the file selection).
- Changed — 5 passed, 0 failed, 0 skipped, 0 deselected.

The overcount remains unexplained. It occurred only in the changed full
suite. The isolated passes do not establish whether it predates the refresh.

Both checks with the project's Ruff 0.16.3 passed. Formatting reported 76
files already formatted and lint reported no violations.

```bash
timeout 1800 ../../.venv/bin/ruff format --check .
timeout 1800 ../../.venv/bin/ruff check .
```

`git diff --check` passed. I inspected the rendered `python -m spindle spin --help`
and compared the maps and this report with the audit. All 88 active aliases
matched (19 Claude, 30 Codex, 29 Gemini and 10 Kimi).
