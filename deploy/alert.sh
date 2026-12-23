# Sourced by deploy.sh, backup.sh and restore-test.sh. smpay_alert "text" sends a Telegram
# message using TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID from /opt/smpay/.env, and always
# prints it. Never fails the caller. The token is passed to curl on stdin, not the command line.
smpay_alert() {
  local env_file="${ALERT_ENV_FILE:-$(dirname "${BASH_SOURCE[0]}")/.env}" token chat
  echo "ALERT: $1" >&2
  token=$(sed -n 's/^TELEGRAM_BOT_TOKEN=//p' "$env_file" 2>/dev/null | tail -n1 | tr -d '"'"'"'\r')
  chat=$(sed -n 's/^TELEGRAM_CHAT_ID=//p' "$env_file" 2>/dev/null | tail -n1 | tr -d '"'"'"'\r')
  [ -n "$token" ] && [ -n "$chat" ] || return 0
  printf 'url = "https://api.telegram.org/bot%s/sendMessage"\n' "$token" |
    curl -sS --max-time 15 -K - -d "chat_id=$chat" \
      --data-urlencode "text=Till helper ($(hostname)): $1" >/dev/null 2>&1 || true
}
