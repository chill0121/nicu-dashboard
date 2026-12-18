from types import SimpleNamespace

import pytest

from nicu.service.launchctl import LaunchctlError, RealLaunchctl

SAMPLE = """pfx.pipeline = {
\tstate = not running
\tlast exit code = 3
}
"""


class Rec:
    def __init__(self, rc=0, out=""):
        self.calls, self.rc, self.out = [], rc, out

    def __call__(self, argv):
        self.calls.append(argv)
        return SimpleNamespace(returncode=self.rc, stdout=self.out, stderr="")


def test_argv_exact():
    r = Rec()
    lc = RealLaunchctl(r, uid=501)
    from pathlib import Path

    lc.bootstrap(Path("/x/pfx.web.plist"))
    lc.bootout("pfx.web")
    lc.print("pfx.web")
    assert r.calls == [
        ["/bin/launchctl", "bootstrap", "gui/501", "/x/pfx.web.plist"],
        ["/bin/launchctl", "bootout", "gui/501/pfx.web"],
        ["/bin/launchctl", "print", "gui/501/pfx.web"],
    ]


def test_print_parses_exit_code():
    st = RealLaunchctl(Rec(out=SAMPLE), uid=1).print("pfx.pipeline")
    assert st.loaded and st.last_exit_code == 3
    st = RealLaunchctl(Rec(out="last exit code = (never exited)"), uid=1).print("l")
    assert st.loaded and st.last_exit_code is None


def test_print_113_is_not_loaded_other_errors_raise():
    assert RealLaunchctl(Rec(rc=113), uid=1).print("l") is None
    with pytest.raises(LaunchctlError):
        RealLaunchctl(Rec(rc=1), uid=1).print("l")
