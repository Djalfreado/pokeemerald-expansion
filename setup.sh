#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if ! command -v apt-get >/dev/null; then
  echo 'This script requires Ubuntu or Debian.'; exit 1
fi
sudo apt-get update
sudo apt-get install -y build-essential binutils-arm-none-eabi gcc-arm-none-eabi libnewlib-arm-none-eabi git libpng-dev python3
arm-none-eabi-gcc --version
printf '\nDevelopment tools installed successfully!\n'
