"""Contract checks for the offline R1 prototypes, not the production Runtime."""
import threading
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest

spec = spec_from_file_location("runtime_control_experiment",
                               Path(__file__).parents[1] / "scripts/runtime_control_experiment.py")
experiment = module_from_spec(spec)
spec.loader.exec_module(experiment)
Control, recover = experiment.Control, experiment.recover


@pytest.mark.parametrize("mode", ["A", "B"])
def test_control_preserves_notes_and_blocks_late_work(mode):
    c = Control(mode)
    try:
        c.submit("first note")
        assert c.accept("first")
        c.submit("pause", "correction", "pause")
        if mode == "B":
            assert c.stopped.wait(5)
        else:
            assert not c.stopped.is_set()
        assert not c.accept("late")
        assert c.calls == ["first"]
        assert c.results == {"first": "unknown", "late": "skipped"}
        assert c.notes == ["first note", "correction"]
        assert c.decisions == ["paused"]
        c.complete("first", "done")
        assert c.results["first"] == "done"
        assert not c.accept("after receipt")
    finally:
        c.close()


@pytest.mark.parametrize("mode", ["A", "B"])
def test_simultaneous_stop_and_accept_have_consistent_outcome(mode):
    for _ in range(20):
        c = Control(mode)
        barrier = threading.Barrier(2, timeout=5)

        def request_stop():
            barrier.wait()
            c.submit("cancel")

        try:
            t = threading.Thread(target=request_stop)
            t.start()
            barrier.wait()
            started = c.accept("racing")
            t.join(5)
            assert not t.is_alive()
            assert not c.accept("following")
            assert c.state == "cancelled"
            assert c.calls == (["racing"] if started else [])
            assert c.results["racing"] == ("unknown" if started else "skipped")
        finally:
            c.close()


@pytest.mark.parametrize("mode", ["A", "B"])
@pytest.mark.parametrize("command", ["pause", "cancel"])
def test_control_survives_writer_exit(mode, command):
    recover(mode, command)
