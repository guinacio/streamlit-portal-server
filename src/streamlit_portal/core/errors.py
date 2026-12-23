"""Errors that are safe to show to the person who caused them."""


class PortalError(Exception):
    """The message is written for people and never holds a secret."""


class NotAllowed(PortalError):
    """The acting user may not do this."""


class NotFound(PortalError):
    """The thing does not exist, or no longer does."""


class Invalid(PortalError):
    """A value was refused."""
