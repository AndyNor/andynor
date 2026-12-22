#!/bin/sh
# Safe to source, for example: . ./synch.sh
# The deploy runs in a child process so "exit" cannot close the SSH session,
# and "git reset --hard" cannot rewrite the script that is currently running.

# gunicorn.service PATH is only the venv; git, mktemp and sudo live in /usr/bin.
PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin${PATH:+:$PATH}"
export PATH

if [ "${SYNCH_INNER:-}" != "1" ]; then
	SYNCH_SOURCED=0
	_synch_src=$0
	if [ -n "${BASH_VERSION:-}" ]; then
		eval '_synch_src=${BASH_SOURCE[0]}'
		if [ "$_synch_src" != "$0" ]; then
			SYNCH_SOURCED=1
		fi
	fi

	_synch_abort_outer() {
		echo "$1"
		if [ -n "${SYNCH_STATUS_FILE:-}" ]; then
			printf '%s\n' failed > "$SYNCH_STATUS_FILE"
		fi
		if [ -n "${SYNCH_LOCK_FILE:-}" ]; then
			rm -f -- "$SYNCH_LOCK_FILE"
		fi
		if [ "$SYNCH_SOURCED" = "1" ]; then
			return 1
		fi
		exit 1
	}

	_synch_tmp=$(mktemp /tmp/andynor-synch.XXXXXX) || {
		_synch_abort_outer "ERROR: Could not create temp file for synch.sh" || return 1
	}
	if ! cp "$_synch_src" "$_synch_tmp"; then
		rm -f "$_synch_tmp"
		_synch_abort_outer "ERROR: Could not copy synch.sh to temp file" || return 1
	fi

	SYNCH_INNER=1 /bin/sh "$_synch_tmp" "$@"
	_synch_status=$?
	rm -f "$_synch_tmp"
	unset SYNCH_INNER
	if [ "$SYNCH_SOURCED" = "1" ]; then
		unset SYNCH_SOURCED
		return "$_synch_status"
	fi
	exit "$_synch_status"
fi

write_synch_status() {
	_status_file="${SYNCH_STATUS_FILE:-/home/django/django_project/andynor/backup/synch.status}"
	printf '%s\n' "$1" > "$_status_file"
}

remove_synch_lock() {
	if [ -n "${SYNCH_LOCK_FILE:-}" ]; then
		rm -f -- "$SYNCH_LOCK_FILE"
		return
	fi
	_lock_file="/home/django/django_project/andynor/backup/ops.lock"
	if [ -f "$_lock_file" ] && grep -q '^synch ' "$_lock_file" 2>/dev/null; then
		rm -f -- "$_lock_file"
	fi
}

write_synch_status running
trap 'st=$?; remove_synch_lock; if [ "$st" -eq 0 ]; then write_synch_status ok; else write_synch_status failed; fi' EXIT

# 1. Navigate to project root
cd /home/django/django_project/andynor || exit 1

# 2. Pull latest code
git fetch || exit 1
git reset --hard origin/master || exit 1

# 3. Use the Python 3.14 virtual environment path for all commands
VENV_PYTHON="/home/django/django_project/python3.14-env/bin/python"

# Upgrade pip quietly
$VENV_PYTHON -m pip install -q --upgrade pip

echo "--- Installing Requirements ---"
# Write pip output to a log this user can create. /tmp/pip_error.log may already
# exist and be owned by another user, which makes the redirect fail.
PIP_LOG=$(mktemp /tmp/andynor-pip.XXXXXX) || exit 1
if ! $VENV_PYTHON -m pip install -r requirements.txt > "$PIP_LOG" 2>&1; then
	echo "ERROR: Pip installation failed!"
	cat "$PIP_LOG"
	rm -f "$PIP_LOG"
	exit 1
else
	echo "SUCCESS: Requirements updated (hidden output)."
fi
rm -f "$PIP_LOG"

# Run Django commands using the venv python
$VENV_PYTHON manage.py makemigrations
$VENV_PYTHON manage.py migrate
$VENV_PYTHON manage.py collectstatic --noinput

# 4. Restart services with status feedback
echo "--- Restarting Gunicorn ---"
sudo systemctl restart gunicorn
if [ $? -eq 0 ]; then
	echo "SUCCESS: Gunicorn restarted."
	# Show the active status line specifically
	sudo systemctl status gunicorn | grep "Active:"
else
	echo "ERROR: Gunicorn failed to restart!"
fi

echo "--- Restarting Nginx ---"
sudo systemctl restart nginx
if [ $? -eq 0 ]; then
	echo "SUCCESS: Nginx restarted."
	sudo systemctl status nginx | grep "Active:"
else
	echo "ERROR: Nginx failed to restart!"
fi

# 5. Ensure scripts remain executable
chmod +x synch.sh
chmod +x gitonly.sh
chmod +x restart.sh
chmod +x backup.sh
chmod +x start.sh

echo "--- DEPLOYMENT COMPLETE ---"
