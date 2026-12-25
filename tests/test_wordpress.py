"""The WordPress plugin and hook example send entries that SeeSee accepts."""

import json
import pathlib
import shutil
import subprocess

import pytest

from seesee.models import EmailLogRequest

HARNESS = pathlib.Path(__file__).parent / "wordpress_harness.php"

pytestmark = pytest.mark.skipif(shutil.which("php") is None, reason="needs PHP")


def _run(*args: str) -> dict:
    command = ["php", "-d", "display_errors=stderr", str(HARNESS), *args]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    assert not result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize("target", ["plugin", "hook"])
def test_sent_and_failed_mail_is_accepted(target: str) -> None:
    """The example used to send an empty recipient list for failures, which SeeSee refuses."""
    good, bad = _run(target)["sent"]
    assert good["url"] == bad["url"] == "https://s.example/api/v1/log"
    entry = EmailLogRequest(**good["body"])
    assert (entry.to, entry.subject, entry.status) == (["a@example.com"], "Hi", "sent")
    assert (entry.body_html, entry.body_text) == ("<p>Hello</p>", "Hello")
    entry = EmailLogRequest(**bad["body"])
    assert (entry.to, entry.status) == (["a@example.com"], "failed")
    assert entry.error_message == "SMTP connect() failed"
    assert entry.subject


def test_plugin_keeps_details_wordpress_drops_and_never_follows_a_redirect() -> None:
    good, _bad = _run("plugin")["sent"]
    assert good["body"]["from"] == "Shop <shop@example.com>"
    assert good["body"]["cc"] == ["cc@example.com"]
    assert good["redirection"] == 0


def test_plugin_can_leave_the_body_out() -> None:
    for entry in _run("plugin", "none")["sent"]:
        assert not {"body_html", "body_text"} & set(entry["body"])
    good, _bad = _run("plugin", "text")["sent"]
    assert good["body"]["body_text"] == "Hello"
    assert "body_html" not in good["body"]


def test_settings_are_cleaned() -> None:
    result = _run("plugin")
    assert result["kept_key"] == "ss_x"
    assert result["bad_url"] == ""
