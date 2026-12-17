#!/bin/bash
# The database (data_funds/kzfunds.db) is not in git, but it holds data the sources no longer give (BCC «Валютный»
# daily history before 12.2026, BCC snapshots, Alatau). A compressed copy is kept on the orphan branch `data`.
#   tools/db_backup.sh save     - copy the database (consistent sqlite backup) to the branch `data` and push it
#   tools/db_backup.sh restore  - take the latest copy from the branch `data` (when data_funds/kzfunds.db is missing)
set -e
cd "$(dirname "$0")/.."
DB=data_funds/kzfunds.db
WT=$(mktemp -d)
trap 'git worktree remove --force "$WT" >/dev/null 2>&1 || true; rm -rf "$WT"' EXIT
case "$1" in
  save)
    git fetch -q origin data 2>/dev/null || true
    if git rev-parse -q --verify origin/data >/dev/null; then
      git worktree add -q -B data "$WT" origin/data
    else
      git worktree add -q --detach "$WT" && (cd "$WT" && git checkout -q --orphan data && git rm -rq --cached . && rm -rf ./*)
    fi
    python3 -c "import sqlite3,sys; s=sqlite3.connect(sys.argv[1]); d=sqlite3.connect(sys.argv[2]); s.backup(d); d.close()" "$DB" "$WT/kzfunds.db"
    gzip -9 -f "$WT/kzfunds.db"
    printf 'Snapshot of data_funds/kzfunds.db (gzip). Restore: tools/db_backup.sh restore\n' > "$WT/README.md"
    (cd "$WT" && git add kzfunds.db.gz README.md && \
     git commit -q -m "Database snapshot $(date -u +%Y-%m-%dT%H:%MZ)" && git push -q -u origin data)
    echo "saved"
    ;;
  restore)
    [ -e "$DB" ] && { echo "$DB exists - not overwritten"; exit 1; }
    git fetch -q origin data
    mkdir -p data_funds
    git show origin/data:kzfunds.db.gz | gunzip > "$DB"
    echo "restored $DB"
    ;;
  *) echo "usage: $0 save|restore"; exit 2 ;;
esac
