# Kimi Code 2.x migration and evidence

Measured 2026-11-20 with Kimi Code CLI 2.7.0. This replaces the built-in
`kimi` harness's 1.49.0 `kimi-cli` integration. The old binary is not selectable
through this harness: its Moonshot prepaid account is distinct from Kimi Pro,
and keeping automatic fallback would hide which account and model actually ran.
Legacy spools remain readable; legacy sessions require a fresh spin.

## Testing with Kimi login state

**Never copy Kimi login state.** Refresh rotates the token. A refresh in an
isolated copy invalidates the token still stored in the original directory.
That happened during the initial migration probes, and Patrick's original login
now needs to be renewed. After `~/.kimi-code/bin/kimi login`, run live checks
one at a time against the real state directory. For offline tests, create a
credential-free scratch directory from scratch and use captured output, stub
processes, or a private network namespace. The follow-up fixes used no live
Kimi calls.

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
  is resolved on PATH. The local version probe caches its result by resolved
  executable path, file size, and nanosecond mtime. The Spindle store keeps
  the cache across standalone CLI invocations. A probe gets up to 20 seconds
  and reports timeouts separately from incompatible versions.

## Subscription alias results

Every successful row below answered through the updated Spindle harness, using
`managed:kimi-code` at `https://api.kimi.ai/coding/v1`. These are returned answers,
not merely models listed in a configuration file. An authenticated live GET of
`/coding/v1/models` independently listed these same six IDs and display names.
Provider-side physical model
identity is not independently attested; IDs are those explicitly sent by Code.

Alias: code
Model: kimi-code/kimi-for-coding (K2.8 Preview)
Answered: yes

Alias: k3
Model: kimi-code/k3
Answered: yes

Alias: k3-256k
Model: kimi-code/k3-256k
Answered: yes

Alias: default, latest, thinking, k3.1, k3.1-pro
Model: kimi-code/k3.1-pro
Answered: yes

Alias: highspeed, k3.1-pro-highspeed
Model: kimi-code/k3.1-pro-highspeed
Answered: yes; first direct CLI probe exceeded 50 seconds, harness retry answered

Alias: k2.7-code-highspeed
Model: kimi-code/kimi-for-coding-highspeed (K2.7 Code Highspeed when tested, unversioned and subject to server re-pointing)
Answered: yes

Alias: k2.6
Model: none registered on this subscription
Answered: not attempted; explicit pre-launch error, no substitution

Alias: k2.7, k2.7-code
Model: none registered on this subscription
Answered: not attempted; explicit pre-launch error, no substitution

Full `kimi-code/` model IDs are accepted only from the six verified catalog IDs,
when bound to the matching ID on this subscription provider. Full `moonshot-ai/` IDs are refused. The Spindle default, `latest`, and `thinking` preserve their K3.1 Pro meaning.
The generic `code` alias intentionally selects K2.8 Preview because the
subscription lacks standard K2.7 Code. The versioned `k2.7-code` alias fails.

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

Kimi applies its configured deny rules in auto mode. Spindle enforces the
following filesystem limits through bwrap.

- Default / careful / readonly / manual: cwd and the six persistent data paths listed below writable. Readonly
  and manual are compatibility labels, not enforced read-only tool policies.
- Research: the same box plus the explicit file/directory output target. A site
  target does not add a filesystem mount. Research target validation still runs.
- Shard / careful+shard: shard worktree and the six persistent data paths writable. External Git
  metadata stays read-only; changes are left uncommitted for the caller.
- Research+shard: shard boundary plus the explicit research output target.
- Full without shard intent: uncontained.
- Full with shard intent: contained; shard intent wins.
- Auto / auto+shard: rejected as Claude-only Spindle profiles, despite Code's
  different, internal use of the word auto.

The contained host write set under `KIMI_CODE_HOME` is limited to:

- `sessions/` persists conversations, tasks, and session metadata for resumption.
- `locks/` coordinates access to sessions across Kimi processes.
- `credentials/` lets the CLI atomically replace the real OAuth token on refresh.
- `oauth/` carries the shared OAuth refresh locks.
- `logs/` holds diagnostic logs.
- `session_index.jsonl` records the session ID, directory, and working directory.

The state root is a private tmpfs. Existing `bin/`, `config.toml`, hooks,
plugins, skills, MCP declarations, and other static state are rebound read-only.
A credential-free trace showed that the CLI atomically renames a new
`projects.json` during startup. Spindle seeds the private catalog with existing
workspace metadata and lets Kimi replace it and use its project write lock
there. Cache, telemetry, and fresh bootstrap files also stay private. Host
`device_id` and existing region markers remain available read-only. Binary
updates and model catalog refreshes are disabled for spins and respins. Install
helper binaries such as ripgrep separately if Kimi needs them. The launch
rejects project or research mounts overlapping the configured state or default
Kimi installation, and rejects symlinks for the six state mounts.

The box also isolates host PID, IPC, and UTS namespaces, gives each run private
`/tmp` and `/run`, and shares the network. Localhost and abstract Unix sockets
remain reachable. Respin checks the recorded project and output paths for changes
and narrows previous Code 2.x whole-state mounts to the six entries above.

Each contained run gets its own hostname. Kimi treats locks with a different
hostname as occupied, which prevents box-local PIDs from being mistaken for
live or dead host processes. The relay holds a pidfd for the CLI and delivers
SIGTERM on timeout, drop, or owner socket closure. When an owner dies, the
watchdog gives the relay a bounded window to finish before sweeping descendants.
Kimi removes its own session lock during normal termination. If the CLI is
killed before it can release the lock, the relay waits for process exit and
empties only the matching lock inode, allowing Kimi to reclaim it on the next
launch. A newer lock published at the same name has a different inode and
remains untouched.

Before allowing the CLI to start, the relay records its identity and the
box's identity in a durable file under `.spindle-relays/` in the host state
root. Each identity includes a PID and its Linux process start time. On
launch, a matching machine ID and an older boot ID prove those processes
are gone. Within the same boot and PID namespace, both processes must be
absent, dead, or replaced at their PIDs before recovery retires the lock.
The registry stays outside the box's writable mounts. UUID-only locks from
the previous relay have no identity record. For those, recovery requires a
view of the initial PID namespace with no visible relay, matching box, or
Kimi process. Locks with unrecognized hostnames, including the old PID 2
locks that used the host's name, remain under Kimi's control.

Kimi also uses the
namespace hostname in its OAuth device-name header. Existing device IDs remain
unchanged. Subscription refresh with this boundary needs a live check after
login is restored.
[Upstream session-lock implementation](https://github.com/MoonshotAI/kimi-code/blob/83e4dde93453dd22e89da03d2c96d84999e7d0c2/packages/agent-core-v2/src/persistence/backends/node-fs/sessionLockService.ts)

## Follow-up verification

The real 2.7.0 CLI ran in a credential-free scratch directory and private network
namespace with a local connection-refused endpoint. The old wrapper left a PID
2 lock after group SIGTERM. The new wrapper removed the lock after timeout and
drop on both a first spin and a respin, and after an owner SIGKILL during respin.
The same session locked successfully after the owner died. A separate CLI
SIGKILL left an empty lock inode, which the next respin reclaimed. A boxed
respin also refused an occupied session held by a live Kimi in the host PID
namespace and preserved that lock byte for byte.

On natural failures, Spindle displays the latest retry cause when the CLI
reports only a generic failed turn. The auth fixture uses the reviewer's
captured `turn.step.retrying` events. The 429 fixture uses the retry event
shape and status field from the CLI source.
[Upstream print renderer](https://github.com/MoonshotAI/kimi-code/blob/83e4dde93453dd22e89da03d2c96d84999e7d0c2/apps/kimi-code/src/cli/prompt-render.ts)

## Initial live evidence

These observations predate the containment and alias follow-up. The live probes
used a copy of login state, which invalidated the original refresh token.
The testing rule above supersedes that procedure.

A separate temporary Spindle store loaded this worktree's code directly. No
running service was restarted, reloaded, or used to host the changed harness.
Each launched spool was waited to terminal status.

- K2.8 Preview spin (then the harness default): completed, 30 brick uses, 1,059 characters.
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

The first implementation's independent review was superseded by triage
finding-20261121-3otu, which found the write boundary and lock defects fixed in
the follow-up. The initial full suite finished with 3,085 passing tests and four
Codex sandbox probes failing in this environment. Those four failures also
reproduced on the unchanged base.
