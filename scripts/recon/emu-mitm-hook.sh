#!/usr/bin/env bash
# PRE_INSTALL_HOOK shim for create-avd.sh: installs the mitmproxy CA into the emulator (see emu-mitm.sh --hook).
exec "$(dirname "$0")/emu-mitm.sh" --hook "$@"
