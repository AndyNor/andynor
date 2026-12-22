#!/bin/bash
# local backup of database. no need to backup site or config
#
# Retention uses the date in the filename, not file mtime.
# That keeps uploaded copies correct even if their timestamps changed.
# Supported names:
#   sqlite_YYYY-MM-DD_HH:MM:SS.tar.gz
#   sqlite_YYYY-MM-DD_HH_MM_SS.tar.gz
#   sqlite_YYYY-MM-DD_HH_MM_SS.sqlite3.gz
#
# Keep every backup from the last 30 calendar days.
# Older backups are thinned to one file per calendar month
# (the newest backup in that month).

set -euo pipefail

BACKUP_DIR="/home/django/django_project/andynor/backup"
DB_PATH="/home/django/django_project/andynor/db.sqlite3"
KEEP_DAYS=30

mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"
umask 077

if [[ "${DRY_RUN:-}" != "1" ]]; then
	if ! command -v sqlite3 >/dev/null 2>&1; then
		echo "ERROR: sqlite3 is required for a consistent backup"
		exit 1
	fi
	TMP_DB=$(mktemp "$BACKUP_DIR/snap.XXXXXX")
	if ! sqlite3 "$DB_PATH" ".backup '$TMP_DB'"; then
		rm -f "$TMP_DB"
		echo "ERROR: sqlite3 .backup failed"
		exit 1
	fi
	gzip -c "$TMP_DB" > "$BACKUP_DIR/latest.sqlite3.gz.tmp"
	rm -f "$TMP_DB"
	mv -f "$BACKUP_DIR/latest.sqlite3.gz.tmp" "$BACKUP_DIR/latest.sqlite3.gz"
	cp -f "$BACKUP_DIR/latest.sqlite3.gz" \
		"$BACKUP_DIR/sqlite_$(date +%F_%H_%M_%S).sqlite3.gz"
fi

# Parse sqlite backup names. Prints: YYYY-MM-DD<TAB>YYYY-MM-DD_HH:MM:SS
parse_backup_name() {
	local bn="$1"
	if [[ $bn =~ ^sqlite_([0-9]{4}-[0-9]{2}-[0-9]{2})_([0-9]{2})[:_]([0-9]{2})[:_]([0-9]{2})\.(tar\.gz|sqlite3\.gz)$ ]]; then
		printf '%s\t%s_%s:%s:%s\n' \
			"${BASH_REMATCH[1]}" \
			"${BASH_REMATCH[1]}" \
			"${BASH_REMATCH[2]}" \
			"${BASH_REMATCH[3]}" \
			"${BASH_REMATCH[4]}"
		return 0
	fi
	return 1
}

list_dated_backups() {
	local dir="$1"
	find "$dir" -maxdepth 1 -type f \( \
		-name 'sqlite_*.tar.gz' -o -name 'sqlite_*.sqlite3.gz' \
	\) -print0
}

prune_backups() {
	local dir="$1"
	local cutoff
	cutoff=$(date -d "${KEEP_DAYS} days ago" +%F)

	declare -A monthly_best_key=()
	declare -A monthly_best_file=()
	declare -A file_date=()
	declare -A file_month=()

	while IFS= read -r -d '' f; do
		local bn parsed day sortkey ym
		bn=$(basename "$f")
		if ! parsed=$(parse_backup_name "$bn"); then
			echo "Keeping backup with unrecognized name: $f"
			continue
		fi
		day=${parsed%%$'\t'*}
		sortkey=${parsed#*$'\t'}
		ym=${day:0:7}
		file_date["$f"]="$day"
		file_month["$f"]="$ym"
		if [[ -z "${monthly_best_key[$ym]:-}" ]] || [[ "$sortkey" > "${monthly_best_key[$ym]}" ]]; then
			monthly_best_key[$ym]="$sortkey"
			monthly_best_file[$ym]="$f"
		fi
	done < <(list_dated_backups "$dir")

	while IFS= read -r -d '' f; do
		local day ym keep
		day="${file_date[$f]:-}"
		if [[ -z "$day" ]]; then
			continue
		fi
		if [[ "$day" > "$cutoff" || "$day" == "$cutoff" ]]; then
			continue
		fi
		ym="${file_month[$f]}"
		keep="${monthly_best_file[$ym]:-}"
		if [[ -n "$keep" && "$f" != "$keep" ]]; then
			echo "Removing old backup (monthly retention): $f"
			if [[ "${DRY_RUN:-}" != "1" ]]; then
				rm -f -- "$f"
			fi
		fi
	done < <(list_dated_backups "$dir")
}

prune_backups "$BACKUP_DIR"
