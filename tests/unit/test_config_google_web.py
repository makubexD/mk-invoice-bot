"""``google.web_client_id`` and ``google.signin_redirect_url``, and the secrets they need (R-K42)."""

import pytest
from pydantic import ValidationError

from invoicebot.auth.google_oauth import GOOGLE_WEB_CLIENT_SECRET, oauth_clients
from invoicebot.config.models import Google
from invoicebot.secrets import SecretStore

DESKTOP = "000000000000-example.apps.googleusercontent.com"
WEB = "000000000000-web.apps.googleusercontent.com"
URL = "https://host.example.ts.net/google/callback"


def test_without_the_two_keys_the_chat_sign_in_is_off() -> None:
    """R-K42: neither key set loads."""
    google = Google(client_id=DESKTOP)

    assert (google.web_client_id, google.signin_redirect_url) == (None, None)


def test_a_valid_pair_loads() -> None:
    """R-K42: both keys load."""
    assert Google(client_id=DESKTOP, web_client_id=WEB, signin_redirect_url=URL).signin_redirect_url == URL


@pytest.mark.parametrize("keys", [{"web_client_id": WEB}, {"signin_redirect_url": URL}])
def test_one_key_alone_is_refused_naming_both(keys: dict[str, str]) -> None:
    """R-K42: one without the other is a mistake."""
    with pytest.raises(ValidationError, match=r"web_client_id and google\.signin_redirect_url"):
        Google.model_validate({"client_id": DESKTOP, **keys})


@pytest.mark.parametrize(
    "url",
    [
        "http://host.example.ts.net/google/callback",
        "https://host.example.ts.net/other",
        "https://host.example.ts.net/google/callback?next=x",
        "https:///google/callback",
    ],
)
def test_another_address_is_refused(url: str) -> None:
    """R-K42: only an https address whose path is the callback's."""
    with pytest.raises(ValidationError, match="signin_redirect_url"):
        Google(client_id=DESKTOP, web_client_id=WEB, signin_redirect_url=url)


def test_the_web_secret_is_needed_only_with_a_web_client() -> None:
    """R-9.10: without a Web client its secret is neither read nor missed."""
    store = SecretStore({"google_client_secret": "synthetic-desktop"})

    assert oauth_clients(store, DESKTOP, None).web is None
    with pytest.raises(ValueError, match=GOOGLE_WEB_CLIENT_SECRET):
        oauth_clients(store, DESKTOP, WEB)


def test_both_clients_hold_their_own_secret() -> None:
    """E-D695: each client signs in with its own secret."""
    store = SecretStore(
        {"google_client_secret": "synthetic-desktop", GOOGLE_WEB_CLIENT_SECRET: "synthetic-web"}
    )

    clients = oauth_clients(store, DESKTOP, WEB)

    assert clients.web is not None
    assert (clients.desktop.client_secret, clients.web.client_secret) == (
        "synthetic-desktop",
        "synthetic-web",
    )
