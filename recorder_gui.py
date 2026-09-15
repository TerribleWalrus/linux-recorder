#!/usr/bin/env python3
"""Entry point for the caelestia screen recorder.

Kept intentionally tiny. The ``--send`` fast path (used by the global Hyprland
hotkey) resolves without importing GTK, so a keypress round-trips quickly.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def run():
    if len(sys.argv) >= 3 and sys.argv[1] == "--send":
        from caelestia_recorder.ipc import send_control

        sys.exit(0 if send_control(sys.argv[2]) else 1)

    from caelestia_recorder.app import main

    main()


if __name__ == "__main__":
    run()
