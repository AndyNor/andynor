# andynor

Django site for [andynor.net](https://andynor.net).

The Windows machine is the test environment. Production runs on a DigitalOcean droplet. Secrets stay out of git.

## Environments

| | Test (Windows) | Production |
| --- | --- | --- |
| Role | Local development | Live site |
| Address | `http://localhost:8001` | `https://andynor.net` |
| `THIS_ENV` | `DEV` | `DO_PROD` |
| Python | 3.15 | 3.14 |
| Database | `db.sqlite3` | SQLite in the project folder |
| Media | `media/` | `media/` |
| Collected static | `static/` | `static/` |

Django 5.2 in `requirements.txt` supports Python 3.14. Production uses 3.14. The Windows test venv is 3.15.

Local helpers live in `dev_windows/`. Production is served by nginx and gunicorn.

## Production

Checked on the live host on 21 December 2026.

### Stack

- Ubuntu LTS on DigitalOcean
- App user: `django`
- Project: `/home/django/django_project/andynor`
- Virtualenv: `/home/django/django_project/python3.14-env`
- nginx terminates TLS and proxies to gunicorn on a Unix socket
- Let’s Encrypt certificate for `andynor.net`, renewed by Certbot

Git remote: `https://github.com/AndyNor/andynor.git`, branch `master`.

### Layout

```text
/home/django/gunicorn.socket
/home/django/django_project/python3.14-env/
/home/django/django_project/andynor/          git checkout
/home/django/django_project/andynor/media/    uploads
/home/django/django_project/andynor/static/   collectstatic output
```

`/home/django/start.sh` links to the project `start.sh`. Activate the venv with `source ~/start.sh`.

Files that stay on the server and are gitignored:

- `this_env.py` (`THIS_ENV = 'DO_PROD'`)
- `secrets_prod.py`
- `db.sqlite3`
- `media/`
- `static/`

Copy `this_env.example.py` to `this_env.py` and point it at the matching secrets module. Never commit those files.

### Request path

```text
browser -> nginx :80/:443 -> gunicorn -> Django
```

nginx serves `/media/` and `/static/` from the project folders and proxies everything else. HTTP for `andynor.net` redirects to HTTPS.

Access logs are written by nginx. Django 500 traces go to `django_error.log`. Gunicorn output goes to `gunicorn_error.log`.

### Deploy

```bash
cd ~/django_project/andynor
. ./gitonly.sh    # git only
. ./synch.sh      # git, pip, migrate, collectstatic, restart gunicorn
. ./restart.sh    # restart gunicorn and nginx
```

`synch.sh` and `gitonly.sh` are safe to source. They run the real work in a child process so `exit` does not close the SSH session.

On Windows, git does not store the executable bit. After a pull, the scripts set `chmod +x` again.

### Backup

Nightly `backup.sh` writes a crash-safe SQLite snapshot (`sqlite3 .backup`, then gzip) to `backup/latest.sqlite3.gz` and a dated `backup/sqlite_YYYY-MM-DD_HH_MM_SS.sqlite3.gz`. Retention is every day for 30 days, then one file per month.

Superuser ops live on `/profiles/`:

- Download a fresh compressed snapshot of the live database. The file is named `andynor-sqlite-YYYY-MM-DD_HH_MM_SS.sqlite3.gz`. A warning appears if no download is recorded, or if the last one is older than 30 days. That timestamp is stored in `backup/meta.json` (not in SQLite), so replacing the database does not erase it.
- Upload a `.sqlite3`, `.gz`, or old `sqlite_*.tar.gz`. The live file is snapshotted to `backup/replaced_TIMESTAMP.sqlite3.gz`, then swapped in and gunicorn is restarted. You must type `erstatt` and log in again (sessions live in the database).
- “Kjør synch” starts `synch.sh` in the background (production only). Type `synch` to confirm. Reload `/profiles/` for the log tail.

`backup/` is not served by nginx. Do not alias it under `/media/`.

Optional sudoers extra if a live swap needs a hard stop (today restart is enough):

```text
django ALL=(ALL) NOPASSWD: /usr/bin/systemctl stop gunicorn, /usr/bin/systemctl start gunicorn
```

## Repo config files

| File | Live path |
| --- | --- |
| `nginx_default` | nginx site for `andynor.net` |
| `gunicorn.service` | systemd unit for gunicorn |
| `gunicorn-umask.conf` | systemd drop-in for gunicorn |
| `settings.py` | used in place |
| `this_env.example.py` | template for gitignored `this_env.py` |
| `synch.sh`, `gitonly.sh`, `restart.sh`, `start.sh`, `backup.sh` | used in place |

## Local test notes

- Start: `dev_windows\local_server.bat` (`localhost:8001`)
- `ALLOWED_HOSTS` for DEV is `localhost` only
- Media and collected static use the same folder names as production: `media/` and `static/`
- Git hooks in `.githooks/` block commits and pushes of files larger than 10 MB. Enable once per clone: `git config core.hooksPath .githooks`
