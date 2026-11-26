Kryllix Trade - portable edition
================================

Runs on macOS, Linux and Windows. It only needs Python 3.10 or newer (no other
packages), and it does not install anything: unzip the folder anywhere and start it.

macOS
-----
1. Install Python 3.10 or newer if you do not have it:
     https://www.python.org/downloads/      or      brew install python
2. Unzip this folder (for example into your Documents folder).
3. Start the app, either way:
     - Double-click  run.command
     - or open Terminal in this folder and run:   bash run.sh
4. Your browser opens at a local address such as http://127.0.0.1:52345/.
   Use "Stop app" in the top bar (or Ctrl+C in Terminal) to quit.

If macOS refuses to open run.command ("cannot verify the developer"):
  - Right-click run.command > Open > Open, or run once in Terminal:
        xattr -dr com.apple.quarantine "<path to this folder>"
  - If the file is not executable:   chmod +x run.command run.sh

Windows
-------
Double-click run.bat (requires Python 3.10+ from python.org).
For a normal Windows install use the KryllixTrade-Setup installer instead.

Linux
-----
Run:  bash run.sh

Where things are stored
-----------------------
- Database and settings: the "data" folder next to run.sh (copy the folder to move
  your sessions). Set KRYLLIX_DATA_DIR to use another location.
- Dhan credentials and the license key are NOT stored in that folder:
    macOS    -> your login Keychain (item "Kryllix Trade")
    Windows  -> Windows DPAPI (current user)
    Linux    -> an owner-only file in data/secrets (permission-protected)
  So after moving to another computer, re-enter the Dhan details and re-activate
  the license there.

Desktop alerts
--------------
Entry / target / stop-loss alerts use the system notification centre. On macOS the
first alert may ask you to allow notifications for "Script Editor"
(System Settings > Notifications). Use Settings > Alerts > "Send a test
notification" in the app to check.

Version
-------
The version is in version.txt and shown at the bottom of the left panel in the app.

Charts use TradingView Lightweight Charts (Apache-2.0), bundled in static/vendor.
