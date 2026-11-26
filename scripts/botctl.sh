#!/bin/zsh
# Manage the shadow bot's launchd agent.  Usage: scripts/botctl.sh install|start|stop|restart|status|logs|uninstall
set -euo pipefail

LABEL="com.kalshi.shadowbot"
ROOT="${0:A:h:h}"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
DOMAIN="gui/$(id -u)"

write_plist() {
  mkdir -p "$ROOT/logs" "$HOME/Library/LaunchAgents"
  cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$ROOT/.venv/bin/python</string>
    <string>-m</string>
    <string>kalshi_bot</string>
    <string>run</string>
  </array>
  <key>WorkingDirectory</key><string>$ROOT</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>15</integer>
  <key>ProcessType</key><string>Background</string>
  <key>StandardOutPath</key><string>$ROOT/logs/bot.log</string>
  <key>StandardErrorPath</key><string>$ROOT/logs/bot.log</string>
  <key>EnvironmentVariables</key>
  <dict><key>PYTHONUNBUFFERED</key><string>1</string></dict>
</dict>
</plist>
EOF
}

loaded() { launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; }

case "${1:-status}" in
  install|start)
    write_plist
    loaded || launchctl bootstrap "$DOMAIN" "$PLIST"
    launchctl kickstart "$DOMAIN/$LABEL"
    echo "started $LABEL" ;;
  stop)
    loaded && launchctl bootout "$DOMAIN/$LABEL" || true
    echo "stopped $LABEL" ;;
  restart)
    write_plist
    if loaded; then launchctl kickstart -k "$DOMAIN/$LABEL"; else launchctl bootstrap "$DOMAIN" "$PLIST"; fi
    echo "restarted $LABEL" ;;
  uninstall)
    loaded && launchctl bootout "$DOMAIN/$LABEL" || true
    rm -f "$PLIST"
    echo "removed $LABEL" ;;
  status)
    if loaded; then
      launchctl print "$DOMAIN/$LABEL" | grep -E "state =|pid =|last exit code|runs =" || true
    else
      echo "$LABEL is not loaded"
    fi
    tail -n 5 "$ROOT/logs/bot.log" 2>/dev/null || true ;;
  logs)
    tail -n "${2:-80}" "$ROOT/logs/bot.log" ;;
  *)
    echo "usage: $0 install|start|stop|restart|status|logs [n]|uninstall"; exit 64 ;;
esac
