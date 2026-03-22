#!/usr/bin/env bash
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON="$(which python3)"
SERVICE_DIR="$HOME/.config/systemd/user"
SERVICE_FILE="$SERVICE_DIR/ollama-proxy.service"

echo "Installing ollama-proxy service..."

mkdir -p "$SERVICE_DIR"

cat > "$SERVICE_FILE" <<EOF
[Unit]
Description=Ollama Cloud API key rotation proxy
After=network.target

[Service]
Type=simple
WorkingDirectory=$SCRIPT_DIR
ExecStart=$PYTHON $SCRIPT_DIR/ollama_proxy.py
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
EOF

echo "  Created $SERVICE_FILE"

loginctl enable-linger "$USER"
echo "  Enabled linger for $USER"

systemctl --user daemon-reload
systemctl --user enable --now ollama-proxy
echo "  Service enabled and started"

echo ""
echo "Done. Proxy is running on http://127.0.0.1:11435"
echo ""
echo "Useful commands:"
echo "  systemctl --user status ollama-proxy"
echo "  journalctl --user -u ollama-proxy -f"
echo "  systemctl --user restart ollama-proxy"
