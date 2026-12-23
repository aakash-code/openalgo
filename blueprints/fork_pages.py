"""The addresses of the fork's own React pages (fork).

Each serves the app, as ``react_app.py`` does for OpenAlgo's pages. Without
one, a refresh on the page counts as an unknown address against the visitor.
"""

from flask import Blueprint
from flask.typing import ResponseReturnValue

from blueprints.react_app import serve_react_app

fork_pages_bp = Blueprint("fork_pages", __name__)


@fork_pages_bp.route("/vegaanalysis")
@fork_pages_bp.route("/premiumdecay")
@fork_pages_bp.route("/smartoi")
@fork_pages_bp.route("/simulator")
@fork_pages_bp.route("/writerflow")
@fork_pages_bp.route("/screener")
def page() -> ResponseReturnValue:
    return serve_react_app()
