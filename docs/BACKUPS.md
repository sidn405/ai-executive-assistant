# Backups

Two kinds, for two kinds of trouble.

| | Railway's own | The second copy |
|---|---|---|
| Kept | Beside the database: daily for 6 days, weekly for 27, monthly for 89 ([documentation](https://docs.railway.com/volumes/backups)) | At Cloudflare R2, nightly, for 35 days |
| For | Most trouble: a bad change, deleted records | Railway's account, project or volume is lost. Wiping the volume deletes Railway's backups too |
| Bringing one back | A few clicks | The steps below, with the owner's key |

The second copy is encrypted on the server with [age](https://github.com/FiloSottile/age) before it is sent, to a public key. **Only the owner
has the secret key. If it is lost, these copies can't be opened by anyone.** At most a day's changes are lost with either kind.

## What isn't in a backup

The hosting settings. Keep these in the password manager as well, because a restored database is of limited use without them:

- `CALENDAR_CREDENTIALS_KEY`. Without it every calendar and QuickBooks company must be connected again
- `PLATFORM_ADMIN_CODE_KEY`

Other keys can be made again at each provider. Redis holds only sign-in limits and other short-lived counts.

## Turning on Railway's backups

In Railway, open the **Postgres** service, then **Backups**, and switch on the daily, weekly and monthly schedules.

## Turning on the second copy

**1. The key.** On the Mac, in a terminal:

```bash
age-keygen -pq=false -o ~/Desktop/backup-key.txt
```

It prints a public key starting `age1`, which isn't secret. Newer versions of age make a longer kind unless told not to, which the server can't use yet.
Copy everything in the file into the password manager and one other safe place, then delete the file and empty the Trash. Never put it in chat, email or Railway.

**2. The storage.** At Cloudflare, turn on **R2** (it asks for a card; the first 10 GB are free). Create a bucket, then in its settings:

- **Bucket lock rule:** every object, 30 days. Copies can't be changed or deleted before that
- **Object lifecycle rule:** delete objects after 35 days
- Leave public access off

Then make an R2 API token with **Object Read & Write**, for this bucket only: on the R2 **Overview** page, **Account Details**, **API Tokens**, **Manage**. Cloudflare's general API token pages make a different kind.
With **Object Read only** the backup fails with `HTTP 403`. That kind can't change the rules above, so the server can't undo them. Someone signed in to the Cloudflare account can: protect it with two-step sign-in.

**3. The login.** On Railway's **release** service set `VEA_BACKUP_PASSWORD` to the output of `openssl rand -hex 24`, and let it deploy. It makes `vea_backup`, a login that
can read everything and change nothing. The app never has it.

**4. The service.** In Railway add a service called `backup` from the same repository. Start command `python -m backups`, schedule `0 8 * * *` (8:00 UTC), restart policy **Never**, no public address. Its settings:

| Variable | Value |
|---|---|
| `BACKUP_DATABASE_URL` | `postgresql://vea_backup:<the password>@<private host>:5432/vea` |
| `BACKUP_PUBLIC_KEY` | the key starting `age1`. Not Cloudflare's "token value", which isn't used |
| `BACKUP_STORAGE_URL` | `https://<account id>.r2.cloudflarestorage.com`, without the bucket's name |
| `BACKUP_BUCKET` | the bucket's name |
| `BACKUP_ACCESS_KEY_ID`, `BACKUP_SECRET_ACCESS_KEY` | from the token |

**5. Check it.** Run it once by hand (`railway cron run`). Its log ends with a line like `Backup 2026-12-28T08-00-07Z saved: 60 tables, 900,000 bytes, 4 s.`, and the
bucket has a folder of that name with two files. A folder without `contents.json.age` is incomplete.

With `SENTRY_DSN` set on this service too, the operator is emailed when a backup fails or doesn't run ([ALERTS.md](ALERTS.md)). Without it nobody is told: look in the bucket now and then.

## Bringing back one of Railway's

In **Postgres**, **Backups**, choose the date. **Restore into new service** makes a separate copy to look at first; **Restore** replaces the present one, and keeps its volume unmounted.
Before the app uses it, read "Before the app starts on it" below.

## Bringing back the second copy

1. In the bucket, open the newest folder with two files. Download both into an empty folder on the Mac, and put the key back in a file.
2. From `backend/`:

   ```bash
   uv run python -m backups.restore ~/Downloads/backup --key ~/Desktop/backup-key.txt
   ```

   It makes a new database, `vea_restored`, on the Mac. It then compares every table with what it held when the backup was made, and ends with `the same as when it was made`, the number of rows and the time taken.
   It never writes to a database that exists. With a wrong key or a damaged file it makes nothing, or says the result is incomplete.
3. To restore to a server instead, first run the `release` service against the new PostgreSQL, which makes the logins. Rename the empty `vea` it made, set `RESTORE_SERVER_URL` in the terminal to the
   server's administrator address, and add `--name vea`.
4. Delete the downloaded files, the key file and any practice copy (`dropdb vea_restored`). They hold customers' details.

### Before the app starts on it

A backup remembers jobs that were waiting then, and some have been done since. The restore lists them by kind. Starting the app does them, **perhaps for a second time**, and that includes emails.

1. Set `WORKER_IN_API=false` on `app` before it uses the restored database. If `worker` is a service of its own, stop that instead.
2. Look through the waiting jobs. Mark those already done as `done`.
3. Compare subscriptions and payments with Stripe, whose record counts. The hourly check brings ours up to date once the worker runs.
4. Anyone erased, unsubscribed or who withdrew consent since the backup is back as before. Repeat those changes before sending anything. A business that was being deleted is erased by itself once its date has passed; one erased since the backup is back **with the earlier date**, so the first hourly sweep erases it again. One that was open in the backup and deleted since must be deleted again by hand: the log line `business_erased` has its id.
5. Set `WORKER_IN_API=true`, or start `worker` again.

## Restores that have been tried

At least once every three months, and after any change to how backups are made. Every run of the tests also makes and restores one with made-up records.

| Date | Which | Size | Time | Result |
|---|---|---|---|---|
| 28 December 2026 | The second copy, from the live site, on the owner's Mac | 748,811 bytes, 71 tables, 1,084 rows | 1 s, after the download | Every table the same as when it was made. Tenant security rules present. The practice copy was deleted |
