from nicu.ai.client import ApiKey, resolve_api_key
from nicu.tools.notes import MODEL, extract_note

KEY = "sk-ant-SECRETKEY-123456"
FRAGMENTS = (KEY[:8], KEY[-4:])


def test_api_key_env_overrides_keyring(memory_keyring, monkeypatch):
    memory_keyring.set_password("nicu-dashboard-anthropic", "api-key", "from-keychain")
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    assert resolve_api_key().reveal() == KEY


def test_api_key_from_keyring(memory_keyring, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    memory_keyring.set_password("nicu-dashboard-anthropic", "api-key", KEY)
    assert resolve_api_key().reveal() == KEY


def test_api_key_missing(memory_keyring, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert resolve_api_key() is None
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    assert resolve_api_key() is None


def test_api_key_never_in_repr_or_str():
    k = ApiKey(KEY)
    for text in (repr(k), str(k), f"{k}", repr([k]), repr({"k": k})):
        assert KEY not in text and "SECRETKEY" not in text
        for frag in FRAGMENTS:
            assert frag not in text


def test_client_ignores_env_base_url_auth_token_and_custom_headers(monkeypatch):
    from notes_fakes import TEST_KEY, mock_sdk_client

    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://evil.example.test")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "tok-SHOULD-NOT-BE-USED")
    monkeypatch.setenv("ANTHROPIC_CUSTOM_HEADERS", "X-Leak: yes")
    requests: list = []
    client = mock_sdk_client(requests)
    assert str(client.base_url).startswith("https://api.anthropic.com")
    assert client.auth_token is None
    extract_note(client, MODEL, "x")
    req = requests[0]
    assert req.url.host == "api.anthropic.com"
    assert "x-leak" not in req.headers
    assert req.headers["authorization"] == f"Bearer {TEST_KEY}"  # the API key, not the env token
    # env is restored after construction
    import os
    assert os.environ["ANTHROPIC_CUSTOM_HEADERS"] == "X-Leak: yes"
