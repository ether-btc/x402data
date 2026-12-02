import sys


def _offline(event, args):
    if event.startswith("socket.") or event in {
        "subprocess.Popen", "os.system", "os.exec", "os.posix_spawn",
    }:
        raise AssertionError(f"offline test attempted {event}")


sys.addaudithook(_offline)
