import keyring
import pytest
from keyring.backend import KeyringBackend


class MemoryKeyring(KeyringBackend):
    priority = 1

    def __init__(self):
        super().__init__()
        self._data: dict[tuple[str, str], str] = {}

    def get_password(self, service, username):
        return self._data.get((service, username))

    def set_password(self, service, username, password):
        self._data[(service, username)] = password

    def delete_password(self, service, username):
        self._data.pop((service, username), None)


@pytest.fixture
def memory_keyring():
    previous = keyring.get_keyring()
    backend = MemoryKeyring()
    keyring.set_keyring(backend)
    yield backend
    keyring.set_keyring(previous)


@pytest.fixture(autouse=True)
def _no_real_access_certs(monkeypatch):
    """Deployed apps built in tests verify tokens against the synthetic test key.

    Also a network guard: no test can reach a real Cloudflare certs endpoint through the
    app's default cert source. Tests of the real source build it explicitly with a fake
    fetcher or a mock httpx transport.
    """
    import nicu.web.access as access_mod
    from tests.web.access_keys import FakeCerts

    monkeypatch.setattr(access_mod, "default_cert_source", lambda team_domain: FakeCerts())
