"""Fakes for service tests: no real launchctl, plutil or lsof."""

from types import SimpleNamespace

from nicu.service.launchctl import AgentState, LaunchctlError


class FakeLaunchctl:
    def __init__(self, loaded=(), bootstrap_failures=0, print_error=False):
        self.loaded = {k: 0 for k in loaded}
        self.calls = []
        self.bootstrap_failures = bootstrap_failures
        self.print_error = print_error

    def bootstrap(self, plist):
        self.calls.append(("bootstrap", plist.name))
        if self.bootstrap_failures > 0:
            self.bootstrap_failures -= 1
            raise RuntimeError("launchctl bootstrap failed")
        self.loaded[plist.name.removesuffix(".plist")] = 0

    def bootout(self, label):
        self.calls.append(("bootout", label))
        self.loaded.pop(label, None)

    def print(self, label):
        if self.print_error:
            raise LaunchctlError("launchctl print failed")
        if label in self.loaded:
            return AgentState(loaded=True, last_exit_code=self.loaded[label])
        return None


class Runner:
    def __init__(self, lsof_out="", lint_ok=True, lsof_rc=0, lsof_err="", lsof_raises=None):
        self.lsof_rc = lsof_rc
        self.lsof_err = lsof_err
        self.lsof_raises = lsof_raises
        self.argvs = []
        self.lsof_out = lsof_out
        self.lint_ok = lint_ok

    def __call__(self, argv):
        self.argvs.append(list(argv))
        if argv[0] == "/usr/bin/plutil":
            return SimpleNamespace(returncode=0 if self.lint_ok else 1, stdout="")
        if argv[0] == "/usr/sbin/lsof":
            if self.lsof_raises:
                raise self.lsof_raises
            return SimpleNamespace(returncode=self.lsof_rc, stdout=self.lsof_out,
                                   stderr=self.lsof_err)
        raise AssertionError(argv)


LSOF_OK = ("COMMAND PID USER FD TYPE DEVICE SIZE/OFF NODE NAME\n"
           "Python 1 u 5u IPv4 0x1 0t0 TCP 127.0.0.1:8000 (LISTEN)\n")
LSOF_BAD = LSOF_OK.replace("127.0.0.1", "*")
