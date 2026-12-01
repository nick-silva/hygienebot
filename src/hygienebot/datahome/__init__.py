"""The data home: one directory that holds everything a deploy must not touch.

The database, snapshots and the secret key live here. The code lives in the
image. A deploy replaces the code and leaves this directory alone.
"""

from hygienebot.datahome.paths import DataHome

__all__ = ["DataHome"]
