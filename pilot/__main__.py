import argparse

from waitress import serve

from . import create_app, household

parser = argparse.ArgumentParser()
parser.add_argument("--fictional", action="store_true")
parser.add_argument(
    "--secure", action="store_true", help="Require HTTPS session cookies"
)
commands = parser.add_subparsers(dest="command")
invite = commands.add_parser("invite")
invite.add_argument("label")
invite.add_argument("role", choices=["manager", "member"])
commands.add_parser("revoke").add_argument("label")
args = parser.parse_args()
if args.command:
    if args.fictional:
        parser.error("Fictional mode has no accounts")
    db = household.connect(household.provision())
    if args.command == "invite":
        print(household.invite(db, args.label, args.role))
    elif not household.revoke(db, args.label):
        parser.error("Unknown invitation")
    db.close()
else:
    serve(
        create_app(fictional=args.fictional, secure=args.secure),
        host="127.0.0.1",
        port=8090,
    )
