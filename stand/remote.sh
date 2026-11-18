#!/bin/bash
# Runs ON the worker, called by run.sh; the controller seed comes on stdin.
set -euo pipefail
read -r SEED
docker stop ha-stand-robonomics >/dev/null
docker update --cpus "$CPUS" ha-stand-robonomics >/dev/null
umask 077
SEED=$SEED python3 - <<'PY'
import datetime, json, os, pathlib
p = pathlib.Path.home() / "ha-stand/core.config_entries.new"
now = datetime.datetime.now(datetime.timezone.utc).isoformat()
def entry(domain, data, disabled=None):
    return {"created_at": now, "modified_at": now, "data": data, "disabled_by": disabled, "discovery_keys": {},
            "domain": domain, "entry_id": (domain + "0" * 26)[:26].upper(), "minor_version": 1, "options": {},
            "pref_disable_new_entities": False, "pref_disable_polling": False, "source": "user", "subentries": [],
            "title": domain, "unique_id": domain, "version": 1}
rob = {"admin_seed_secret": os.environ["SEED"], "sub_owner_address": "4CQpDYZjhvH5tSNvTFQPcYDPtP6S2pG8M3YTc9KNiwPpFi4r",
       "parachain_network": "polkadot", "sending_timeout": 10, "user_ipfs_gateway_port": 443, "user_ipfs_gateway_auth": True}
entries = [entry("loadgen", {}), entry("robonomics", rob, None if os.environ["MODE"] == "on" else "user")]
p.write_text(json.dumps({"version": 1, "minor_version": 5, "key": "core.config_entries", "data": {"entries": entries}}))
PY
docker cp ~/ha-stand/core.config_entries.new ha-stand-robonomics:/config/.storage/core.config_entries
rm ~/ha-stand/core.config_entries.new
docker start ha-stand-robonomics >/dev/null
T0=$(date +%s)
until curl -s -m3 -o /dev/null http://127.0.0.1:8125/manifest.json; do [ $(( $(date +%s)-T0 )) -gt 600 ] && { echo "HTTP never answered"; exit 1; }; sleep 2; done
echo "mode=$MODE cpus=$CPUS http after $(( $(date +%s)-T0 ))s; measuring ${MIN} min"
SINCE=$(date -u +%Y-%m-%dT%H:%M:%SZ)
END=$(( $(date +%s) + MIN*60 )); LAT=()
while [ $(date +%s) -lt $END ]; do
  LAT+=("$(curl -s -m30 -o /dev/null -w '%{time_total}' http://127.0.0.1:8125/manifest.json || echo 30)"); sleep 5
done
printf '%s\n' "${LAT[@]}" | sort -n | awk '{a[NR]=$1} END {printf "http latency p50=%.3fs max=%.3fs n=%d\n", a[int(NR/2)+1], a[NR], NR}'
docker logs --since "$SINCE" ha-stand-robonomics 2>&1 | grep -oE "LOOPLAG p50=[0-9.]+ms p99=[0-9.]+ms max=[0-9.]+ms" | tail -n +2 |
  awk '{split($2,a,"=");split($3,b,"=");split($4,c,"="); p50+=a[2]; if(b[2]+0>p99)p99=b[2]+0; if(c[2]+0>mx)mx=c[2]+0; n++} END {printf "loop lag: windows=%d mean p50=%.1fms worst p99=%.1fms worst max=%.1fms\n", n, p50/n, p99, mx}'
echo "warnings from robonomics/pyproxy/deprecations: $(docker logs --since "$SINCE" ha-stand-robonomics 2>&1 | grep -cE 'robonomics|pyproxy')"
