"""Auren entry point.

Usage:
    python main.py                 start the desktop app
    python main.py --check         validate config and test the Gemini connection
    python main.py --list-models   list Gemini models usable with your key
    python main.py --task "TEXT"   run one task in the console
"""
from app.application import main

if __name__ == "__main__":
    raise SystemExit(main())
