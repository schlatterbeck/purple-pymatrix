"""Single sign-on through the real plugin: the harness plays libpurple's user interface (it prints the address a
browser should open), the test plays the browser."""
from test_plugin_rooms import eventually, harness, installed_plugin  # noqa: F401


def test_signing_in_with_the_browser_and_staying_signed_in(synapse, harness):
    user = "@plugin-sso:localhost"
    h = harness(user, password="")
    uri = h.wait_for(lambda l: l[0] == "URI", "the address for the browser")
    dialog = h.wait_for(lambda l: l[0] == "REQUEST" and "Sign in with your browser" in l[1], "the sign-in dialog")
    assert uri[1] in dialog[2] and dialog[3] == "Open it again|Cancel"

    synapse.sign_in_with_browser(uri[1], "plugin-sso")
    h.ready()
    h.wait_for(lambda l: l[0] == "REQUESTCLOSED", "the dialog to close")
    h.stop()

    # The saved session is used from now on: no browser.
    again = harness(user, password="")
    again.ready()
    assert again.kind("URI") == []
    again.stop()


def test_the_sign_in_page_can_be_opened_again_and_the_sign_in_cancelled(synapse, harness):
    h = harness("@plugin-sso-cancel:localhost", password="")
    h.wait_for(lambda l: l[0] == "URI", "the address for the browser")
    h.wait_for(lambda l: l[0] == "REQUEST" and "Sign in with your browser" in l[1], "the sign-in dialog")
    h.command("answer 0")  # open it again
    eventually(lambda: h.kind("URI"), lambda uris: len(uris) == 2, "the address a second time")
    assert h.kind("URI")[0] == h.kind("URI")[1]
    eventually(lambda: h.kind("REQUEST"), lambda dialogs: len(dialogs) == 2, "the dialog again")
    h.command("answer 1")  # cancel
    h.wait_for(lambda l: "cancelled" in " ".join(l), "the failure")
