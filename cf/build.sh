#!/bin/sh
# Assemble cf/public: the app shell (epee_lab/web/static, served under /static/ as on the Mac mini)
# + the browser-side catalog API (cf/web/local.js). The catalog goes to cf/public/data
# (python cli.py build-catalog --out cf/public/data).
set -eu
cd "$(dirname "$0")/.."
mkdir -p cf/public
rsync -a --delete epee_lab/web/static/ cf/public/static/
cp cf/web/local.js cf/public/static/js/local.js
# a new value on every build: open apps compare it and reload after a deploy
(git rev-parse --short HEAD 2>/dev/null || date +%s) > cf/public/static/version.txt
python3 - <<'PY'
import pathlib
s = pathlib.Path("epee_lab/web/static/index.html").read_text()
tag = '<script type="module" src="/static/js/local.js"></script>'
i = s.index('<script type="module"')
s = s[:i] + tag + "\n  " + s[i:]
pathlib.Path("cf/public/index.html").write_text(s)
PY
echo "built cf/public"
