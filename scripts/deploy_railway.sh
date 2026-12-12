#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
: "${MB_DEPLOY_URL:?Set MB_DEPLOY_URL to the Railway service HTTPS URL}"
if [[ "$MB_DEPLOY_URL" != https://* ]]; then
  echo "Deployment checks require an HTTPS URL." >&2
  exit 1
fi
sha=$(git rev-parse HEAD)
if [[ -n "$(git status --porcelain)" ]]; then
  echo "Refusing deployment: commit and review the working tree first." >&2
  exit 1
fi
# Uploading source does not apply Railway infrastructure changes.
node --experimental-strip-types .railway/check.mjs
railway config plan --detailed-exit-code
bash scripts/verify.sh
if [[ "$sha" != "$(git rev-parse HEAD)" || -n "$(git status --porcelain)" ]]; then
  echo "The checkout changed during verification. Retry from a clean commit." >&2
  exit 1
fi
python scripts/build_manifest.py --git-sha "$sha"
if [[ "${1:-}" != "--force-interrupt" ]]; then
  : "${MB_DASHBOARD_PASSWORD:?Set the dashboard password to check active jobs}"
  python - <<'PY'
import http.cookiejar, json, os, urllib.request
jar = http.cookiejar.CookieJar()
http = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
url = os.environ['MB_DEPLOY_URL'].rstrip('/')
data = json.dumps({'password': os.environ['MB_DASHBOARD_PASSWORD']}).encode()
http.open(urllib.request.Request(url+'/api/auth/login', data=data, headers={'Content-Type':'application/json'}), timeout=60).close()
with http.open(url+'/api/campaigns?summary=true', timeout=60) as response:
    campaigns = json.load(response)
if any(c['status'] not in {'draft', 'done', 'cancelled'} for c in campaigns):
    raise SystemExit('Finish or cancel open campaigns on their original build before updating.')
with http.open(url+'/api/dashboard?view=cards', timeout=60) as response:
    dashboard = json.load(response)
if dashboard['status']['drain'] or any(dashboard['activity'][state] for state in
        ('queued', 'running', 'recovering', 'paused', 'finalizing')):
    raise SystemExit('Wait for all games and exports to finish before updating. Paused games still need their original build.')
PY
fi
railway variable set "MB_GIT_SHA=$sha" --skip-deploys
railway up
python - <<'PY'
import json, pathlib, datetime, os, time, urllib.request
deadline = time.monotonic() + 120
url = os.environ['MB_DEPLOY_URL'].rstrip('/') + '/api/health'
expected_sha = json.loads(pathlib.Path('build_info.json').read_text())['git_sha']
while True:
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            health = json.load(response)
            if health.get('ok') and health.get('git_sha') == expected_sha:
                break
    except Exception:
        pass
    if time.monotonic() >= deadline:
        raise SystemExit('Deployment health check did not pass within 120 seconds')
    time.sleep(2)
with open('deploy_log.jsonl','a') as out:
    out.write(json.dumps({'at': datetime.datetime.now(datetime.timezone.utc).isoformat(), 'build': json.loads(pathlib.Path('build_info.json').read_text())})+'\n')
PY
