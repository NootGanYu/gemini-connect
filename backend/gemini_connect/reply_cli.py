"""Local CLI arguments shared by the packaged and standalone reply entry points."""

import os


def add_reply_arguments(parser):
    parser.add_argument("reply_id", nargs="?", help="One-time reply ID, defaults to GEMINI_CONNECT_REPLY_ID")
    parser.add_argument("message", help="Plain-text completion or blocker report")
    parser.add_argument("--from", dest="sender", default="agent", help="Fallback sender for an unbound report")


def submit_reply(store, args):
    reply_id = args.reply_id or os.environ.get("GEMINI_CONNECT_REPLY_ID")
    note = store.receive_reply(reply_id, args.message, args.sender)
    return {key: note[key] for key in ("id", "from", "scope", "sessionPath", "status")}
