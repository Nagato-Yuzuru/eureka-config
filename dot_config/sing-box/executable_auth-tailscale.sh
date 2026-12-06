#!/usr/bin/env bash
set -euo pipefail

ts_state_dir="${1:?Usage: $0 <tailscale-state-dir> [base-config]}"
base_config="${2:-10-base.json}"

mkdir -p "$ts_state_dir"
chmod 700 "$ts_state_dir"

tmp_dir="$(mktemp -d)"
fifo="$tmp_dir/log.fifo"
mkfifo "$fifo"
pid=""

cleanup() {
    if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
        kill -TERM "$pid" 2>/dev/null || true
        wait "$pid" 2>/dev/null || true
    fi
    rm -rf "$tmp_dir"
}
trap cleanup EXIT INT TERM

jq '{
    log: { level: "trace", timestamp: false },
    dns: { servers: [.dns.servers[] | select(.tag == "dns-local")] },
    endpoints: .endpoints,
    outbounds: .outbounds,
    route: { default_domain_resolver: "dns-local" }
}' "$base_config" >"$tmp_dir/auth.json"

NO_PROXY='*' no_proxy='*' HTTP_PROXY='' http_proxy='' HTTPS_PROXY='' https_proxy='' ALL_PROXY='' all_proxy='' \
    sing-box run -c "$tmp_dir/auth.json" >"$fifo" 2>&1 &
pid=$!

authenticated=0
while IFS= read -r line; do
    if [[ "$line" == *"Waiting for authentication:"* ]]; then
        printf 'Open in browser to authenticate: %s\n' "${line#*Waiting for authentication: }"
    elif [[ "$line" == *"Switching ipn state"*"-> Running"* ]]; then
        echo "tailscale: authenticated"
        authenticated=1
        break
    elif [[ "$line" == FATAL* ]]; then
        printf '%s\n' "$line" >&2
        break
    fi
done <"$fifo"

[[ "$authenticated" -eq 1 ]]
