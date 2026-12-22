import gzip
import os
import shutil
import sqlite3
import tarfile
import tempfile
import time
from datetime import datetime, timedelta
from io import BytesIO

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, TransactionTestCase, override_settings

from mysite import backup as site_backup


class BackupHelperTests(TestCase):
	def setUp(self):
		self.tmp = tempfile.mkdtemp()
		self.settings_cm = override_settings(BACKUP_DIR=self.tmp)
		self.settings_cm.enable()

	def tearDown(self):
		self.settings_cm.disable()
		shutil.rmtree(self.tmp, ignore_errors=True)

	def test_snapshot_writes_gzip_sqlite(self):
		path = site_backup.create_latest_snapshot()
		self.assertTrue(os.path.isfile(path))
		self.assertEqual(os.path.basename(path), 'latest.sqlite3.gz')
		raw = os.path.join(self.tmp, 'out.sqlite3')
		with gzip.open(path, 'rb') as gz, open(raw, 'wb') as out:
			out.write(gz.read())
		self.assertTrue(site_backup.is_sqlite_file(raw))
		self.assertTrue(site_backup.sqlite_integrity_ok(raw))

	def test_dump_warning_when_never_downloaded(self):
		overdue, last_dt, days = site_backup.dump_warning()
		self.assertTrue(overdue)
		self.assertIsNone(last_dt)
		self.assertIsNone(days)

	def test_dump_warning_stale_after_thirty_days(self):
		old = (datetime.now() - timedelta(days=31)).isoformat(timespec='seconds')
		site_backup.write_meta_key('last_download', old)
		overdue, last_dt, days = site_backup.dump_warning()
		self.assertTrue(overdue)
		self.assertIsNotNone(last_dt)
		self.assertGreaterEqual(days, 30)

	def test_dump_warning_ok_when_recent(self):
		site_backup.mark_last_download()
		overdue, last_dt, days = site_backup.dump_warning()
		self.assertFalse(overdue)
		self.assertIsNotNone(last_dt)
		self.assertEqual(days, 0)

	def test_materialize_gzip_sqlite(self):
		src = os.path.join(self.tmp, 'src.sqlite3')
		conn = sqlite3.connect(src)
		conn.execute('CREATE TABLE t (id INTEGER)')
		conn.commit()
		conn.close()
		buf = BytesIO()
		with gzip.open(buf, 'wb') as gz, open(src, 'rb') as fh:
			gz.write(fh.read())
		uploaded = SimpleUploadedFile('db.sqlite3.gz', buf.getvalue())
		dest = os.path.join(self.tmp, 'dest.sqlite3')
		site_backup.materialize_uploaded_sqlite(uploaded, dest)
		self.assertTrue(site_backup.is_sqlite_file(dest))
		self.assertTrue(site_backup.sqlite_integrity_ok(dest))

	def test_materialize_tar_gz_sqlite(self):
		src = os.path.join(self.tmp, 'inner.sqlite3')
		conn = sqlite3.connect(src)
		conn.execute('CREATE TABLE t (id INTEGER)')
		conn.commit()
		conn.close()
		tar_path = os.path.join(self.tmp, 'old.tar.gz')
		with tarfile.open(tar_path, 'w:gz') as tar:
			tar.add(src, arcname='db.sqlite3')
		with open(tar_path, 'rb') as fh:
			uploaded = SimpleUploadedFile('sqlite_old.tar.gz', fh.read())
		dest = os.path.join(self.tmp, 'from-tar.sqlite3')
		site_backup.materialize_uploaded_sqlite(uploaded, dest)
		self.assertTrue(site_backup.is_sqlite_file(dest))

	def test_ops_lock_blocks_second_acquire(self):
		site_backup.acquire_ops_lock('backup')
		with self.assertRaises(site_backup.BackupLocked):
			site_backup.acquire_ops_lock('synch')
		site_backup.release_ops_lock()
		site_backup.acquire_ops_lock('synch')
		site_backup.release_ops_lock()

	def test_reconcile_clears_running_without_lock(self):
		site_backup.write_synch_status('running')
		self.assertEqual(site_backup.reconcile_synch_state(), 'failed')
		self.assertEqual(site_backup.read_synch_status(), 'failed')

	def test_reconcile_keeps_running_with_live_pid(self):
		site_backup.acquire_ops_lock('synch')
		site_backup.write_synch_status('running', pid=os.getpid())
		self.assertEqual(site_backup.reconcile_synch_state(), 'running')
		self.assertEqual(site_backup.read_synch_status(), 'running')

	def test_reconcile_clears_running_with_dead_pid(self):
		site_backup.acquire_ops_lock('synch')
		site_backup.write_synch_status('running', pid=999999999)
		self.assertEqual(site_backup.reconcile_synch_state(), 'failed')
		self.assertFalse(os.path.exists(site_backup.ops_lock_path()))

	def test_reconcile_clears_stale_running_without_pid(self):
		site_backup.acquire_ops_lock('synch')
		site_backup.write_synch_status('running')
		old = time.time() - 120
		os.utime(site_backup.ops_lock_path(), (old, old))
		self.assertEqual(site_backup.reconcile_synch_state(), 'failed')
		self.assertFalse(os.path.exists(site_backup.ops_lock_path()))

	def test_reset_synch_log_replaces_old_output(self):
		path = site_backup.synch_log_path()
		with open(path, 'w', encoding='utf-8') as fh:
			fh.write('old run output\n' * 20)
		site_backup.reset_synch_log()
		text = site_backup.read_synch_log_tail()
		self.assertNotIn('old run output', text)
		self.assertIn('--- synch ', text)


class BackupViewTests(TransactionTestCase):
	def setUp(self):
		self.tmp = tempfile.mkdtemp()
		self.settings_cm = override_settings(BACKUP_DIR=self.tmp)
		self.settings_cm.enable()
		self.client = Client(HTTP_HOST='localhost', HTTP_USER_AGENT='Mozilla/5.0')
		self.superuser = User.objects.create_superuser('admin', 'a@b.c', 'secret')
		self.user = User.objects.create_user('bob', 'b@b.c', 'secret')

	def tearDown(self):
		self.settings_cm.disable()
		shutil.rmtree(self.tmp, ignore_errors=True)

	def test_download_requires_login(self):
		response = self.client.get('/profiles/backup/download/')
		self.assertEqual(response.status_code, 302)

	def test_download_requires_superuser(self):
		self.client.force_login(self.user)
		response = self.client.get('/profiles/backup/download/')
		self.assertEqual(response.status_code, 403)

	def test_superuser_can_download_gzip(self):
		self.client.force_login(self.superuser)
		response = self.client.get('/profiles/backup/download/')
		self.assertEqual(response.status_code, 200)
		self.assertEqual(response['Content-Type'], 'application/gzip')
		disposition = response['Content-Disposition']
		self.assertIn('attachment', disposition)
		self.assertRegex(
			disposition,
			r'andynor-sqlite-\d{4}-\d{2}-\d{2}_\d{2}_\d{2}_\d{2}\.sqlite3\.gz',
		)
		payload = b''.join(response.streaming_content)
		self.assertTrue(payload.startswith(b'\x1f\x8b'))
		overdue, last_dt, _days = site_backup.dump_warning()
		self.assertFalse(overdue)
		self.assertIsNotNone(last_dt)
		self.assertTrue(os.path.isfile(os.path.join(self.tmp, 'latest.sqlite3.gz')))

	def test_profiles_shows_dump_warning_for_superuser(self):
		self.client.force_login(self.superuser)
		response = self.client.get('/profiles/')
		self.assertEqual(response.status_code, 200)
		self.assertContains(response, 'Ingen databasenedlasting er registrert')
		self.assertContains(response, 'Last ned database')
		self.assertNotContains(response, 'Oppdater og last ned')

	def test_upload_rejected_without_confirm(self):
		self.client.force_login(self.superuser)
		src = os.path.join(self.tmp, 'up.sqlite3')
		conn = sqlite3.connect(src)
		conn.execute('CREATE TABLE t (id INTEGER)')
		conn.commit()
		conn.close()
		with open(src, 'rb') as fh:
			uploaded = SimpleUploadedFile('up.sqlite3', fh.read())
		response = self.client.post('/profiles/backup/upload/', {
			'database': uploaded,
			'confirm': 'nei',
		})
		self.assertEqual(response.status_code, 302)
		self.assertEqual(response['Location'], '/profiles/backup/')

	def test_synch_rejected_in_dev(self):
		self.client.force_login(self.superuser)
		response = self.client.post('/profiles/backup/synch/', {'confirm': 'synch'})
		self.assertEqual(response.status_code, 302)
		self.assertEqual(response['Location'], '/profiles/backup/')

	def test_profiles_hides_upload_and_synch(self):
		self.client.force_login(self.superuser)
		response = self.client.get('/profiles/')
		self.assertEqual(response.status_code, 200)
		self.assertContains(response, 'Last ned database')
		self.assertContains(response, 'Opplasting og synch')
		self.assertNotContains(response, 'Last opp database (sqlite eller gz)')
		self.assertNotContains(response, 'Kjør synch')

	def test_backup_ops_requires_login(self):
		response = self.client.get('/profiles/backup/')
		self.assertEqual(response.status_code, 302)

	def test_backup_ops_requires_superuser(self):
		self.client.force_login(self.user)
		response = self.client.get('/profiles/backup/')
		self.assertEqual(response.status_code, 403)

	def test_backup_ops_unsticks_dead_synch_status(self):
		self.client.force_login(self.superuser)
		site_backup.write_synch_status('running')
		with override_settings(THIS_ENVIRONMENT='DO_PROD'):
			response = self.client.get('/profiles/backup/')
		self.assertEqual(response.status_code, 200)
		self.assertContains(response, 'Last opp database (sqlite eller gz)')
		self.assertContains(response, '>Kjør synch</button>')
		self.assertNotContains(response, '>Synch kjører</button>')
		self.assertEqual(site_backup.read_synch_status(), 'failed')

	def test_synch_status_json_requires_superuser(self):
		self.client.force_login(self.user)
		response = self.client.get('/profiles/backup/synch/status/')
		self.assertEqual(response.status_code, 403)

	def test_synch_status_json_returns_current_log(self):
		self.client.force_login(self.superuser)
		site_backup.reset_synch_log()
		with open(site_backup.synch_log_path(), 'a', encoding='utf-8') as fh:
			fh.write('hello synch\n')
		response = self.client.get('/profiles/backup/synch/status/')
		self.assertEqual(response.status_code, 200)
		data = response.json()
		self.assertIn('hello synch', data['log'])
		self.assertIn('status', data)
		self.assertFalse(data['running'])
