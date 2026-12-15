# Stop the "Windows protected your PC" warning

Windows shows **"Windows protected your PC – Unknown publisher"** (SmartScreen) for any
installer that is not *code-signed*. There's no setting or trick that removes it. The only
real fix is to sign the app with a code-signing certificate issued in your name or your
company's name. This project is now ready for that: once you have a certificate,
`bundle.ps1` signs everything automatically.

## What you need to buy

The prices below are list prices checked in December 2026. Resellers are often cheaper.

| Option | Cost | Who can get it | Notes |
|---|---|---|---|
| **OV code-signing certificate** (recommended) | about $130–300 a year (for example SSL.com, Sectigo, DigiCert) | Anyone, worldwide. Comes as an "individual" (IV) or "organisation" (OV) certificate | Identity check takes a few business days |
| EV code-signing certificate | about $350–1,000 a year | Registered businesses only | Since 2024 it **no longer** removes the warning instantly. It builds trust the same way as OV, so it isn't worth the extra money for this |
| Azure Artifact Signing (formerly Trusted Signing) | about $9.99 a month | Organisations in the USA, Canada, EU and UK. Individuals in the USA and Canada only | **Not available from India**, so it doesn't fit unless you have a company in one of those countries |

**What to do:** buy a 1-year **OV code-signing certificate**. Buy the "individual" kind
if Kryllix isn't a registered company. Choose **one** of these ways to receive it:

* **USB token.** The CA posts you a small USB key. This is the simplest option and works
  with this build.
* **Cloud signing that installs into Windows.** For example, DigiCert KeyLocker or a
  similar service. The certificate shows up in Windows like a token does.

Since June 2023, certificate companies are no longer allowed to give you a plain `.pfx`
file. The key always lives on a token or in the cloud. The `.pfx` option in `sign.ps1` is
only for an older certificate you may already have.

The name on the certificate is the publisher name Windows shows. Set the same name in
`KRYLLIX_PUBLISHER` (see below) so the installer matches it.

## How long until the warning disappears

* **Right after signing:** the "Unknown publisher" text is replaced by your name. On
  some PCs, SmartScreen may still show a "not commonly downloaded" prompt for a while.
* **SmartScreen reputation builds up** as more people install your signed files without
  problems. It's tied to your certificate, so every new version you sign with the same
  certificate keeps the trust. That's why every release must be signed with the same
  certificate.
* Typically it takes from a few days to a few weeks of normal installs. Microsoft doesn't
  publish an exact number.
* **Speeding it up:** submit the signed installer to Microsoft as a false positive.
  Go to <https://www.microsoft.com/wdsi/filesubmission>, choose "Software developer", and
  upload the installer. This also clears any Microsoft Defender detection.

## How to build a signed release

1. Install the Windows SDK and tick the **"Windows SDK Signing Tools for Desktop Apps"**
   component. This provides `signtool.exe`.
2. Plug in the USB token, or install the cloud-signing tool. Then find the certificate's
   **thumbprint**: open `certmgr.msc`, go to Personal → Certificates, open your
   certificate, then Details → Thumbprint.
3. In PowerShell, for this session only:

   ```powershell
   $env:KRYLLIX_SIGN_THUMBPRINT = "<thumbprint>"
   $env:KRYLLIX_PUBLISHER       = "<name exactly as on the certificate>"
   .\bundle.ps1 -Version 0.2.0 -RequireSigning
   ```

   `-RequireSigning` stops the build if signing isn't set up, so an unsigned file can't
   go out by mistake.

The build signs **KryllixTrade.exe**, the **installer** and the **uninstaller**. Each
signature uses SHA-256 and an RFC 3161 timestamp, so the signatures stay valid after the
certificate expires. The build then checks each signature.

Without a certificate, the build still works. It prints a yellow warning that the files
are unsigned.

**Never** put the certificate, its password or any token PIN in this folder. They are
read only from environment variables.

## Other things this build already does to look less suspicious

* The app and the installer now carry full Windows file details: company, product name,
  description, version and copyright. You can see them under Properties → Details.
* UPX compression is turned off. Packed executables are a common cause of antivirus false
  alarms.
* Known trait we left as it is: the app is a PyInstaller "one-file" exe that unpacks
  itself to a temporary folder when it starts. Some antivirus tools are wary of that
  pattern. Signing removes most of the concern. Building it as a folder instead would
  remove the rest and make the app start faster, but that's a bigger packaging change.
