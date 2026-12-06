# Releasing

## Versioning

Each package keeps its own version. A release is one tag whose name carries the
package:

```
<package>-v<version>
```

Examples: `dsh-turn-notify-v1.0.0`, `dsh-better-at-v0.3.0`,
`dsh-session-delete-v1.0.3`, `dsh-library-access-v0.2.0`.

The tag version must equal the package's `package.json` version; the release
workflow refuses a mismatch.

## Steps

1. Change the package under `packages/<package>/`.
2. Bump its `package.json` version and add a `CHANGELOG.md` entry.
3. Run the package gate locally:

   ```powershell
   cd packages/<package>
   npm ci
   npm run check
   ```

4. Commit and push `main`. Wait for the CI matrix to pass.
5. Create and push the tag:

   ```powershell
   git tag dsh-better-at-v0.3.1
   git push origin dsh-better-at-v0.3.1
   ```

6. The `Release` workflow checks the version, builds and packs the package, and
   creates the GitHub release with `<package>-<version>.tgz` attached.
7. Verify the asset:

   ```powershell
   gh release view dsh-better-at-v0.3.1 --repo Ruiming-cn/ruiming-dsh-plugins --json assets
   ```

## Manual fallback

If Actions is unavailable, cut the same release locally:

```powershell
cd packages/<package>
npm ci
npm run check
npm pack

gh release create <package>-v<version> `
  --repo Ruiming-cn/ruiming-dsh-plugins `
  --title "<package> v<version>" `
  --notes "See CHANGELOG.md" `
  ./<package>-<version>.tgz
```

Keep the tag and the tarball filename in step with the package version; the
README install URL depends on all three.
