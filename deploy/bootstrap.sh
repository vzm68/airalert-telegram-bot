#!/usr/bin/env bash
# One-time server setup (Ubuntu 22.04/24.04). Run as root:
#   ssh root@SERVER 'bash -s' < deploy/bootstrap.sh
# Creates user "deploy" (uid 1000, in the docker group) with root's SSH keys,
# installs Docker, adds 1 GB of swap and a firewall that only allows SSH.
set -euo pipefail

# a fresh droplet runs cloud-init / unattended upgrades first and holds the apt lock
cloud-init status --wait >/dev/null 2>&1 || true
while fuser /var/lib/dpkg/lock-frontend >/dev/null 2>&1; do sleep 5; done

if ! command -v docker >/dev/null; then
  curl -fsSL https://get.docker.com | sh
fi

if ! id deploy >/dev/null 2>&1; then
  useradd --create-home --shell /bin/bash --uid 1000 deploy 2>/dev/null \
    || useradd --create-home --shell /bin/bash deploy
fi
usermod -aG docker deploy
install -d -m 700 -o deploy -g deploy /home/deploy/.ssh
if [ -f /root/.ssh/authorized_keys ]; then
  cat /root/.ssh/authorized_keys >> /home/deploy/.ssh/authorized_keys
  sort -u -o /home/deploy/.ssh/authorized_keys /home/deploy/.ssh/authorized_keys
  chown deploy:deploy /home/deploy/.ssh/authorized_keys && chmod 600 /home/deploy/.ssh/authorized_keys
fi
install -d -o deploy -g deploy /home/deploy/airalert-bot
# the container runs as uid 1000 and keeps its SQLite database here
install -d -o 1000 -g 1000 /home/deploy/airalert-bot/data

if ! swapon --show | grep -q /swapfile; then
  fallocate -l 1G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
  echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

timedatectl set-timezone Europe/Kyiv || true
ufw allow OpenSSH >/dev/null && ufw --force enable >/dev/null

echo "Done. deploy uid: $(id -u deploy). Next: copy .env and config.toml to /home/deploy/airalert-bot/"
