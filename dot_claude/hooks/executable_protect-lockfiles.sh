#!/bin/bash
# PreToolUse gate for file-write tools: a lockfile belongs to the tool that generates it,
# so direct file writes never touch one. Shell execution stays open because the package
# managers write lockfiles there; a permissions.deny rule would block them too, since the
# sandbox merges Edit denies into its own write denies.
#
# Protocols:
#   default (Claude Code): stdin {tool_name, tool_input.file_path}; hookSpecificOutput JSON.
#   --agy (Antigravity):   stdin {toolCall:{name, args:{Path|TargetFile}}}; stdout JSON
#                          {"decision":"allow"} or {"decision":"deny","reason":...}.

MODE="claude"
if [[ "${1:-}" == "--agy" ]]; then
    MODE="agy"
fi

allow() {
    if [[ "$MODE" == "agy" ]]; then
        printf '{"decision":"allow"}\n'
    fi
    exit 0
}

deny() {
    if [[ "$MODE" == "agy" ]]; then
        jq -cn --arg reason "$1" '{decision:"deny",reason:$reason}'
        exit 0
    fi
    jq -cn --arg reason "$1" \
        '{hookSpecificOutput:{hookEventName:"PreToolUse",permissionDecision:"deny",permissionDecisionReason:$reason}}'
    exit 0
}

if ! command -v jq >/dev/null; then
    if [[ "$MODE" == "agy" ]]; then
        printf '{"decision":"deny","reason":"BLOCKED: jq is unavailable, so protect-lockfiles.sh cannot check this write."}\n'
        exit 0
    fi
    echo "BLOCKED: jq is unavailable, so protect-lockfiles.sh cannot check this write." >&2
    exit 2
fi

input=$(cat)
jq -e 'type == "object"' >/dev/null 2>&1 <<<"$input" ||
    deny "protect-lockfiles.sh could not parse its input"

if [[ "$MODE" == "agy" ]]; then
    case "$(jq -r '.toolCall.name | strings' <<<"$input")" in
    write_file | edit_file | write_to_file | replace_file_content | multi_replace_file_content) ;;
    *) allow ;;
    esac
    path=$(jq -r '.toolCall.args.Path // .toolCall.args.TargetFile | strings' <<<"$input")
else
    case "$(jq -r '.tool_name | strings' <<<"$input")" in
    Write | Edit) ;;
    *) allow ;;
    esac
    path=$(jq -r '.tool_input.file_path | strings' <<<"$input")
fi

case "${path##*/}" in
uv.lock) regen="uv lock (or uv add / uv remove / uv sync)" ;;
pnpm-lock.yaml) regen="pnpm install (or pnpm add / pnpm remove)" ;;
deno.lock) regen="deno install" ;;
Cargo.lock) regen="cargo update (or cargo add / cargo remove)" ;;
go.sum) regen="go mod tidy" ;;
mise.lock) regen="mise lock" ;;
*) allow ;;
esac

deny "$path is a lockfile, owned by the tool that generates it; do not write it by hand. Change the manifest and regenerate with: $regen."
