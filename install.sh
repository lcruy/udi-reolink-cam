#!/usr/bin/env bash
set -e

echo "========================================================================="
echo " Deploying Clean Virtual Environment for Reolink Version 1.0.32"
echo "========================================================================="

# Clean carriage returns out of line buffers
if command -v sed &> /dev/null; then
  sed -i 's/\r$//' reolink_server.py
  sed -i 's/\r$//' reolink_nodes.py
  sed -i 's/\r$//' install.sh
  sed -i 's/\r$//' start.sh
fi

# Build local sandbox environment folder structure
if [ ! -d "./venv" ]; then
  python3 -m venv venv
fi

PIP_CMD="./venv/bin/pip"
chmod +x reolink_server.py
chmod +x start.sh

# Install python components
"$PIP_CMD" install --upgrade pip
"$PIP_CMD" install reolink-aio aiohttp udi_interface

echo "========================================================================="
echo " Environment preparation finalized successfully!"
echo "========================================================================="


