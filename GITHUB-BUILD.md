# Automatic builds on GitHub

`.github/workflows/build.yml` builds Kryllix Trade on GitHub's own Windows
machines, so you don't have to build on your PC.

| You push | GitHub makes | Version |
|---|---|---|
| Any branch | Installer + portable zip, under the run's **Artifacts** (kept 30 days) | `version.txt` + run number, e.g. `0.1.20.57` |
| A tag like `v0.2.0`, or Run workflow with a release version | The same, plus a **draft** release `v0.2.0` that you publish when ready | `0.2.0` |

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

## Publishing an update to everyone (you decide)

Both repositories stay **private**. The app never holds a GitHub password or
token. It asks your license service (the Google Apps Script), which checks the
license and then reads the newest published release with a token that only the
script knows. Only active licenses get updates.

**One-time setup**

1. Create a **private** repository, e.g. `kryllix-trade-releases`. Tick
   "Add a README" so it is not empty.
2. Create two fine-grained tokens: GitHub → Settings → Developer settings →
   Fine-grained tokens. For each, Repository access is **only**
   `kryllix-trade-releases`.
   - **Write token**, for GitHub Actions: permission Contents **Read and write**.
   - **Read token**, for the license service: permission Contents **Read-only**.
3. In your code repository → Settings → Secrets and variables → Actions:
   - Variable `KRYLLIX_RELEASES_REPO` = `<you>/kryllix-trade-releases`
   - Secret `KRYLLIX_RELEASE_TOKEN` = the write token
4. Open your license Apps Script:
   - Replace the code with the new `static/license-service.gs`.
   - Project Settings → Script properties → add `GITHUB_TOKEN` = the read
     token, and `RELEASES_REPO` = `<you>/kryllix-trade-releases`.
   - Deploy → **Manage deployments** → edit (pencil) → Version: **New version**
     → Deploy. Editing the existing deployment keeps the same URL, so
     installed apps keep working. Don't make a new deployment.
5. Install one build made after this change. Older builds don't check for
   updates.

**Each release**

1. Build a release, either way:
   - push a tag: `git tag v0.2.0` then `git push origin v0.2.0`, or
   - Actions → Build installer → **Run workflow** → pick the branch → type
     `0.2.0` in "Release version".
2. GitHub makes a **draft** release v0.2.0 in `kryllix-trade-releases`.
   Installed apps can't see drafts.
3. Download the installer from the draft and try it.
4. Happy with it? Open the draft and press **Publish release**.
5. Within 6 hours every licensed copy shows "Kryllix Trade 0.2.0 is ready to
   install" at the top of the app, an **Update** button in the sidebar, the
   Settings → Updates tab, a desktop notification, and **Install update** at the
   top of the tray menu. Settings → Updates → Check now checks at once.

Installing gets a short-lived download link through the license service,
downloads the installer, checks it matches the published file, closes the app, upgrades it silently and starts it again. Data is kept.
Windows asks for administrator permission once. Only the PC running the app can
install. Other devices see the notice.

Not happy with a draft? Delete it, fix, and build the same version again.
Release numbers must go up (0.2.0 → 0.2.1). Branch test builds like 0.1.20.57
are never offered as updates.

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
