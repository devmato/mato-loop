#!/usr/bin/env sh
# The same standalone installer is also served by the instance and installed as matoloop.
exec sh "$(dirname "$0")/install-matoloop-agent.sh" --setup "$@"
