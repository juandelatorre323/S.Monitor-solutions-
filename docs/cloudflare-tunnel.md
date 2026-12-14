# Permanent address with a named Cloudflare Tunnel

These steps give the app a fixed address on your own domain, such as `https://timeclock.yourdomain.com`.
The app runs on your own Windows computer (for example jay-pc). Cloudflare Tunnel connects it to the internet without opening any ports on your router. Cloudflare Access puts an email sign-in in front of it, so only the people you list can reach it.

Cloudflare's menus were checked against its documentation in December 2026. If a name differs, search for it in the dashboard.

## What you need

- **A Cloudflare account.** Sign up at dash.cloudflare.com. It's free.
- **A domain that uses Cloudflare.** Add it under **Add a domain** in the dashboard, then change the domain's nameservers to the two that Cloudflare gives you. The free plan is enough. The domain must show as **Active** before you continue.
- **Cloudflare Zero Trust.** It covers both Tunnel and Access. The first time you open it, you pick a plan; the free plan covers up to 50 users.
- **The Windows computer that will run the app.** It needs the app folder (cloned or unzipped) and Python 3.10 or newer, and it must stay on and connected.

## 1. Run the app all the time on the computer

1. Open a terminal in the app folder and set it up once:
   ```
   python -m venv .venv
   .venv\Scripts\activate
   pip install -r requirements.txt
   ```
2. Create a file called `start-timeclock.bat` in the app folder. Put this in it, replacing `choose-a-setup-key` with your own setup key:
   ```bat
   @echo off
   cd /d "%~dp0"
   set ADMIN_PASSWORD=choose-a-setup-key
   set TRUST_PROXY=1
   set SECURE_COOKIES=1
   .venv\Scripts\waitress-serve.exe --listen=127.0.0.1:5000 --call timeclock:create_app
   ```
   - The setup key is only used to create the first admin account.
   - `TRUST_PROXY=1` makes the audit log record each visitor's real address (from Cloudflare's `CF-Connecting-IP` header) instead of the tunnel's.
   - `SECURE_COOKIES=1` keeps sign-ins on HTTPS.
   - `127.0.0.1` means only this computer and the tunnel can reach the app directly.
3. Double-click `start-timeclock.bat` and check that http://localhost:5000 opens in a browser on that computer. Leave it running.
4. To start the app automatically, open **Task Scheduler** and choose **Create Task**:
   - **General:** name it "S.Monitor time clock". Choose **Run whether user is logged on or not**.
   - **Triggers:** **New**, then **At startup**.
   - **Actions:** **New**, then **Start a program**. Pick `start-timeclock.bat`, and in **Start in** enter the app folder.
   - **Settings:** untick **Stop the task if it runs longer than**.

The data is kept in `instance\timeclock.db` inside the app folder. For encrypted daily off-site backups, see [r2-backups.md](r2-backups.md).

## 2. Create the Access application first

Do this before the tunnel route. Until an Access application exists, anyone who knows the address can reach the app.

1. In the Cloudflare dashboard, go to **Zero Trust > Access controls > Applications**, then **Create new application**.
2. Choose **Self-hosted and private**, then **Add public hostname**.
   - **Subdomain:** `timeclock`
   - **Domain:** your domain
3. Under **Access policies**, create a policy:
   - **Name:** "Testers and staff"
   - **Action:** Allow
   - **Include:** **Emails**, then add each person's email address. To let everyone at your organization in, use **Emails ending in** with `@yourdomain.com` instead.
4. **Login methods:** choose **One-time PIN**, which emails people a code. If it isn't listed, add it under the Zero Trust identity provider or login method settings.
5. **Session duration:** how often people must enter a new code. 24 hours suits staff. For kiosks, see step 5.
6. Select **Create**.

## 3. Create the tunnel and point it at the app

1. Go to **Networking > Tunnels** and select **Create a tunnel**.
2. Name it, for example `smonitor-timeclock`, and select **Create Tunnel**.
3. Choose **Windows**. Copy the installation command shown, open a terminal **as administrator** on the computer, and run it.
   - It installs `cloudflared` as a Windows service, which starts on its own after a reboot.
   - The command contains a secret token. Don't share it or save it anywhere else.
4. Wait for the tunnel to show as connected, then select **Continue**.
5. Open the tunnel, go to the **Routes** tab, select **Add route**, then **Published application**.
   - **Subdomain:** `timeclock`. **Domain:** your domain. These must match the Access application.
   - **Service URL:** `http://localhost:5000`
   - Select **Add route**.
6. In the route's settings, turn on **Protect with Access**, and pick the Access application from step 2. `cloudflared` then rejects any request without a valid Access sign-in, even one that somehow skips Cloudflare.

The tunnel should be listed as **Healthy** under **Networking > Tunnels**.

## 4. Check it

1. In a private browser window, open `https://timeclock.yourdomain.com`.
2. Cloudflare should ask for your email and send you a code. Enter the code.
3. The app's kiosk page should appear. Go to `/admin`, create the first admin account with your setup key, and sign in.
4. Try an email address that isn't in the policy. Cloudflare should refuse it.

## 5. Kiosks and RFID readers

- **Kiosk tablets** sign in through Access once, like a person, using an email you add to the policy, e.g. a shared kiosk mailbox. To avoid a new code every day, create a second policy for kiosk emails with a longer session duration, such as one month.
- **USB keyboard-style readers** plugged into a kiosk tablet just type into the kiosk page, so nothing extra is needed.
- **The RFID reader bridge** (`reader_bridge.py`) is easiest to run on the same computer as the app. Point it at `http://localhost:5000`, which doesn't go through Cloudflare, so it needs no Access sign-in.

- **The iOS app** signs in through Access like a browser. Its version check (`/app/config`) and Apple's link check (`/.well-known/apple-app-site-association`) need a Bypass rule; see [testflight.md](testflight.md).

## 6. Turning it off or changing it

- **Pause public access:** in **Networking > Tunnels**, open the tunnel and remove the published application route. The app keeps running locally.
- **Stop the tunnel service on the computer:** in an administrator terminal, run `sc stop cloudflared`. Run `sc start cloudflared` to start it again.
- **Add or remove people:** edit the Access policy. Changes apply at their next sign-in.

## Before real resident data goes on it

- **Make-believe data only, for now.** Until your contract and the BOP security review approve this setup, use made-up data.
- **Look after the computer.** Keep it patched and turn on disk encryption (BitLocker). Back up `instance\timeclock.db` daily ([r2-backups.md](r2-backups.md)).
- **Access is a second lock, not a replacement.** The app still requires its own sign-in, and its audit log records every action.
