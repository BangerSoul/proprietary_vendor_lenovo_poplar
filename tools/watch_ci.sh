#!/bin/bash
# Poll the poplar fixed-partition workflow and log status transitions.
set -u
REPO=BangerSoul/android_device_lenovo_poplar
RUN_ID=${1:-46916090223}
LOG=/tmp/poplar-ci.log
TOK=$(printf 'protocol=https\nhost=github.com\n\n' | git credential fill 2>/dev/null | sed -n 's/^password=//p')

: >"$LOG"
echo "$(date -u +%H:%M:%S) monitoring run $RUN_ID" >>"$LOG"

while true; do
    JSON=$(curl -sS -H "Authorization: token $TOK" -H "User-Agent: poplar-ci" \
        "https://api.github.com/repos/$REPO/actions/runs/$RUN_ID")
    STATUS=$(printf '%s' "$JSON" | python3 -c "import sys,json;d=json.load(sys.stdin);print(d.get('status',d.get('message','?')))" 2>/dev/null)
    CONC=$(printf '%s' "$JSON" | python3 -c "import sys,json;d=json.load(sys.stdin);print(d.get('conclusion') or '-')" 2>/dev/null)
    echo "$(date -u +%H:%M:%S) status=$STATUS conclusion=$CONC" >>"$LOG"

    if [ "$STATUS" = "completed" ]; then
        echo "$(date -u +%H:%M:%S) DONE conclusion=$CONC" >>"$LOG"
        curl -sS -H "Authorization: token $TOK" -H "User-Agent: poplar-ci" \
            "https://api.github.com/repos/$REPO/actions/runs/$RUN_ID/jobs" \
            | python3 -c "
import sys, json
d = json.load(sys.stdin)
for j in d.get('jobs', []):
    print(f\"JOB {j['name']}: {j['status']} {j['conclusion']}\")
    for s in j.get('steps', []):
        print(f\"   - {s['name']}: {s['status']} {s.get('conclusion')}\")
" >>"$LOG" 2>&1
        break
    fi
    sleep 60
done
