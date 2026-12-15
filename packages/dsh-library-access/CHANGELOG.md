# Changelog

## 0.2.1 - 2026-12-15

- Verified the existing six tools and the `library-access` skill against DeepSeek
  Harness 0.3.0-rc.2; the compatibility declaration now targets that release.

## 0.2.0

The package is renamed from `dsh-scnu-access` to `dsh-library-access` and becomes a general method for any institution.

### Added

- Institution profiles (`institutions/*.json`, plus user profiles in `<DSH_HOME>/storages/dsh-library-access/institutions/`). A profile gives each route's kind (`federated` or `proxy`), login URL, logged-in check, allowed login hosts, and for a proxy a URL rewrite template. SCNU ships built in and reproduces the 0.1.1 behaviour.
- `lib/credentials.py`: store an account once in a terminal (`set` / `status` / `delete`) in the Windows Credential Manager. The password is read without echo and never reaches tool arguments, results, or logs.
- Auto-login: `library_login` and `library_fetch` type the stored account into the route's login page, only on https pages whose host the profile allows. A captcha or second factor is left to the user. A rejected password pauses auto-login on that route for 15 minutes, so a wrong password cannot lock the account; storing the account again lifts the pause.
- `library_setup`: the configured institutions and routes, stored usernames, invalid profile files, and the exact terminal command to store an account.
- The `library-access` skill (`skill/SKILL.md`), registered when DSH provides the skills service: the retrieval ladder, what each status means, and how to onboard a new institution.
- `library_fetch` reports `login-failed`.
- `library_fetch` reports `not-found` with candidates for a title that does not name exactly one paper, and `failed` for a route that cannot be reached.

### Changed

- Tools are renamed from `scnu_*` to `library_*` and take an `institution`; `route` is a route id from the profile.
- Environment variables are renamed from `SCNU_ACCESS_*` to `LIBRARY_ACCESS_*`; `LIBRARY_ACCESS_INSTITUTION` picks the default institution.
- Data moves to `storages/dsh-library-access/`. On first start the cookies of `dsh-scnu-access` (or the older `dsh-scnu-library`) are imported.
- A federated route now checks its login before the publisher's institutional login, so an expired SSO session is renewed instead of ending as `paywalled`.
- Waiting for a manual login watches the current page instead of reloading the login page every few seconds.

### Fixed

- A title search no longer downloads a different paper. 0.1.1 took Crossref's first hit, so "Attention Is All You Need" fetched "Is Attention All You Need?". Titles are now normalized and compared against Crossref `query.title` and OpenAlex title search: every significant word must be present in nearly the same order, a title under three words never matches, and several matching works need a clear citation lead. A search source that does not answer (for example OpenAlex's shared daily quota, HTTP 429) is named in the result.
- `route=auto` no longer stops at the first route that fails to load: the failure is recorded in `attempts` and the next route runs.
- A URL that is itself a PDF (including an arXiv `abs`/`pdf` link) is saved directly instead of going through a login.
- A deleted account with a leftover auto-login pause reports `needs-login`, not `login-failed`.
- An auto-login that was submitted but did not finish reports that, instead of "no login form found".
- `library_stop` removes the stop request once the browser host has exited.

## 0.1.1

- Last release as `dsh-scnu-access`.
