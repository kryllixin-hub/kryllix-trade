# Open Kryllix Trade from anywhere (Tailscale)

Tailscale makes a private, encrypted link between your own devices. Nothing is
opened to the whole internet.

## One-time setup

1. **On the PC that runs Kryllix Trade**
   - Install the new Kryllix Trade build (it adds the Windows Firewall rule).
   - Open Kryllix Trade → Settings → **Remote access**.
   - Keep **Allow other devices** on, type a **password** (at least 8
     characters) and press **Save**.
   - Install Tailscale from tailscale.com, sign in, and keep it running.
   - In Settings → Remote access, copy the address under
     **From anywhere with Tailscale**. It looks like `http://100.x.y.z:47820/`.

2. **On your phone or the other PC**
   - Install Tailscale and sign in with the **same account**. Switch it on.
   - Open the copied address in the browser and enter the password once.

## If it does not open

- Use the **100.x** address, not `192.168.x.x`. The 192.168 address works only
  on your home Wi-Fi.
- Tailscale must be switched on on **both** devices. In the Tailscale app, the
  PC should show as connected.
- The PC must be on, awake, and Kryllix Trade must be running.
- Use port **47820** (or the port shown in Remote access). Older builds used a
  new random port on every start.
- If Windows asked about the firewall before and you chose Cancel, reinstall
  the new build: it replaces that block with the right rule.
- Still stuck? In Remote access, check the yellow note, then restart
  Kryllix Trade.

## Good to know

- Other devices stay signed in for 30 days. Changing the password signs them
  all out.
- Settings can be changed only on the PC running the app.
- Do not set up port forwarding on your router. Tailscale already gives a
  secure link.
