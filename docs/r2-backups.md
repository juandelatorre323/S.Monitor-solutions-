# Encrypted off-site backups to Cloudflare R2

`backup_r2.py` makes a daily backup of the time clock data and stores it in a Cloudflare R2 bucket.

- **What's backed up:** a consistent copy of `instance\timeclock.db`, taken while the app keeps running, plus the `instance\photos` folder.
- **Encryption:** the backup is encrypted on this computer with the key in `instance\backup.key` before it's uploaded. Cloudflare only ever stores encrypted files.
- **Local copies:** an encrypted copy is also kept in `instance\backups` for 7 days. Change that with `BACKUP_KEEP_LOCAL_DAYS`.

R2's dashboard menus were checked against Cloudflare's documentation in December 2026. If a name differs, search for it in the dashboard.

## 1. Make the encryption key

In the app folder, run:

```
pip install -r requirements.txt
.venv\Scripts\python.exe backup_r2.py init
```

This creates two files:

- `instance\backup.key`, the encryption key.
- `instance\r2-backup.ini`, the R2 settings file.

The `instance` folder is ignored by Git. If either file already exists, it's left unchanged.

**Copy the key somewhere other than this computer now**, for example a password manager. Open `instance\backup.key` in Notepad and copy the line. If the computer is lost, you can't read the backups without this key.

## 2. Create the bucket

1. In the Cloudflare dashboard, go to **Storage & databases > R2 > Overview** and select **Create bucket**.
2. Name it `smonitor-timeclock-backups`. Bucket names can only contain lowercase letters, numbers and hyphens.
3. Leave the bucket private. Don't connect a custom domain or turn on public access.

## 3. Protect old backups and expire them

Open the bucket and go to **Settings**.

- **Bucket lock rules:** add a rule with no prefix and a retention period, for example 30 days. Until that period is over, nobody can delete or overwrite a backup, even with the API token. This protects you if the computer or the token is ever compromised, for example by ransomware.
- **Object lifecycle rules:** add a rule that deletes objects after the period you keep backups. It must be at least as long as the lock period.

Choose both periods from your contract's records requirements. A lock always wins over a lifecycle rule: an object isn't deleted until its lock period is over.

## 4. Create an API token for this computer

1. In **R2 > Overview**, select **Manage** next to **API Tokens**, then **Create Account API token**.
2. **Permissions:** **Object Read & Write**.
3. **Specify bucket(s):** **Apply to specific buckets only**, then pick `smonitor-timeclock-backups`.
4. Select **Create Account API token**.
5. Copy the **Access Key ID** and the **Secret Access Key**. The secret is shown only once.
6. Open `instance\r2-backup.ini` in Notepad and fill in these values:
   - `R2_ACCOUNT_ID`: your account ID, shown on the R2 Overview page.
   - `R2_ACCESS_KEY_ID`
   - `R2_SECRET_ACCESS_KEY`

   For a bucket created in the EU jurisdiction, also uncomment `R2_ENDPOINT`.

Don't paste these values into chat, email or a shared document.

The settings can also come from environment variables with the same names. Environment variables override the file.

## 5. Run a backup and test restoring it

```
.venv\Scripts\python.exe backup_r2.py backup
.venv\Scripts\python.exe backup_r2.py list
.venv\Scripts\python.exe backup_r2.py restore timeclock-YYYYMMDD-HHMMSS.zip.enc --to C:\restore-test
```

`restore` downloads the backup, decrypts it and unpacks it into a new folder. It then runs SQLite's integrity check and prints how many rows each table has. It never writes into a folder that isn't empty, so it can't overwrite the live data. Delete the test folder afterwards, because it holds unencrypted data.

Test a restore at least once a month. The README's security section asks for this.

**To put a backup back for real:**

1. Stop the app.
2. Rename `instance` to `instance-old`.
3. Make a new `instance` folder. Copy `timeclock.db` and `photos` into it from the restored folder.
4. Copy `secret_key`, `backup.key` and `r2-backup.ini` into it from `instance-old`. The backups don't contain them.
5. Start the app.

If `secret_key` was lost, everyone just has to sign in again.

## 6. Run it every day

Open PowerShell in the app folder and run:

```powershell
$app = (Get-Location).Path
$action = New-ScheduledTaskAction -Execute "$app\.venv\Scripts\python.exe" -Argument "backup_r2.py backup" -WorkingDirectory $app
$trigger = New-ScheduledTaskTrigger -Daily -At 2am
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -RunOnlyIfNetworkAvailable
Register-ScheduledTask -TaskName "S.Monitor R2 backup" -Action $action -Trigger $trigger -Settings $settings
```

`-StartWhenAvailable` runs a missed backup as soon as the computer is back on. To run it while nobody is signed in, open the task in **Task Scheduler** and choose **Run whether user is logged on or not**.

Check that it ran:

- **Task Scheduler:** the **Last Run Result** column should show `0x0`.
- **Backup list:** `backup_r2.py list` should show a new backup each day.
