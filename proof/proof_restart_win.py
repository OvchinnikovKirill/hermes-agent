"""TEMPORARY wine2e proof driver for #132645 (never merges).

Real Windows processes: a host gateway on a temp default root while `active_profile` names `worker`,
then what `hermes update`'s Windows relaunch does for the profile-mapped host after the pause killed
it (`update_cmd_windows._relaunch_paused_gateways` -> `launch_detached_profile_gateway_restart`),
from an updater sitting on the sticky profile's home. Reads back who came up.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

# The runner's PM root (setup-pm's HERMES_HOME): the respawn re-enters Hermes through the install's
# bootstrap, which needs a committed dependency environment for its data root.
root = Path(os.environ["HERMES_HOME"])
worker = root / "profiles" / "worker"
worker.mkdir(parents=True, exist_ok=True)
for home in (root, worker):
    (home / "config.yaml").write_text("model:\n  default: x\n", encoding="utf-8")
(root / "active_profile").write_text("worker", encoding="utf-8")
(root / "logs").mkdir(exist_ok=True)
for k in [k for k in os.environ if k.upper() in ("HERMES_SUPERVISED_CHILD", "INVOCATION_ID", "HERMES_GATEWAY_PROFILE_PIN")]:
    os.environ.pop(k)
py = sys.executable


def pidfile(home):
    f = home / "gateway.pid"
    if not f.exists():
        return None
    raw = f.read_text(errors="replace").strip()
    try:
        return int(json.loads(raw)["pid"]) if raw.startswith("{") else int(raw)
    except (ValueError, KeyError):
        return None


def wait_for(pred, deadline_s):
    end = time.time() + deadline_s
    while time.time() < end:
        v = pred()
        if v:
            return v
        time.sleep(0.5)
    return None


import psutil  # noqa: E402

env = dict(os.environ, HERMES_HOME=str(root))
sys.path.insert(0, os.getcwd())
from hermes_cli._launchers import runtime_command  # noqa: E402
from hermes_constants import get_default_hermes_root  # noqa: E402

print("default root:", get_default_hermes_root(), "root:", root)
probe = subprocess.run(runtime_command(Path.cwd(), ["--version"]), env=env, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, timeout=300)
print("bootstrap probe:", probe.returncode, (probe.stdout + probe.stderr)[-400:])
if "pm repair" in probe.stdout + probe.stderr:
    rep = subprocess.run([py, "-m", "hermes_cli.main", "--profile", "default", "pm", "repair"], env=env,
                         capture_output=True, text=True, encoding="utf-8", errors="replace",
                         stdin=subprocess.DEVNULL, timeout=900)
    print("pm repair:", rep.returncode, (rep.stdout + rep.stderr)[-800:])
log = open(root / "logs" / "probe-host.log", "ab")
host = subprocess.Popen([py, "-m", "hermes_cli.main", "--profile", "default", "gateway", "run"],
                        env=env, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
# The venv python.exe is a launcher: the gateway process is its child, and gateway.pid names that one.
if not wait_for(lambda: pidfile(root) and psutil.pid_exists(pidfile(root)), 120):
    print((root / "logs" / "probe-host.log").read_text(errors="replace")[-3000:])
    print("RESULT " + json.dumps({"setup": "host gateway never came up"}))
    sys.exit(3)
old_pid = pidfile(root)
print("host up pid", old_pid, "launcher", host.pid)

os.environ["HERMES_HOME"] = str(worker)  # `hermes update` under the sticky profile
from hermes_cli.gateway import launch_detached_profile_gateway_restart  # noqa: E402

psutil.Process(old_pid).kill()  # the update's pause force-stops the gateway before the code swap
host.wait(timeout=60)
armed = launch_detached_profile_gateway_restart("default", old_pid)
print("relaunch armed:", armed)


def alive(pid):
    return bool(pid) and pid not in (host.pid, old_pid) and psutil.pid_exists(pid)


wait_for(lambda: alive(pidfile(root)) or alive(pidfile(worker)), 90)
time.sleep(10)
stdio = root / "logs" / "gateway-stdio.log"
tail = stdio.read_text(errors="replace")[-2000:] if stdio.exists() else ""
result = {
    "armed": armed,
    "host_back_on_root": alive(pidfile(root)),
    "worker_standalone": alive(pidfile(worker)),
    "refused_as_worker": "does not get a gateway of its own" in tail,
}
if result["host_back_on_root"]:
    result["root_gateway_argv_tail"] = psutil.Process(pidfile(root)).cmdline()[-5:]
print("STDIO-TAIL:\n" + tail)
print("RESULT " + json.dumps(result))
for pid in (pidfile(root), pidfile(worker)):
    if alive(pid):
        for p in [psutil.Process(pid), *psutil.Process(pid).children(recursive=True)]:
            try:
                p.kill()
            except psutil.Error:
                pass
sys.exit(0 if result["host_back_on_root"] else 1)
