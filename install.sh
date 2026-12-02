#!/bin/bash
# Install or update script for kraken-liquid-lcd
set -euo pipefail

if [ "$EUID" -ne 0 ]; then
  echo "Please run as root or with sudo"
  exit 1
fi

CURRENT_USER="${SUDO_USER:-$(logname 2>/dev/null || true)}"
if [ -z "$CURRENT_USER" ]; then
  echo "Could not determine the target user. Please run with sudo."
  exit 1
fi

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"

echo "Ensuring system packages are installed..."
apt-get update
apt-get install -y python3-venv python3-pip libusb-1.0-0 libhidapi-hidraw0

echo "Setting up Python virtual environment as $CURRENT_USER..."
if [ ! -d "$SCRIPT_DIR/kraken_lcd_env" ]; then
  sudo -u "$CURRENT_USER" python3 -m venv "$SCRIPT_DIR/kraken_lcd_env"
fi
sudo -u "$CURRENT_USER" "$SCRIPT_DIR/kraken_lcd_env/bin/pip" install --upgrade pip
sudo -u "$CURRENT_USER" "$SCRIPT_DIR/kraken_lcd_env/bin/pip" install --upgrade -r "$SCRIPT_DIR/requirements.txt"

if [ ! -f "$SCRIPT_DIR/config.toml" ]; then
  echo "Creating default config.toml from config.example.toml..."
  sudo -u "$CURRENT_USER" cp "$SCRIPT_DIR/config.example.toml" "$SCRIPT_DIR/config.toml"
fi

echo "Installing systemd service for user '$CURRENT_USER' at '$SCRIPT_DIR'..."
sed \
  -e "s|__USER__|$CURRENT_USER|g" \
  -e "s|__INSTALL_DIR__|$SCRIPT_DIR|g" \
  "$SCRIPT_DIR/kraken-lcd.service" > /etc/systemd/system/kraken-lcd.service

systemctl daemon-reload
systemctl enable kraken-lcd.service
systemctl restart kraken-lcd.service

echo "Installation complete!"
echo "Check status: systemctl status kraken-lcd.service"
echo "View logs:    journalctl -u kraken-lcd.service -f"
