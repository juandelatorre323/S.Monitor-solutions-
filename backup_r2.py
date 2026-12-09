"""Encrypted off-site backups of the time clock data to Cloudflare R2.

    python backup_r2.py init                      # once: makes the encryption key and a settings file
    python backup_r2.py backup                    # snapshot, encrypt, upload (run daily)
    python backup_r2.py backup --local-only       # snapshot and encrypt, no upload
    python backup_r2.py list                      # backups in the bucket
    python backup_r2.py restore NAME --to DIR     # download (or read a local file), decrypt, check

A backup holds a consistent copy of instance/timeclock.db (taken with SQLite's online backup, so
the app can keep running) and the instance/photos folder, zipped and encrypted with the key in
instance/backup.key before it leaves this computer. R2 only ever sees encrypted files.

Keep a copy of instance/backup.key somewhere other than this computer, such as a password manager.
Without it the backups cannot be read.

R2 settings come from environment variables, or from instance/r2-backup.ini:
    R2_ACCOUNT_ID, R2_BUCKET, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY, and optionally R2_ENDPOINT
    (for example https://<account id>.eu.r2.cloudflarestorage.com for an EU-jurisdiction bucket).
"""
import argparse
import configparser
import datetime as dt
import hashlib
import hmac
import io
import os
import sqlite3
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
INSTANCE = os.environ.get("TIMECLOCK_INSTANCE", os.path.join(HERE, "instance"))
KEY_FILE = os.path.join(INSTANCE, "backup.key")
SETTINGS_FILE = os.path.join(INSTANCE, "r2-backup.ini")
LOCAL_DIR = os.path.join(INSTANCE, "backups")
PREFIX = "timeclock/"
KEEP_LOCAL_DAYS = int(os.environ.get("BACKUP_KEEP_LOCAL_DAYS", "7"))
SETTING_NAMES = ("R2_ACCOUNT_ID", "R2_BUCKET", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_ENDPOINT")

SETTINGS_TEMPLATE = """# R2 settings for backup_r2.py. This file holds a secret: keep it out of Git and off shared drives.
[r2]
R2_ACCOUNT_ID =
R2_BUCKET = smonitor-timeclock-backups
R2_ACCESS_KEY_ID =
R2_SECRET_ACCESS_KEY =
# R2_ENDPOINT = https://<account id>.eu.r2.cloudflarestorage.com
"""


# ---------- AWS Signature Version 4 (R2 speaks the S3 API) ----------

def _quote(s, safe="-_.~"):
    return urllib.parse.quote(s, safe=safe)


def sign_request(method, host, path, query, headers, payload_hash, access_key, secret_key,
                 region="auto", service="s3", now=None):
    """Return the headers to send, including Authorization. `path` is unencoded."""
    now = now or dt.datetime.now(dt.timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    day = amz_date[:8]
    hdrs = {k.lower(): str(v).strip() for k, v in headers.items()}
    hdrs.update({"host": host, "x-amz-content-sha256": payload_hash, "x-amz-date": amz_date})
    signed = ";".join(sorted(hdrs))
    canonical = "\n".join([
        method,
        _quote(path, safe="/-_.~"),
        "&".join(f"{_quote(k)}={_quote(str(v))}" for k, v in sorted(query.items())),
        "".join(f"{k}:{hdrs[k]}\n" for k in sorted(hdrs)),
        signed,
        payload_hash,
    ])
    scope = f"{day}/{region}/{service}/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope,
                         hashlib.sha256(canonical.encode()).hexdigest()])
    k = ("AWS4" + secret_key).encode()
    for part in (day, region, service, "aws4_request"):
        k = hmac.new(k, part.encode(), hashlib.sha256).digest()
    sig = hmac.new(k, to_sign.encode(), hashlib.sha256).hexdigest()
    hdrs["authorization"] = (f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
                             f"SignedHeaders={signed}, Signature={sig}")
    return hdrs


class R2:
    def __init__(self, settings):
        missing = [n for n in SETTING_NAMES[:4] if not settings.get(n)]
        if missing:
            sys.exit(f"Missing R2 settings: {', '.join(missing)}. Fill in {SETTINGS_FILE} "
                     "or set them as environment variables.")
        endpoint = settings.get("R2_ENDPOINT") or f"https://{settings['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com"
        self.host = urllib.parse.urlparse(endpoint).netloc
        self.base = endpoint.rstrip("/")
        self.bucket = settings["R2_BUCKET"]
        self.access, self.secret = settings["R2_ACCESS_KEY_ID"], settings["R2_SECRET_ACCESS_KEY"]

    def _call(self, method, key="", query=None, body=b"", headers=None):
        query = query or {}
        path = f"/{self.bucket}/{key}" if key else f"/{self.bucket}"
        hdrs = sign_request(method, self.host, path, query, headers or {},
                            hashlib.sha256(body).hexdigest(), self.access, self.secret)
        url = self.base + _quote(path, safe="/-_.~")
        if query:
            url += "?" + "&".join(f"{_quote(k)}={_quote(str(v))}" for k, v in sorted(query.items()))
        hdrs.pop("host")
        req = urllib.request.Request(url, data=body if method == "PUT" else None, method=method, headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")
            code = ET.fromstring(detail).findtext("Code") if detail.startswith("<") else detail[:200]
            sys.exit(f"R2 {method} {path} failed: HTTP {e.code} {code}")

    def put(self, key, body):
        self._call("PUT", key, body=body, headers={"content-type": "application/octet-stream"})

    def get(self, key):
        return self._call("GET", key)

    def list(self, prefix):
        items, token = [], None
        while True:
            q = {"list-type": "2", "prefix": prefix}
            if token:
                q["continuation-token"] = token
            root = ET.fromstring(self._call("GET", query=q))
            ns = {"s": root.tag.split("}")[0].strip("{")} if root.tag.startswith("{") else {}
            p = "s:" if ns else ""
            for c in root.findall(f"{p}Contents", ns):
                items.append((c.findtext(f"{p}Key", namespaces=ns), int(c.findtext(f"{p}Size", namespaces=ns)),
                              c.findtext(f"{p}LastModified", namespaces=ns)))
            token = root.findtext(f"{p}NextContinuationToken", namespaces=ns)
            if not token:
                return items


# ---------- settings and key ----------

def load_settings():
    settings = {}
    if os.path.exists(SETTINGS_FILE):
        cp = configparser.ConfigParser()
        cp.optionxform = str
        cp.read(SETTINGS_FILE, encoding="utf-8")
        if cp.has_section("r2"):
            settings.update({k: v.strip() for k, v in cp.items("r2") if v.strip()})
    settings.update({n: os.environ[n] for n in SETTING_NAMES if os.environ.get(n)})
    return settings


def load_fernet():
    from cryptography.fernet import Fernet
    if not os.path.exists(KEY_FILE):
        sys.exit(f"No encryption key at {KEY_FILE}. Run: python backup_r2.py init")
    with open(KEY_FILE, "rb") as f:
        return Fernet(f.read().strip())


# ---------- backup and restore ----------

def make_archive(db_path, photo_dir):
    """Zip a consistent copy of the database and the photos folder. Returns bytes."""
    buf = io.BytesIO()
    with tempfile.TemporaryDirectory() as tmp:
        snap = os.path.join(tmp, "timeclock.db")
        src = sqlite3.connect(db_path)
        dst = sqlite3.connect(snap)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(snap, "timeclock.db")
            if os.path.isdir(photo_dir):
                for root, _, files in os.walk(photo_dir):
                    for name in files:
                        full = os.path.join(root, name)
                        z.write(full, os.path.join("photos", os.path.relpath(full, photo_dir)))
    return buf.getvalue()


def check_database(path):
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        result = con.execute("PRAGMA integrity_check").fetchone()[0]
        tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' "
                                            "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        counts = {t: con.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tables}
    finally:
        con.close()
    return result, counts


def prune_local(days):
    cutoff = time.time() - days * 86400
    for name in os.listdir(LOCAL_DIR):
        p = os.path.join(LOCAL_DIR, name)
        if name.endswith(".zip.enc") and os.path.getmtime(p) < cutoff:
            os.remove(p)


def cmd_init(_args):
    from cryptography.fernet import Fernet
    os.makedirs(INSTANCE, exist_ok=True)
    if os.path.exists(KEY_FILE):
        print(f"Encryption key already exists: {KEY_FILE} (left unchanged)")
    else:
        with open(KEY_FILE, "wb") as f:
            f.write(Fernet.generate_key())
        print(f"Created encryption key: {KEY_FILE}")
        print("  Copy this key into a password manager now. Without it the backups cannot be restored.")
    if os.path.exists(SETTINGS_FILE):
        print(f"Settings file already exists: {SETTINGS_FILE} (left unchanged)")
    else:
        with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
            f.write(SETTINGS_TEMPLATE)
        print(f"Created settings file: {SETTINGS_FILE}  (fill in the R2 values)")


def cmd_backup(args):
    db_path = os.environ.get("TIMECLOCK_DB", os.path.join(INSTANCE, "timeclock.db"))
    if not os.path.exists(db_path):
        sys.exit(f"No database at {db_path}")
    fernet = load_fernet()
    r2 = None if args.local_only else R2(load_settings())  # fail on missing settings before any work
    data = fernet.encrypt(make_archive(db_path, os.path.join(os.path.dirname(db_path), "photos")))
    name = f"timeclock-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}.zip.enc"
    os.makedirs(LOCAL_DIR, exist_ok=True)
    local = os.path.join(LOCAL_DIR, name)
    with open(local, "wb") as f:
        f.write(data)
    print(f"Encrypted backup written: {local} ({len(data):,} bytes)")
    if r2:
        r2.put(PREFIX + name, data)
        print(f"Uploaded to R2: {r2.bucket}/{PREFIX}{name}")
    prune_local(KEEP_LOCAL_DAYS)


def cmd_list(_args):
    r2 = R2(load_settings())
    items = r2.list(PREFIX)
    for key, size, modified in items:
        print(f"{modified}  {size:>12,}  {key[len(PREFIX):]}")
    print(f"{len(items)} backup(s) in {r2.bucket}/{PREFIX}")


def cmd_restore(args):
    if os.path.exists(args.to) and os.listdir(args.to):
        sys.exit(f"{args.to} is not empty. Restore into a new folder, then stop the app and swap folders.")
    if os.path.isfile(args.name):
        with open(args.name, "rb") as f:
            data = f.read()
    else:
        data = R2(load_settings()).get(PREFIX + os.path.basename(args.name))
    from cryptography.fernet import InvalidToken
    try:
        archive = load_fernet().decrypt(data)
    except InvalidToken:
        sys.exit("Could not decrypt: wrong instance/backup.key, or the file is damaged.")
    os.makedirs(args.to, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        z.extractall(args.to)
    result, counts = check_database(os.path.join(args.to, "timeclock.db"))
    print(f"Restored into {args.to}")
    print(f"Database integrity check: {result}")
    for t, n in counts.items():
        print(f"  {t}: {n}")
    if result != "ok":
        sys.exit(1)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Encrypted off-site backups to Cloudflare R2.")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("init", help="create the encryption key and the settings file")
    b = sub.add_parser("backup", help="snapshot, encrypt and upload")
    b.add_argument("--local-only", action="store_true", help="write the encrypted backup but don't upload it")
    sub.add_parser("list", help="list backups in the bucket")
    r = sub.add_parser("restore", help="decrypt a backup into a new folder and check it")
    r.add_argument("name", help="a backup name from `list`, or a local .zip.enc file")
    r.add_argument("--to", required=True, help="an empty or new folder to restore into")
    args = ap.parse_args(argv)
    {"init": cmd_init, "backup": cmd_backup, "list": cmd_list, "restore": cmd_restore,
     None: cmd_backup}[args.cmd](args if args.cmd else ap.parse_args(["backup"]))


if __name__ == "__main__":
    main()
