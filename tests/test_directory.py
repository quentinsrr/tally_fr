"""Login with the organisation's directory, against ldap3's offline server (no network)."""

from __future__ import annotations

from pathlib import Path

import pytest
from ldap3 import MOCK_SYNC, OFFLINE_SLAPD_2_4, Connection, Server
from ldap3.core.exceptions import LDAPSocketOpenError

from tally.config import Settings
from tally.workspace.accounts import Accounts, DirectoryUnavailableError
from tally.workspace.appdb import AppDatabase
from tally.workspace.directory import Directory, DirectoryError
from tally.workspace.secrets import SecretBox

BASE = "ou=people,dc=chru,dc=fr"
SERVICE = "cn=svc-tally,ou=services,dc=chru,dc=fr"
USERS_GROUP = "cn=tally-users,ou=groups,dc=chru,dc=fr"
ADMINS_GROUP = "cn=tally-admins,ou=groups,dc=chru,dc=fr"


class OfflineDirectory(Directory):
    """The directory, talking to ldap3's offline server instead of the network."""

    strategy = MOCK_SYNC
    down = False

    def _connect(self, user: str, password: str) -> Connection:
        if self.down:
            raise LDAPSocketOpenError("unreachable")
        return super()._connect(user, password)


def directory(**settings: str) -> OfflineDirectory:
    server = Server("annuaire", get_info=OFFLINE_SLAPD_2_4)
    seed = Connection(server, client_strategy=MOCK_SYNC)
    seed.strategy.add_entry(SERVICE, {"userPassword": "service-secret", "cn": "svc-tally"})
    people = {"jdupont": "Jeanne Dupont", "pmartin": "Paul Martin", "lbernard": "Luc Bernard"}
    for uid, name in people.items():
        entry = {"uid": uid, "cn": name, "displayName": name, "userPassword": f"pw-{uid}", "objectClass": "person"}
        seed.strategy.add_entry(f"uid={uid},{BASE}", entry)
    seed.strategy.add_entry(
        USERS_GROUP, {"cn": "tally-users", "member": [f"uid=jdupont,{BASE}", f"uid=pmartin,{BASE}"]}
    )
    seed.strategy.add_entry(ADMINS_GROUP, {"cn": "tally-admins", "member": [f"uid=pmartin,{BASE}"]})
    values = {
        "ldap_url": "ldap://annuaire",
        "ldap_bind_dn": SERVICE,
        "ldap_bind_password": "service-secret",
        "ldap_base_dn": BASE,
        "ldap_user_filter": "(uid={username})",
        **settings,
    }
    config = Settings(**values)  # type: ignore[arg-type]  # fmt: skip
    return OfflineDirectory(config, server)


@pytest.fixture
def appdb(tmp_path: Path) -> AppDatabase:
    return AppDatabase(tmp_path / "tally.db", SecretBox.from_settings("", tmp_path / "secret.key"))


def test_a_person_is_checked_by_the_directory_and_never_by_a_stored_password() -> None:
    d = directory()
    person = d.authenticate("jdupont", "pw-jdupont")
    assert person is not None and person.display_name == "Jeanne Dupont" and person.is_admin is None
    assert d.authenticate("jdupont", "wrong") is None
    assert d.authenticate("jdupont", "") is None  # never an anonymous bind
    assert d.authenticate("nobody", "pw-jdupont") is None
    assert d.authenticate("*", "pw-jdupont") is None  # the name is escaped in the filter


def test_groups_decide_who_logs_in_and_who_administers() -> None:
    d = directory(ldap_user_group=USERS_GROUP, ldap_admin_group=ADMINS_GROUP)
    assert d.authenticate("lbernard", "pw-lbernard") is None  # not in the users' group
    assert d.authenticate("jdupont", "pw-jdupont").is_admin is False  # type: ignore[union-attr]
    assert d.authenticate("pmartin", "pw-pmartin").is_admin is True  # type: ignore[union-attr]


def test_a_wrong_service_account_is_an_error_not_a_refusal() -> None:
    d = directory(ldap_bind_password="wrong")
    with pytest.raises(DirectoryError):
        d.authenticate("jdupont", "pw-jdupont")


def test_the_account_is_created_at_the_first_login_and_follows_the_directory(appdb: AppDatabase) -> None:
    d = directory(ldap_user_group=USERS_GROUP, ldap_admin_group=ADMINS_GROUP)
    accounts = Accounts(appdb, directory=d)
    accounts.create("admin", "un-mot-de-passe-local", "admin")
    assert accounts.login("JDupont", "wrong") is None
    user, token = accounts.login("JDupont", "pw-jdupont")  # type: ignore[misc]
    assert (user.username, user.display_name, user.role, user.directory) == ("jdupont", "Jeanne Dupont", "user", True)
    assert user.connections == [] and accounts.user_for(token) is not None  # databases: given in the Users screen
    assert accounts.login("pmartin", "pw-pmartin")[0].role == "admin"  # type: ignore[index]
    with pytest.raises(ValueError, match="directory"):
        accounts.set_password(user.id, "un-autre-mot-de-passe")
    with pytest.raises(ValueError, match="directory"):
        accounts.reset_password(user.id)
    accounts.update(user.id, active=False)
    assert accounts.login("jdupont", "pw-jdupont") is None  # disabled in Tally: refused despite the directory
    assert accounts.login("admin", "un-mot-de-passe-local") is not None  # the local rescue account
    d.down = True
    with pytest.raises(DirectoryUnavailableError):
        accounts.login("pmartin", "pw-pmartin")
    assert accounts.login("admin", "un-mot-de-passe-local") is not None  # still logs in with the directory down
