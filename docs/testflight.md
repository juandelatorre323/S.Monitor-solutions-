# Testing on iPhone and iPad with TestFlight

The iOS app in `ios/` is a small app around the web app: it opens your time clock's web address full screen and adds what a plain web view lacks. Every feature still comes from the web app, so there's nothing to rebuild when the web app changes.

- Confirm dialogs work, such as "Delete …?".
- Print buttons open the iOS print dialog.
- Pages that open in a new tab, such as Print pass, open as a sheet with **Done** and a print button.
- CSV exports open the iOS share sheet, so you can save them to Files, AirDrop them or email them.
- Links to other websites open in Safari.
- Pull down to refresh. If the server can't be reached, a **Try again** screen appears.
- Sign-ins are kept between launches.

You don't need a Mac. A GitHub-hosted Mac builds the app and uploads it to TestFlight when you run the **TestFlight** workflow.

## What you need

1. **An Apple Developer Program membership** ($99 a year, at developer.apple.com/programs). An organization needs a D-U-N-S number to enrol as a company. Note your **Team ID** from developer.apple.com > Account > Membership details.
2. **A public https address for the web app.** Testers' phones open it over the internet, so `localhost` won't work. Follow [cloudflare-tunnel.md](cloudflare-tunnel.md) to get one, such as `https://timeclock.yourdomain.com`. If it's protected by Cloudflare Access, testers sign in with the emailed code inside the app.
3. **Made-up data only.** Use made-up data until your contract and the BOP security review approve this setup, as for the web app.

## 1. Create the app in App Store Connect

1. Go to appstoreconnect.apple.com > **Apps** > **+** > **New App**.
2. Fill in the details:
   - **Platform:** iOS.
   - **Name:** for example "S.Monitor Time Clock". It must be unique on the App Store, but testers are the only ones who see it.
   - **Primary language:** English (U.S.).
   - **Bundle ID:** pick **Register a new bundle ID** if it's offered (it opens the developer site), or create one under developer.apple.com > Certificates, IDs & Profiles > Identifiers. Use reverse-domain form, e.g. `com.yourcompany.timeclock`.
   - **SKU:** any internal code, e.g. `smonitor-timeclock`.
   - **User access:** Full access.

## 2. Create an App Store Connect API key

The workflow uses this key to sign the app and upload it.

1. In App Store Connect, go to **Users and Access** > **Integrations** > **App Store Connect API** > **Team Keys** and select **+**.
2. **Name:** "GitHub TestFlight". **Access:** **Admin**. Admin access is needed so Xcode can create the signing certificate for you; a lower role fails with a signing error.
3. Download the `.p8` file. You can only download it once, so keep it somewhere safe and don't email or share it.
4. Note the **Key ID**, shown next to the key, and the **Issuer ID**, shown at the top of the page.

## 3. Add the settings to GitHub

In the GitHub repository, go to **Settings** > **Secrets and variables** > **Actions**.

On the **Secrets** tab, add each of these with **New repository secret**:

| Name | Value |
|---|---|
| `APPLE_TEAM_ID` | Your Team ID, e.g. `A1B2C3D4E5` |
| `ASC_KEY_ID` | The API key's Key ID |
| `ASC_ISSUER_ID` | The Issuer ID |
| `ASC_KEY_P8` | Open the `.p8` file in Notepad and paste all of it, including the `BEGIN` and `END` lines |

On the **Variables** tab, add each of these with **New repository variable**:

| Name | Value |
|---|---|
| `APP_BUNDLE_ID` | The bundle ID from step 1, e.g. `com.yourcompany.timeclock` |
| `APP_SERVER_URL` | The web app's address, e.g. `https://timeclock.yourdomain.com` |

## 4. Build and upload

1. In GitHub, open the **Actions** tab, then pick **TestFlight** on the left.
2. Select **Run workflow**, leave the version as `1.0` (or type a new one), and select **Run workflow** again.
3. The run takes about 10–15 minutes. A green tick means the build was uploaded.
4. Apple then processes the build, which usually takes 5–30 minutes. It appears in App Store Connect under your app > **TestFlight**.

Every run gets a new build number automatically. Run it again whenever you want a new build, for example after changing the address. Changes to the web app itself don't need a new build.

If a run fails, open it and read the red step:

- **Check the settings** means a secret or variable is missing or misspelt.
- **Build the archive** with "No profiles" or "certificate" in the error usually means the API key isn't Admin, or `APPLE_TEAM_ID` is wrong.
- **Upload to TestFlight** with "No suitable application records" means the bundle ID doesn't match the app created in step 1.

## 5. Invite testers

There are two kinds of testing:

- **Internal testing (start here).** Up to 100 people who are users in your App Store Connect team. There's no Apple review, and builds are available as soon as they've processed.
  1. Add each person under **Users and Access** with a role such as **Developer** or **Marketing**.
  2. In your app, go to **TestFlight** > **Internal Testing**, select **+**, create a group, add them, and add the build.
- **External testing.** Up to 10,000 people by email or a public link. The first build of each version needs **Beta App Review**, which needs a description, a feedback email and contact details. Apple can turn down apps that only show a website (App Review Guideline 4.2), so use internal testing unless you need more people.

Testers install the **TestFlight** app from the App Store, accept the invitation (by email or link) and install S.Monitor from there. Builds expire after 90 days, so run the workflow again for a fresh one.

## Working together with the web app

The app and the web app recognize each other.

- **The web app knows when it's in the app.** The app adds `SMonitorApp/<version>` to every request. Pages get an `in-app` class, which hides browser-only hints such as "add it to the home screen".
- **The audit log shows the app.** Entries made from the app show "iOS app 1.0" after the address, so reviewers can tell phone entries from browser entries. This is part of the hash-chained record.
- **Version check.** At launch the app asks the server (`GET /app/config`) whether its version is still supported. To retire old builds, set `MIN_APP_VERSION` on the server (for example `1.1`). Older apps then show **Update needed** with a button that opens TestFlight, and a red banner on every page.
- **Links open in the app (optional).** Links to the time clock in emails or texts can open in the app instead of Safari, and saved passwords are shared with Safari. To turn this on:
  1. On the server, set `IOS_APP_ID` to your Team ID and bundle ID joined by a dot, e.g. `A1B2C3D4E5.com.yourcompany.timeclock`. The server then publishes `/.well-known/apple-app-site-association`, which tells iOS the site and app belong together.
  2. In GitHub, add the variable `ENABLE_UNIVERSAL_LINKS` with the value `true`, then run the workflow again.
  3. Testers delete and reinstall the app, because iOS checks the link only when the app is installed.
- **`smonitor://` links** open a page of the web app from other apps. For example, `smonitor://movement/travel` opens the daily travel log.

**If the site is behind Cloudflare Access,** Apple's servers and the app's version check can't sign in. In Cloudflare, add a second Access application for the same hostname with a **Bypass** policy (Include: Everyone), covering only these two paths:

- `/.well-known/apple-app-site-association`
- `/app/config`

Neither returns anything private.

## Using the app

- **Kiosk iPads:** sign in once, open the kiosk page, and turn on **Guided Access** (Settings > Accessibility > Guided Access) to lock the iPad to the app. USB keyboard-style RFID readers plugged into the iPad type into the kiosk page as usual.
- **Changing the address:** update `APP_SERVER_URL` and run the workflow again.
- **The app's code:** `ios/SMonitor/`. `ios/project.yml` describes the Xcode project. On a Mac, `brew install xcodegen && cd ios && xcodegen generate` creates `SMonitor.xcodeproj` for opening in Xcode.
