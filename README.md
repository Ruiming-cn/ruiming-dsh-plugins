# Ruiming's dsh plugins

Four DeepSeek Harness plugins in one repository. Each package is self-contained
and installs on its own; the repository only groups their source, tests and
releases.

| Package | What it does | Runs on |
|---|---|---|
| [`dsh-turn-notify`](packages/dsh-turn-notify) | Windows toast when the agent needs you — approval, question or plan review — and when a turn ends, with per-kind switches in Settings. | Windows |
| [`dsh-better-at`](packages/dsh-better-at) | Custom `@` search scope for the DSH Web composer: cached file/session indexes, archived and stale-session filters, subagent scoping, flat/tree paths, native mention insertion preserved. | DSH Web |
| [`dsh-session-delete`](packages/dsh-session-delete) | A **Delete session** row in every session menu: moves the stored log into `session-trash` and removes the session from its workspace, the archive, and the pins through the workspace registry. | DSH Web / Desktop |
| [`dsh-library-access`](packages/dsh-library-access) | Off-campus library full-text access as a general method: one JSON profile per institution (SCNU built in; CARSI/Shibboleth federation, WebVPN/EZproxy proxies), one persistent visible Chrome, auto-login with an account stored once from a terminal, captchas handed back to you. | Windows + Chrome + Python 3.12 + Playwright |

## Install

Prerequisite: DeepSeek Harness `0.3.0-rc.2` or a later stable `0.3.x`. Restart the GUI after
installing a plugin.

```powershell
# Windows turn notifications
dsh plugin --profile <profile> add https://github.com/Ruiming-cn/ruiming-dsh-plugins/releases/download/dsh-turn-notify-v1.0.1/dsh-turn-notify-1.0.1.tgz

# Custom @ search scope
dsh plugin --profile <profile> add https://github.com/Ruiming-cn/ruiming-dsh-plugins/releases/download/dsh-better-at-v0.3.1/dsh-better-at-0.3.1.tgz

# Delete session menu row
dsh plugin --profile <profile> add https://github.com/Ruiming-cn/ruiming-dsh-plugins/releases/download/dsh-session-delete-v1.1.1/dsh-session-delete-1.1.1.tgz

# Library full-text access (institution profiles)
dsh plugin --profile <profile> add https://github.com/Ruiming-cn/ruiming-dsh-plugins/releases/download/dsh-library-access-v0.2.1/dsh-library-access-0.2.1.tgz
```

A local checkout works too: point `dsh plugin add` at the package directory, for
example `packages/dsh-better-at`. The `Plugins` page in the DSH GUI installs the
same directories.

`dsh-library-access` additionally needs Windows, a visible Chrome, and the
system Python 3.12 with Playwright installed. You store your library account
once in a terminal (Windows Credential Manager); the plugin types it only into
the login hosts its institution profile allows, and hands captchas back to you.
It replaces `dsh-scnu-access`: uninstall that one first.

## Layout

```
packages/
├─ dsh-turn-notify/      TypeScript host + client; lib/ is committed
├─ dsh-better-at/        TypeScript host Remote + client; lib/ is committed
├─ dsh-session-delete/   Host route + client menu row
└─ dsh-library-access/   Host tools + Python/Playwright runners + institution profiles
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

CI runs one matrix job per package on Node.js 24. The library package's Python
helpers are syntax-checked and their unit tests run there; a real fetch needs Windows.

## Releases

Releases are tag-driven, with one tag per package:
`<package>-v<version>` (for example `dsh-better-at-v0.3.1`). Pushing the tag
builds, checks and packs that package, then creates a GitHub release with the
tarball attached. See [RELEASING.md](RELEASING.md).

## License

[MIT](LICENSE).

## Provenance

`dsh-turn-notify` and `dsh-better-at` were imported with their full commit
history from their former standalone repositories. `dsh-session-delete` and
`dsh-library-access` (formerly `dsh-scnu-access`) were developed locally and start their history here. This
repository is the source of truth for all four.
