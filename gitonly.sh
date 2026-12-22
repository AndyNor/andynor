#!/bin/sh
# Update the project from git only. No pip, migrate, collectstatic or service restart.
# Safe to source, for example: . ./gitonly.sh
# The update runs in a child process so "exit" cannot close the SSH session,
# and "git reset --hard" cannot rewrite the script that is currently running.

PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin${PATH:+:$PATH}"
export PATH

if [ "${GITONLY_INNER:-}" != "1" ]; then
	GITONLY_SOURCED=0
	_gitonly_src=$0
	if [ -n "${BASH_VERSION:-}" ]; then
		eval '_gitonly_src=${BASH_SOURCE[0]}'
		if [ "$_gitonly_src" != "$0" ]; then
			GITONLY_SOURCED=1
		fi
	fi

	_gitonly_tmp=$(mktemp /tmp/andynor-gitonly.XXXXXX) || {
		echo "ERROR: Could not create temp file for gitonly.sh"
		if [ "$GITONLY_SOURCED" = "1" ]; then
			return 1
		fi
		exit 1
	}
	if ! cp "$_gitonly_src" "$_gitonly_tmp"; then
		echo "ERROR: Could not copy gitonly.sh to temp file"
		rm -f "$_gitonly_tmp"
		if [ "$GITONLY_SOURCED" = "1" ]; then
			return 1
		fi
		exit 1
	fi

	GITONLY_INNER=1 /bin/sh "$_gitonly_tmp" "$@"
	_gitonly_status=$?
	rm -f "$_gitonly_tmp"
	unset GITONLY_INNER
	if [ "$GITONLY_SOURCED" = "1" ]; then
		unset GITONLY_SOURCED
		return "$_gitonly_status"
	fi
	exit "$_gitonly_status"
fi

cd /home/django/django_project/andynor || exit 1

echo "--- Fetching latest code ---"
git fetch || exit 1
git reset --hard origin/master || exit 1

chmod +x gitonly.sh synch.sh restart.sh backup.sh start.sh

echo "--- GIT UPDATE COMPLETE ---"
git log -1 --oneline
git status -sb
