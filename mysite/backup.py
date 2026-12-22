import gzip
import json
import os
import shutil
import sqlite3
import tarfile
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime

from django.conf import settings
from django.db import connections

SQLITE_HEADER = b'SQLite format 3\x00'
META_KEYS = ('last_download', 'last_upload', 'last_synch')
DUMP_STALE_DAYS = 30
LOCK_STALE_SECONDS = 2 * 60 * 60
# Leftover "running" without a recorded pid (crash before Popen pid was stored).
SYNCH_START_GRACE_SECONDS = 60
OPS_LOCK_NAME = 'ops.lock'
LATEST_NAME = 'latest.sqlite3.gz'
META_NAME = 'meta.json'
SYNCH_STATUS_NAME = 'synch.status'
SYNCH_LOG_NAME = 'synch.log'


class BackupError(Exception):
	pass


class BackupLocked(BackupError):
	pass


def project_root():
	return settings.PROJECT_ROOT


def backup_dir():
	path = settings.BACKUP_DIR
	os.makedirs(path, mode=0o700, exist_ok=True)
	try:
		os.chmod(path, 0o700)
	except OSError:
		pass
	return path


def live_db_path():
	return settings.DATABASES['default']['NAME']


def live_db_is_file():
	name = live_db_path()
	return bool(name) and name != ':memory:' and os.path.isfile(name)


def latest_gz_path():
	return os.path.join(backup_dir(), LATEST_NAME)


def meta_path():
	return os.path.join(backup_dir(), META_NAME)


def ops_lock_path():
	return os.path.join(backup_dir(), OPS_LOCK_NAME)


def synch_status_path():
	return os.path.join(backup_dir(), SYNCH_STATUS_NAME)


def synch_log_path():
	return os.path.join(backup_dir(), SYNCH_LOG_NAME)


def now_iso():
	return datetime.now().isoformat(timespec='seconds')


def parse_iso(value):
	if not value:
		return None
	try:
		return datetime.fromisoformat(value)
	except (TypeError, ValueError):
		return None


def read_meta():
	data = {key: None for key in META_KEYS}
	path = meta_path()
	try:
		with open(path, encoding='utf-8') as fh:
			loaded = json.load(fh)
		if isinstance(loaded, dict):
			for key in META_KEYS:
				if key in loaded:
					data[key] = loaded[key]
	except (OSError, ValueError):
		pass
	return data


def write_meta_key(key, value):
	if key not in META_KEYS:
		raise BackupError('Unknown meta key')
	data = read_meta()
	data[key] = value
	path = meta_path()
	tmp = path + '.tmp'
	with open(tmp, 'w', encoding='utf-8') as fh:
		json.dump(data, fh, indent=2)
		fh.write('\n')
	os.replace(tmp, path)


def mark_last_download():
	write_meta_key('last_download', now_iso())


def mark_last_upload():
	write_meta_key('last_upload', now_iso())


def mark_last_synch():
	write_meta_key('last_synch', now_iso())


def dump_warning(now=None):
	"""Return (overdue, last_dt, days) for the profiles reminder."""
	now = now or datetime.now()
	last_dt = parse_iso(read_meta().get('last_download'))
	if last_dt is None:
		return True, None, None
	days = (now.date() - last_dt.date()).days
	return days >= DUMP_STALE_DAYS, last_dt, days


def _gzip_file(src, dest_gz):
	tmp = dest_gz + '.tmp'
	with open(src, 'rb') as f_in, gzip.open(tmp, 'wb', compresslevel=6) as f_out:
		shutil.copyfileobj(f_in, f_out)
	os.replace(tmp, dest_gz)


def snapshot_sqlite_to_path(dest_sqlite):
	from django.db import connection
	connection.ensure_connection()
	if connection.vendor != 'sqlite':
		raise BackupError('Only SQLite is supported')
	parent = os.path.dirname(dest_sqlite)
	if parent:
		os.makedirs(parent, exist_ok=True)
	dst = sqlite3.connect(dest_sqlite)
	try:
		# Use the request connection so sqlite3_backup is not blocked by
		# this request's open transaction (middleware writes, TestCase).
		connection.connection.backup(dst)
		dst.commit()
	finally:
		dst.close()


def create_latest_snapshot():
	"""Write backup/latest.sqlite3.gz from a consistent SQLite snapshot."""
	fd, tmp_sqlite = tempfile.mkstemp(suffix='.sqlite3', dir=backup_dir())
	os.close(fd)
	try:
		snapshot_sqlite_to_path(tmp_sqlite)
		if not is_sqlite_file(tmp_sqlite):
			raise BackupError('Snapshot was not a valid SQLite file')
		_gzip_file(tmp_sqlite, latest_gz_path())
	finally:
		try:
			os.remove(tmp_sqlite)
		except OSError:
			pass
	return latest_gz_path()


def is_sqlite_file(path):
	try:
		with open(path, 'rb') as fh:
			return fh.read(16) == SQLITE_HEADER
	except OSError:
		return False


def sqlite_integrity_ok(path):
	conn = sqlite3.connect(path)
	try:
		row = conn.execute('PRAGMA integrity_check').fetchone()
		return bool(row) and row[0] == 'ok'
	finally:
		conn.close()


def _write_upload_to_path(uploaded_file, dest):
	uploaded_file.seek(0)
	with open(dest, 'wb') as out:
		for chunk in uploaded_file.chunks():
			out.write(chunk)


def _extract_sqlite_from_tar(tar_path, dest_sqlite):
	with tarfile.open(tar_path, 'r:*') as tar:
		candidates = [m for m in tar.getmembers() if m.isfile() and m.size > 0]
		if not candidates:
			raise BackupError('Tar-arkivet inneholder ingen filer')
		candidates.sort(key=lambda m: m.size, reverse=True)
		member = candidates[0]
		extracted = tar.extractfile(member)
		if extracted is None:
			raise BackupError('Klarte ikke å hente fil ut av tar-arkivet')
		with extracted, open(dest_sqlite, 'wb') as out:
			shutil.copyfileobj(extracted, out)


def materialize_uploaded_sqlite(uploaded_file, dest_sqlite):
	"""Accept raw sqlite, gzip(sqlite), or tar.gz (old backup.sh)."""
	fd, raw_path = tempfile.mkstemp(prefix='upload-', dir=backup_dir())
	os.close(fd)
	decompressed = None
	try:
		_write_upload_to_path(uploaded_file, raw_path)
		with open(raw_path, 'rb') as fh:
			magic = fh.read(2)
		work_path = raw_path
		if magic == b'\x1f\x8b':
			fd2, decompressed = tempfile.mkstemp(prefix='upload-dec-', dir=backup_dir())
			os.close(fd2)
			with gzip.open(raw_path, 'rb') as gz, open(decompressed, 'wb') as out:
				shutil.copyfileobj(gz, out)
			work_path = decompressed
		if is_sqlite_file(work_path):
			if work_path != dest_sqlite:
				os.replace(work_path, dest_sqlite)
			if work_path == decompressed:
				decompressed = None
			if work_path == raw_path:
				raw_path = None
			return dest_sqlite
		if tarfile.is_tarfile(work_path):
			_extract_sqlite_from_tar(work_path, dest_sqlite)
			if not is_sqlite_file(dest_sqlite):
				raise BackupError('Tar-arkivet inneholdt ikke en SQLite-database')
			return dest_sqlite
		raise BackupError('Filen er ikke en SQLite-database (eller gz/tar.gz av en)')
	finally:
		for path in (raw_path, decompressed):
			if path and path != dest_sqlite:
				try:
					os.remove(path)
				except OSError:
					pass


def _lock_is_stale(path):
	try:
		age = time.time() - os.path.getmtime(path)
	except OSError:
		return True
	return age > LOCK_STALE_SECONDS


def acquire_ops_lock(purpose):
	path = ops_lock_path()
	if os.path.exists(path) and _lock_is_stale(path):
		try:
			os.remove(path)
		except OSError:
			pass
	flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
	try:
		fd = os.open(path, flags, 0o600)
	except FileExistsError:
		raise BackupLocked('En annen backup- eller synch-operasjon kjører allerede.')
	try:
		payload = '%s %s\n' % (purpose, now_iso())
		os.write(fd, payload.encode('utf-8'))
	finally:
		os.close(fd)
	return path


def release_ops_lock():
	try:
		os.remove(ops_lock_path())
	except OSError:
		pass


@contextmanager
def ops_lock(purpose, release=True):
	acquire_ops_lock(purpose)
	try:
		yield
	finally:
		if release:
			release_ops_lock()


def read_synch_status_raw():
	path = synch_status_path()
	try:
		with open(path, encoding='utf-8') as fh:
			text = fh.read().strip()
	except OSError:
		return ''
	if not text:
		return ''
	return text.splitlines()[0]


def parse_synch_status(raw=None):
	raw = read_synch_status_raw() if raw is None else raw
	if not raw:
		return '', None
	parts = raw.split()
	status = parts[0]
	pid = None
	if len(parts) > 1:
		try:
			pid = int(parts[1])
		except ValueError:
			pid = None
	return status, pid


def read_synch_status():
	status, _pid = parse_synch_status()
	return status


def write_synch_status(status, pid=None):
	path = synch_status_path()
	tmp = path + '.tmp'
	line = '%s %s' % (status, pid) if pid is not None else status
	with open(tmp, 'w', encoding='utf-8') as fh:
		fh.write(line + '\n')
	os.replace(tmp, path)


def process_is_alive(pid):
	try:
		pid = int(pid)
	except (TypeError, ValueError):
		return False
	if pid <= 0:
		return False
	if os.name == 'nt':
		import ctypes
		kernel32 = ctypes.windll.kernel32
		handle = kernel32.OpenProcess(0x1000, False, pid)
		if not handle:
			handle = kernel32.OpenProcess(0x00100000, False, pid)
		if handle:
			kernel32.CloseHandle(handle)
			return True
		return False
	try:
		os.kill(pid, 0)
	except OSError:
		return False
	return True


def synch_process_is_running():
	status, pid = parse_synch_status()
	if status != 'running':
		return False
	if pid is not None:
		return process_is_alive(pid)
	path = ops_lock_path()
	if not os.path.isfile(path) or _lock_is_stale(path):
		return False
	try:
		age = time.time() - os.path.getmtime(path)
	except OSError:
		return False
	return age < SYNCH_START_GRACE_SECONDS


def reconcile_synch_state():
	"""Clear leftover running status when the synch process is gone."""
	status, _pid = parse_synch_status()
	if status != 'running':
		return status
	if synch_process_is_running():
		return 'running'
	release_ops_lock()
	write_synch_status('failed')
	return 'failed'


def read_synch_log_tail(max_lines=200):
	path = synch_log_path()
	try:
		with open(path, encoding='utf-8', errors='replace') as fh:
			lines = fh.read().splitlines()
	except OSError:
		return ''
	return '\n'.join(lines[-max_lines:])


def reset_synch_log():
	"""Replace synch.log so a new run does not keep previous output."""
	path = synch_log_path()
	header = '--- synch %s ---\n' % now_iso()
	with open(path, 'w', encoding='utf-8') as fh:
		fh.write(header)
	return path


def wal_checkpoint():
	from django.db import connection
	connection.ensure_connection()
	if connection.vendor != 'sqlite':
		raise BackupError('Only SQLite is supported')
	connection.connection.execute('PRAGMA wal_checkpoint(TRUNCATE)')


def archive_live_database():
	stamp = datetime.now().strftime('%Y-%m-%d_%H_%M_%S')
	raw_path = os.path.join(backup_dir(), 'replaced_%s.sqlite3' % stamp)
	gz_path = raw_path + '.gz'
	snapshot_sqlite_to_path(raw_path)
	_gzip_file(raw_path, gz_path)
	try:
		os.remove(raw_path)
	except OSError:
		pass
	return gz_path


def install_live_database(new_sqlite_path):
	if not live_db_is_file():
		raise BackupError('Live-databasen er ikke en fil som kan byttes ut.')
	live = os.path.abspath(live_db_path())
	wal_checkpoint()
	archived = archive_live_database()
	connections.close_all()
	os.replace(new_sqlite_path, live)
	for extra in (live + '-wal', live + '-shm'):
		try:
			os.remove(extra)
		except OSError:
			pass
	connections.close_all()
	return archived


def restart_gunicorn():
	if getattr(settings, 'THIS_ENVIRONMENT', None) != 'DO_PROD':
		return
	import subprocess
	subprocess.Popen(
		['sudo', 'systemctl', 'restart', 'gunicorn'],
		start_new_session=True,
		stdout=subprocess.DEVNULL,
		stderr=subprocess.DEVNULL,
	)


def start_synch():
	if getattr(settings, 'THIS_ENVIRONMENT', None) != 'DO_PROD':
		raise BackupError('Synch kan bare kjøres i produksjon.')
	import subprocess
	script = os.path.join(project_root(), 'synch.sh')
	if not os.path.isfile(script):
		raise BackupError('Fant ikke synch.sh')
	reconcile_synch_state()
	lock = acquire_ops_lock('synch')
	write_synch_status('running')
	log_path = reset_synch_log()
	env = os.environ.copy()
	extra_path = '/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin'
	old_path = env.get('PATH', '')
	env['PATH'] = extra_path + (':' + old_path if old_path else '')
	env['SYNCH_STATUS_FILE'] = synch_status_path()
	env['SYNCH_LOCK_FILE'] = lock
	try:
		log_fh = open(log_path, 'ab')
		try:
			log_fh.flush()
			proc = subprocess.Popen(
				['/bin/sh', script],
				cwd=project_root(),
				stdout=log_fh,
				stderr=subprocess.STDOUT,
				start_new_session=True,
				env=env,
			)
		finally:
			log_fh.close()
	except Exception:
		release_ops_lock()
		write_synch_status('failed')
		raise
	write_synch_status('running', pid=proc.pid)
	mark_last_synch()
