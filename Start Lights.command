#!/bin/bash
# Double-click me to start Classroom Lights.
cd "$(dirname "$0")" || exit 1
if ! xcode-select -p >/dev/null 2>&1 && [ ! -x /usr/local/bin/python3 ] && [ ! -x /opt/homebrew/bin/python3 ]; then
  echo "Python 3 isn't installed yet."
  echo "A Mac window may pop up offering to install 'Command Line Tools' - click Install,"
  echo "wait for it to finish, then double-click Start Lights again."
  python3 --version >/dev/null 2>&1
  read -n 1 -s -r -p "Press any key to close."
  exit 1
fi
python3 lights.py "$@"
echo
read -n 1 -s -r -p "Classroom Lights stopped. Press any key to close this window."
