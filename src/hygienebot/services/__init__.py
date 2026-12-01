"""The one write path.

The web interface, the chat handlers and the command line all change state
through these services, so there is never a second copy of anything to reconcile.
"""
