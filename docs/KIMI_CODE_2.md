# Kimi Code 2.x migration and evidence

Measured 2026-11-20 with Kimi Code CLI 2.7.0. This replaces the built-in
`kimi` harness's 1.49.0 `kimi-cli` integration. The old binary is not selectable
through this harness: its Moonshot prepaid account is distinct from Kimi Pro,
and keeping automatic fallback would hide which account and model actually ran.
Legacy spools remain readable; legacy sessions require a fresh spin.

## Observed CLI behavior

`~/.kimi-code/bin/kimi --help`, `provider --help`, `session --help`, the installed
configuration (credentials omitted), and small live prompts were inspected.
The upstream [CLI reference](https://moonshotai.github.io/kimi-code/reference/cli.md)
and [configuration reference](https://moonshotai.github.io/kimi-code/configuration/config-files.md)
also describe the protocol.

- `-p PROMPT` is non-interactive. `--print` is gone; `--yolo`, `--auto`, and
  `--plan` cannot be combined with `-p`. Prompt mode already uses auto permission.
- `--output-format` accepts `text` and `stream-json`. The latter emits JSONL:
  `system.version`, assistant messages, tool messages, and `session.resume_hint`.
  Thinking/progress/warnings go to stderr. A normal warning is not a failure.
- Spindle stores the last assistant text without tool calls, not JSONL, UI bullets,
  thinking, tool output, or resume hints. Nonzero exits, error events, missing
  answers, and unavailable exit status cannot produce a successful new spool.
- Kimi creates `session_<uuid>` IDs. Spindle captures the returned ID and uses
  `--session ID -p PROMPT` for respin; it does not invent a session ID at launch.
- Working directory is subprocess cwd; 2.x has no `-w`. Spindle's `system_prompt`
  remains a prefix to the user prompt, not a privileged system-message override.
  Code supports agent files/global system overrides, but this integration does
  not mutate them or silently change the selected agent on continuation.
- Model selection is `-m` plus a local alias in Code's config. Spindle validates
  the alias's provider, model identity, and endpoint. Model capabilities enable
  thinking without a CLI flag. Missing/malformed config fails before reservation.
- State is `KIMI_CODE_HOME`, default `~/.kimi-code`; this includes sessions and
  OAuth state. The legacy `KIMI_SHARE_DIR`/`KIMI_CONFIG_FILE` controls are not used
  by this integration. Shards require an absolute Code state override.
- The installer binary is preferred even when absent from PATH; otherwise `kimi`
  is resolved on PATH. A version preflight rejects anything other than CLI 2.x.

## Subscription alias results

Every successful row below answered through the updated Spindle harness, using
`managed:kimi-code` at `https://api.kimi.ai/coding/v1`. These are returned answers,
not merely models listed in a configuration file. An authenticated live GET of
`/coding/v1/models` independently listed these same six IDs and display names.
Provider-side physical model
identity is not independently attested; IDs are those explicitly sent by Code.

Alias: default, code, latest, thinking
Model: kimi-code/kimi-for-coding (K2.8 Preview)
Answered: yes

Alias: k3
Model: kimi-code/k3
Answered: yes

Alias: k3-256k
Model: kimi-code/k3-256k
Answered: yes

Alias: k3.1, k3.1-pro
Model: kimi-code/k3.1-pro
Answered: yes

Alias: highspeed, k3.1-pro-highspeed
Model: kimi-code/k3.1-pro-highspeed
Answered: yes; first direct CLI probe exceeded 50 seconds, harness retry answered

Alias: k2.7-code-highspeed
Model: kimi-code/kimi-for-coding-highspeed (K2.7 Code Highspeed)
Answered: yes

Alias: k2.6
Model: none registered on this subscription
Answered: not attempted; explicit pre-launch error, no substitution

Alias: k2.7, k2.7-code
Model: none registered on this subscription
Answered: not attempted; explicit pre-launch error, no substitution

Full `kimi-code/` model IDs are accepted only from the six verified catalog IDs,
when bound to the matching ID on this subscription provider. Full `moonshot-ai/` IDs are refused. Generic `code`,
`latest`, and `thinking` now explicitly mean the subscription default K2.8
Preview; versioned aliases never silently become K2.8.

The endpoint also accepted a deliberately nonexistent model ID and echoed it as
`response.model`. That probe is not evidence of another supported model: it
shows that successful completion alone cannot establish routing identity.
Spindle therefore refuses IDs outside the six catalog entries even when someone
registers them locally, rather than allowing the service to silently substitute.
The six entries above have both catalog and inference evidence; backend weights
cannot be attested from this client protocol.

## Permissions and lifecycle

**Kimi Code can execute shell commands in non-interactive mode.** A live run
emitted a `Bash` tool call running `pwd` and `printf`, then returned their output.
Mill's assumption that Kimi cannot run shell commands is false for this harness.
Mill can still collect a JSON yield block from the clean final answer; changing
Mill's own routing is outside this shard.

All profiles retain the existing Kimi bwrap policy. Configured deny rules still
apply within the CLI, but Spindle does not claim classifier-vetted careful mode.

- Default / careful / readonly / manual: cwd and Code state writable. Readonly
  and manual are compatibility labels, not enforced read-only tool policies.
- Research: the same box plus the explicit file/directory output target. A site
  target does not add a filesystem mount. Research target validation still runs.
- Shard / careful+shard: shard worktree and Code state writable. External Git
  metadata stays read-only; changes are left uncommitted for the caller.
- Research+shard: shard boundary plus the explicit research output target.
- Full without shard intent: uncontained.
- Full with shard intent: contained; shard intent wins.
- Auto / auto+shard: rejected as Claude-only Spindle profiles, despite Code's
  different, internal use of the word auto.

The box keeps the host root read-only, isolates PID/IPC/UTS and terminal session,
provides private `/tmp` and `/run`, and shares network access. Localhost and
abstract Unix sockets remain reachable. Dynamic-loader/shell startup hooks are
neutralized before the wrapper. Bubblewrap absence fails contained launches.
Respin preserves cwd, model, timeout, permission, environment, research target,
and the recorded write set; changed or widened paths fail validation. Existing
owner timeout/drop cleanup still governs the whole process and descendants.

## Live verification

The first direct CLI attempt could read login/config but could not write
`~/.kimi-code` under this shard's outer sandbox. Probes therefore used a private
0700 temporary Code state directory with copies of the existing config/login
files. No credentials were printed or committed; the real config was unchanged.
`KIMI_CODE_HOME` is the supported override, not a bypass of the outer sandbox.

A separate temporary Spindle store loaded this worktree's code directly. No
running service was restarted, reloaded, or used to host the changed harness.
Each launched spool was waited to terminal status.

- Default spin: completed, 30 brick uses, 1,059 characters.
- Five other model spins: each completed and answered `ready` (five characters).
- Respin: same session ID, recovered `BRICK-ORCHID` from the first turn.
- Unknown model: `kimi-code/does-not-exist` rejected before reserving a slot.
  A direct CLI attempt also exited 1 despite a nonempty stdout version event.
- Long answer: 10,316 characters, exactly equal to the assistant content in the
  raw JSONL capture; no result truncation or UI framing.
- Shell: actual `Bash` tool event and expected cwd/printf output, inside bwrap.
- Invalid credentials: a separate temporary config with an intentionally invalid
  token produced a terminal error spool despite nonempty stdout (`system.version`).
  No real credentials or real config were changed for this failure test.

Unit tests additionally cover provider 429/auth/unknown-model failures with
nonempty stdout and partial answers, missing completion evidence, configuration
identity checks, binary versions, and long Unicode text. Existing namespace
boundary/termination tests exercise the unchanged bwrap cleanup behavior.

The first full run reached all 3,083 tests: 3,079 passed and four Codex sandbox
probes failed. Its final summary was interrupted by the known production-store
snapshot guard. Each of those four probes also fails on an unchanged HEAD
checkout with `app-server socket directory must be a user-owned directory with
mode 0700`. The final full-suite run uses the documented empty-store mask.

Independent Sonnet review of the complete diff found no code defects. Its second
round ran the 21 new tests and a wider Kimi/convergence selection. One stale
phrase in the MCP tool description was corrected to name the six catalog IDs.
Review triage is retained in SKEIN. The final focused run passed 147 tests
covering Kimi, launch-failure handling, and timeout replay. Ruff lint and format
checks passed. Shared launch tests mock the binary preflight so CI does not
require a Kimi installation.

Final independent review: CLEAN. The reviewer also ran 116 Kimi-related tests
with a throwaway empty HOME; all passed, confirming no installed Kimi CLI or
local config is needed by the unit tests. Review records: SKEIN
finding-20261121-feim and finding-20261121-2jzq; final closure is
finding-20261121-q395. Disposable copied OAuth credentials were removed after live probes;
only result metadata and spool captures remain in the temporary evidence store.

Final full suite (including namespace tests): **3,085 passed, 4 failed**, 663.83
seconds. Ran `python -m pytest tests/ -p no:cacheprovider -q --tb=short -ra`
inside the bwrap wrapper documented in CONTRIBUTING.md, masking the live spool
store. The four failures are the unchanged-base Codex environment probes above;
no Kimi failures or additional suite failures occurred. The final test-only
preflight-mocking changes were separately covered by the 147-test focused run
and the independent 116-test empty-HOME run.

Files changed: `spindle/__init__.py`, `spindle/owner_episode_convergence.py`,
`tests/test_spindle.py`, `tests/test_kimi_code.py`, `README.md`,
`docs/MULTI_HARNESS_GUIDE.md`, and this report. Profile API-key resolution was
not changed. No merge, service reload, or service restart was performed.

Limits: the live Code runs used temporary state because the outer shard sandbox
cannot write the real login directory. Production-service launch was therefore
not exercised. A live invalid-credential failure was verified; 429 failure
classification was exercised with protocol fixtures rather than deliberately
exhausting a subscription. Backend model weights are not attested by an API
which accepts and echoes arbitrary IDs; the supported six have authenticated
catalog evidence plus successful inference under their explicit IDs.
