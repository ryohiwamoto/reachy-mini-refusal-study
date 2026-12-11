"""Survey-only desktop entry point. No robot control or model training."""

import argparse
from pathlib import Path
import sys

from src.survey_desktop import launch


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    survey = commands.add_parser('survey')
    modes = survey.add_subparsers(dest='mode', required=True)
    desktop = modes.add_parser('desktop')
    desktop.add_argument('--media-dir', type=Path)
    desktop.add_argument('--choose-folder', action='store_true')
    desktop.add_argument('--no-browser', action='store_true')
    desktop.add_argument('--port', type=int)
    args = parser.parse_args(argv)
    try:
        return launch(Path(__file__).resolve().parent, media_dir=args.media_dir,
                      choose_folder=args.choose_folder, open_browser=not args.no_browser,
                      port=args.port)
    except (ValueError, KeyError, OSError) as error:
        print(f'Survey startup failed: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
