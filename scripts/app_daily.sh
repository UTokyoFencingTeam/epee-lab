#!/bin/zsh
# Mac mini: analyze pending videos through the Gemini web app and hand the results to the daily
# GitHub Actions run (encrypted release asset "app-results"). Started by launchd several times a day.
set -eu
cd "$(dirname "$0")/.."
# GitHub sometimes drops scheduled runs: if the 04:40 JST "daily" has not started by 08:30, start it here
if [ "$(date +%H%M)" -ge 0830 ]; then
  since=$(date -u -v-1d '+%Y-%m-%dT19:40:00Z'); [ "$(date -u +%H%M)" -ge 1940 ] && since=$(date -u '+%Y-%m-%dT19:40:00Z')
  last=$(GH_TOKEN=$(gh auth token -u utokyofencing-jpg) gh run list -R UTokyoFencingTeam/epee-lab -w daily -L 1 --json createdAt -q '.[0].createdAt' 2>/dev/null || echo x)
  if [ -n "$last" ] && [ "$last" != x ] && [[ "$last" < "$since" ]]; then
    echo "$(date '+%m-%d %H:%M') daily run missing since $since: starting it"
    GH_TOKEN=$(gh auth token -u utokyofencing-jpg) gh workflow run daily -R UTokyoFencingTeam/epee-lab || true
  fi
fi
# one run at a time (launchd starts it several times a day; a run ends at the app's daily limit)
# the web app said its usage window is used up: wait for the reset without downloading anything
if [ -f data/app_queue/limit_until ] && [ "$(date +%s)" -lt "$(cat data/app_queue/limit_until)" ]; then
  echo "$(date '+%m-%d %H:%M') app limit until $(date -r "$(cat data/app_queue/limit_until)" '+%H:%M')"; exit 0
fi
mkdir data/app_queue/.lock 2>/dev/null || { echo "already running"; exit 0; }
trap 'rmdir data/app_queue/.lock' EXIT
REPO=UTokyoFencingTeam/epee-lab
PASS="$(sed -n 2p data/backup_passphrase.txt)"; export PASS
mkdir -p data/app_queue
# 1. the current queue = the DB the daily run saved last
echo "=== $(date '+%m-%d %H:%M') run"
gh release download db -R $REPO -p epee.db.gz.enc -D data/app_queue --clobber
openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -pass env:PASS -in data/app_queue/epee.db.gz.enc | gunzip > data/app_queue/epee.db
rm data/app_queue/epee.db.gz.enc
# 2. analyze (stops by itself at the web app's daily limit)
EPEE_DB=data/app_queue/epee.db .venv/bin/python cli.py app-analyze --max "${APP_MAX:-40}" --minutes "${APP_MIN:-600}" || true
# 3. hand off what is new
ts=$(date +%Y%m%d%H%M)
out=data/app_queue/app-$ts.json
EPEE_DB=data/app_queue/epee.db .venv/bin/python cli.py app-export --out $out
if [ -f $out ]; then
  gzip -c $out | openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -salt -pass env:PASS -out $out.gz.enc
  GH_TOKEN=$(gh auth token -u utokyofencing-jpg) gh release upload app-results -R $REPO $out.gz.enc
  EPEE_DB=data/app_queue/epee.db .venv/bin/python cli.py app-export --out $out --mark-sent
  # put them on the site now (the "publish" workflow imports, deploys and saves the DB)
  GH_TOKEN=$(gh auth token -u utokyofencing-jpg) gh workflow run publish -R $REPO || true
  rm -f $out $out.gz.enc
fi
