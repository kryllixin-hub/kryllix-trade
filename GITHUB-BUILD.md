# Automatic builds on GitHub

`.github/workflows/build.yml` builds Kryllix Trade on GitHub's own Windows
machines, so you don't have to build on your PC.

| You push | GitHub makes | Version |
|---|---|---|
| Any branch | Installer + portable zip, under the run's **Artifacts** (kept 30 days) | `version.txt` + run number, e.g. `0.1.20.57` |
| A tag like `v0.2.0` | The same, plus a **Release** `v0.2.0` with both files attached | `0.2.0` |

Tests run first; if any fail, nothing is built.

## One-time setup

1. Create a **private** repository on GitHub (for example `kryllix-trade`).
2. In `F:\kryllix-trade\src`, run (the first two lines put the workflow where
   GitHub looks for it):

   ```
   mkdir .github\workflows -Force
   Move-Item ci\build.yml .github\workflows\build.yml -Force
   git init -b main
   git add .
   git commit -m "Kryllix Trade"
   git remote add origin https://github.com/<you>/kryllix-trade.git
   git push -u origin main
   ```

   `.gitignore` keeps out `.venv`, `build`, `dist`, databases, certificates and
   logs. Your Dhan keys in `F:\kryllix-trade\req` are outside this folder, so
   they are never uploaded. Never copy them into `src`.
3. Open the repository → **Actions** to watch the first build.

## Everyday use

- **Test build from a branch:** push the branch. Open Actions → the run →
  **Artifacts** → download `KryllixTrade-<branch>-<version>`.
- **Release:** set the new version and tag it:

  ```
  git tag v0.2.0
  git push origin v0.2.0
  ```

  The Release appears under **Releases** with the installer attached.

## Code signing (optional)

Without a certificate the build still works, is unsigned, and the run shows a
yellow "Unsigned build" warning. To sign, add these under Settings → Secrets and
variables → Actions:

- Secret `KRYLLIX_SIGN_PFX_BASE64`: your .pfx file as base64. On your PC:
  `[Convert]::ToBase64String([IO.File]::ReadAllBytes("C:\certs\kryllix.pfx")) | Set-Clipboard`
- Secret `KRYLLIX_SIGN_PFX_PASSWORD`: the .pfx password.
- Variable (not secret) `KRYLLIX_PUBLISHER`: the publisher name on the certificate.

Certificates that live only on a USB token or in a cloud HSM can't be used this
way on GitHub's machines; see SIGNING.md.
