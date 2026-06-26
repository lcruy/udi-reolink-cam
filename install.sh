#!/usr/bin/env bash

echo "========================================================================="
echo " Starting Reolink Custom Node Server Dependency Installation Engine"
echo "========================================================================="

# Force the execution environment to use the local virtual environment pip binary
if [ -f ./venv/bin/pip ]; then
  PIP_CMD="./venv/bin/pip"
else
  PIP_CMD="pip3"
fi

echo "Targeting Python installer binary: $PIP_CMD"

# Upgrade pip to guarantee wheel package building capabilities
$PIP_CMD install --upgrade pip

# Install the exact library architectures required for operation
echo "Downloading core integration modules from PyPI..."
$PIP_CMD install reolink-aio aiohttp udi_interface

echo "========================================================================="
echo " Prerequisite installation finalized successfully!"
echo "========================================================================="
