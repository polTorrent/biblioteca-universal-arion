#!/usr/bin/env bash
# Publica al remot els commits locals de la Biblioteca Arion.
# L'usa el cron «Arion — push automàtic». Silenciós si no hi ha res a publicar.
set -uo pipefail
cd /home/jo/biblioteca-universal-arion || exit 1

# Un sol push alhora.
exec 9>/tmp/arion-push.lock
flock -n 9 || exit 0

git fetch -q origin || { echo "ERROR: fetch fallit"; exit 1; }

n=$(git rev-list --count origin/main..main 2>/dev/null || echo 0)
if [ "$n" -eq 0 ]; then
    echo "[SILENT]"
    exit 0
fi

# Si hi ha un push anterior penjat, no n'apiles un altre.
if git push origin main >/tmp/arion-push.log 2>&1; then
    echo "push OK: $n commits publicats ($(git rev-parse --short main))."
else
    tail -3 /tmp/arion-push.log
    exit 1
fi
