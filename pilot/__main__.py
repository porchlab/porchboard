import argparse

from waitress import serve

from . import create_app

parser = argparse.ArgumentParser()
parser.add_argument("--fictional", action="store_true")
args = parser.parse_args()
serve(create_app(fictional=args.fictional), host="127.0.0.1", port=8090)
