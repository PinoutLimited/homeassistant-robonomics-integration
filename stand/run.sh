#!/bin/bash
# Runs ON the iMac. Load stand for the Robonomics integration: a real HA 2026.1.2 in Docker on the
# worker (port 8125), 440 sensors on 100 devices changing 2/s (loadgen), CPU capped near a
# Home Assistant Green. Prints the event-loop lag and the API latency.
# Usage: stand/run.sh <on|off> [minutes]   on = Robonomics entry enabled, off = disabled (baseline)
set -euo pipefail
cd "$(dirname "$0")"
. ../../apps/tools/yoga.env
MODE=${1:?on or off}; MIN=${2:-3}; CPUS=${CPUS:-0.3}
VENV=${VENV:?python with robonomics-interface 3, to derive the controller seed}
rsync -az --delete --exclude __pycache__ -e "ssh $SSH_OPTS" ../custom_components/robonomics "${BLADE}:ha-stand/config/custom_components/"
rsync -az --delete --exclude __pycache__ -e "ssh $SSH_OPTS" custom_components/loadgen "${BLADE}:ha-stand/config/custom_components/"
rsync -az -e "ssh $SSH_OPTS" configuration.yaml "${BLADE}:ha-stand/config/configuration.yaml"
rsync -az -e "ssh $SSH_OPTS" remote.sh "${BLADE}:ha-stand/remote.sh"
"$VENV/bin/python" -c "
import pathlib; from robonomicsinterface.bip39 import mnemonic_to_mini_secret
print('0x'+mnemonic_to_mini_secret(pathlib.Path.home().joinpath('.robonomics-apps-keys/office-controller.mnemonic').read_text().strip()).hex())" |
ssh $SSH_OPTS "$BLADE" "MODE=$MODE MIN=$MIN CPUS=$CPUS bash ha-stand/remote.sh"
