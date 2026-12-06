# Ruiming's dsh plugins

Four DeepSeek Harness plugins in one repository. Each package is self-contained
and installs on its own; the repository only groups their source, tests and
releases.

| Package | What it does | Runs on |
|---|---|---|
| [`dsh-turn-notify`](packages/dsh-turn-notify) | Windows toast when the agent needs you — approval, question or plan review — and when a turn ends, with per-kind switches in Settings. | Windows |
| [`dsh-better-at`](packages/dsh-better-at) | Custom `@` search scope for the DSH Web composer: cached file/session indexes, archived and stale-session filters, subagent scoping, flat/tree paths, native mention insertion preserved. | DSH Web |
| [`dsh-session-delete`](packages/dsh-session-delete) | A **Delete session** row in every session menu: moves the stored log into `session-trash` and removes the session from its workspace, the archive, and the pins through the workspace registry. | DSH Web / Desktop |
| [`dsh-scnu-access`](packages/dsh-scnu-access) | SCNU library off-campus access: one persistent visible Chrome, CARSI and WebVPN routes, explicit human handoff for login and human checks. | Windows + Chrome + Python 3.12 + Playwright |

## Install

Prerequisite: DeepSeek Harness `0.2.2-rc.5` or newer. Restart the GUI after
installing a plugin.

```powershell
# Windows turn notifications
dsh plugin --profile <profile> add https://github.com/Ruiming-cn/ruiming-dsh-plugins/releases/download/dsh-turn-notify-v1.0.0/dsh-turn-notify-1.0.0.tgz

# Custom @ search scope
dsh plugin --profile <profile> add https://github.com/Ruiming-cn/ruiming-dsh-plugins/releases/download/dsh-better-at-v0.3.0/dsh-better-at-0.3.0.tgz

# Delete session menu row
dsh plugin --profile <profile> add https://github.com/Ruiming-cn/ruiming-dsh-plugins/releases/download/dsh-session-delete-v1.1.0/dsh-session-delete-1.1.0.tgz

# SCNU library full-text access
dsh plugin --profile <profile> add https://github.com/Ruiming-cn/ruiming-dsh-plugins/releases/download/dsh-scnu-access-v0.1.1/dsh-scnu-access-0.1.1.tgz
```

A local checkout works too: point `dsh plugin add` at the package directory, for
example `packages/dsh-better-at`. The `Plugins` page in the DSH GUI installs the
same directories.

`dsh-scnu-access` additionally needs a visible Chrome, the system Python 3.12
with Playwright installed, and a SCNU account for CARSI or WebVPN. It never
reads or stores the password; login and human checks are handed back to you.

## Layout

```
packages/
├─ dsh-turn-notify/      TypeScript host + client; lib/ is committed
├─ dsh-better-at/        TypeScript host Remote + client; lib/ is committed
├─ dsh-session-delete/   Host route + client menu row
└─ dsh-scnu-access/      Host tools + Python/Playwright runners
```

Every package has its own `package.json`, `package-lock.json`, tests and README.
They are intentionally not a workspace: each one installs and builds on its own.

## Development

```powershell
cd packages/<package>
npm ci
npm run check
```

`npm run check` is the package's own gate (build, typecheck and/or tests). The
two TypeScript packages commit `lib/`, and CI fails when a rebuild changes it.

CI runs one matrix job per package on Node.js 24. The SCNU package's Python
helpers are only syntax-checked there; a real fetch needs Windows.

## Releases

Releases are tag-driven, with one tag per package:
`<package>-v<version>` (for example `dsh-better-at-v0.3.0`). Pushing the tag
builds, checks and packs that package, then creates a GitHub release with the
tarball attached. See [RELEASING.md](RELEASING.md).

## License

[MIT](LICENSE).

## Provenance

`dsh-turn-notify` and `dsh-better-at` were imported with their full commit
history from their former standalone repositories. `dsh-session-delete` and
`dsh-scnu-access` were developed locally and start their history here. This
repository is the source of truth for all four.
