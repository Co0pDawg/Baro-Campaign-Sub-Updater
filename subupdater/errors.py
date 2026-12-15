"""Exceptions raised by the updater, each mapped to a CLI exit code."""


class SubUpdaterError(Exception):
    """Base class for every error the updater reports to the user."""

    exit_code = 1


class MergeError(SubUpdaterError):
    """The merge, its validation or `--apply` failed (exit 1).

    Raised before anything is written, except where the message says the save
    was already updated (storing the base or writing `--out` after `--apply`).
    """

    exit_code = 1


class UsageError(SubUpdaterError):
    """The command line or its inputs are not usable (exit 2)."""

    exit_code = 2
