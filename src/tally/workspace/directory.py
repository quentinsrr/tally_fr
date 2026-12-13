"""Log in with the organisation's directory (LDAP or Active Directory).

Tally looks the person up with a read-only service account (``TALLY_LDAP_BIND_DN``), then checks the password by
binding as that person: the password is never stored, nor compared by Tally. Group membership, when configured,
decides who may log in (``TALLY_LDAP_USER_GROUP``) and who is an administrator (``TALLY_LDAP_ADMIN_GROUP``); it is
read from the group entry (``member``, ``uniqueMember`` or ``memberUid``), which works on Active Directory and on
OpenLDAP without the memberOf overlay. Nested groups are not followed: name the group people are direct members of.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from ldap3 import BASE, NONE, SUBTREE, SYNC, Connection, Server
from ldap3.core.exceptions import LDAPBindError, LDAPException
from ldap3.utils.conv import escape_filter_chars

from tally.config import Settings
from tally.logging_config import get_logger

log = get_logger(__name__)


class DirectoryError(RuntimeError):
    """The directory could not be reached or refused the service account."""


@dataclass(frozen=True)
class DirectoryUser:
    """A person the directory authenticated."""

    username: str
    display_name: str
    is_admin: bool | None
    """True or False when an administrators' group is configured, None otherwise (role kept as set in Tally)."""


class Directory:
    """The organisation's directory, as configured in the settings.

    Args:
        settings: The ``ldap_*`` settings.
        server: The server to talk to (tests pass an offline one); built from ``ldap_url`` by default.
    """

    def __init__(self, settings: Settings, server: Server | None = None) -> None:
        self.settings = settings
        # get_info=NONE: no schema read, so no check of attribute names (the default filter names sAMAccountName for
        # Active Directory and uid for OpenLDAP: each server knows only one of them).
        self.server = server or Server(
            settings.ldap_url, get_info=NONE, connect_timeout=math.ceil(settings.ldap_timeout_seconds)
        )

    strategy = SYNC
    """How ldap3 talks to the server (the tests use its offline server: MOCK_SYNC)."""

    def _connect(self, user: str, password: str) -> Connection:
        """An open connection, bound as ``user`` (raises an LDAPException when refused)."""
        connection = Connection(
            self.server, user=user, password=password, client_strategy=self.strategy, raise_exceptions=True,
            receive_timeout=math.ceil(self.settings.ldap_timeout_seconds),  # ldap3 packs it as whole seconds
        )  # fmt: skip
        connection.open()
        if not connection.bind():
            raise LDAPBindError("bind refused")
        return connection

    def authenticate(self, username: str, password: str) -> DirectoryUser | None:
        """Check a name and password against the directory.

        Args:
            username: The login name typed.
            password: The password typed (an empty one is refused: it would be an anonymous bind).

        Returns:
            The person, or None for an unknown name, a wrong password or someone outside the allowed group.

        Raises:
            DirectoryError: The directory is unreachable or refuses the service account.
        """
        if not password:
            return None
        s = self.settings
        try:
            service = self._connect(s.ldap_bind_dn, s.ldap_bind_password)
        except LDAPException as exc:
            raise DirectoryError(f"directory unreachable or service account refused: {exc}") from exc
        try:
            query = s.ldap_user_filter.replace("{username}", escape_filter_chars(username))
            service.search(s.ldap_base_dn, query, SUBTREE, attributes=["cn", "displayName"], size_limit=2)
            if len(service.entries) != 1:  # unknown, or ambiguous: never guess who it is
                return None
            entry = service.entries[0]
            dn = entry.entry_dn
            if s.ldap_user_group and not self._member(service, s.ldap_user_group, dn, username):
                log.info("directory.not_in_group", user=username)
                return None
            is_admin = self._member(service, s.ldap_admin_group, dn, username) if s.ldap_admin_group else None
        except LDAPException as exc:
            raise DirectoryError(f"directory search failed: {exc}") from exc
        finally:
            service.unbind()
        try:  # last: the password, by binding as the person
            self._connect(dn, password).unbind()
        except LDAPException:
            return None
        name = _first(entry, "displayName") or _first(entry, "cn") or username
        return DirectoryUser(username, name, is_admin)

    @staticmethod
    def _member(service: Connection, group: str, dn: str, username: str) -> bool:
        member = escape_filter_chars(dn)
        query = f"(|(member={member})(uniqueMember={member})(memberUid={escape_filter_chars(username)}))"
        service.search(group, query, BASE, attributes=["cn"])
        return len(service.entries) > 0


def _first(entry: object, attribute: str) -> str:
    try:
        values = getattr(entry, attribute).values
    except (AttributeError, LDAPException):
        return ""
    return str(values[0]) if values else ""
