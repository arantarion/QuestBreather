"""Start the game picker: python app.py  [--no-browser]"""
import sys

from picker.server import main

if __name__ == "__main__":
    main(open_browser="--no-browser" not in sys.argv)
