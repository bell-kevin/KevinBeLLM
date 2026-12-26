# SPDX-License-Identifier: AGPL-3.0-or-later
"""The one exception whose text may reach the model and the signed-in user."""


class ToolError(Exception):
    """A safe, user-presentable tool failure."""
