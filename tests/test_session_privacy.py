import importlib.util
import io
import json
import subprocess
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

module = importlib.util.spec_from_file_location('privacy', Path(__file__).resolve().parents[1] / 'uu-screen-privacy.py')
privacy = importlib.util.module_from_spec(module)
module.loader.exec_module(privacy)


class EndSimulation(BaseException):
    pass


class PrivacyTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        self.snapshot = folder / 'auto-gamma.json'
        self.marker = folder / 'uu-connected'
        self.bad_query = subprocess.CalledProcessError(1, 'pw-dump')

    def simulate(self, polls, lock_failures=0):
        clock = [0]
        events = []
        polls = iter(polls)

        def connected():
            try:
                state = next(polls)
            except StopIteration:
                raise EndSimulation
            if isinstance(state, Exception):
                raise state
            return state

        def lock():
            nonlocal lock_failures
            events.append(('lock', clock[0]))
            if lock_failures:
                lock_failures -= 1
                raise RuntimeError('lock pending')

        def restore(*args, **kwargs):
            events.append(('restore', clock[0]))

        def black(*args, **kwargs):
            events.append(('black', clock[0]))

        with patch.multiple(privacy, uu_connected=connected, lock_desktop=lock, restore=restore, blackout=black, SESSION=self.marker, AUTO_STATE=self.snapshot, time=SimpleNamespace(monotonic=lambda: clock[0], sleep=lambda n: clock.__setitem__(0, clock[0]+n))), self.assertRaises(EndSimulation), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            privacy.watch_sessions()
        return events

    def test_idle_start(self):
        self.assertEqual(self.simulate([False]*8), [])

    def test_disconnect_is_debounced_and_graph_failures_are_unknown(self):
        polls = [True,False,False,True,False,False,self.bad_query]+[False]*8
        self.assertEqual(self.simulate(polls), [('black',0), ('lock',10), ('restore',10)])
        self.assertFalse(self.marker.exists())

    def test_failed_lock_retries_before_restoring(self):
        self.assertEqual(self.simulate([True]+[False]*10, lock_failures=2), [('black',0),('lock',4),('lock',5),('lock',6),('restore',6)])

    def test_reconnect_during_lock_and_later_disconnect(self):
        self.assertEqual(self.simulate([True]+[False]*4+[True,True]+[False]*8), [('black',0),('lock',4),('black',4),('lock',8),('restore',8)])

    def test_still_connected_and_daemon_restart(self):
        self.assertEqual(self.simulate([True]*10), [('black',0),('black',8)])
        self.assertTrue(self.marker.exists())
        self.assertEqual(self.simulate([False]*9), [('lock',3),('restore',3)])

    def test_monitors_added_black_and_unplugged_then_replugged(self):
        monitor1, monitor2 = ['HDMI-1','a','b','c'], ['HDMI-2','d','e','f']
        layout = [(monitor1,0,True),(monitor2,1,False)]
        original1, original2 = [[0,10],[0,20],[0,30]], [[0,12],[0,22],[0,32]]
        zero = [[0,0] for _ in range(3)]
        tables = {0:original1,1:original2}
        def write(serial, crtc, rgb):
            self.assertTrue(self.snapshot.is_file())
            tables[crtc] = rgb
        with patch.multiple(privacy,monitors=lambda: (1,layout),read_gamma=lambda serial,crtc: tables[crtc],write_gamma=write), redirect_stdout(io.StringIO()):
            privacy.blackout('all',self.snapshot,True)
            self.assertEqual(tables,{0:zero,1:zero})
            third = (['DP-1','g','h','i'],2,False)
            layout.append(third)
            tables[2]=zero
            privacy.blackout('all',self.snapshot,True)
            self.assertEqual(len(json.loads(self.snapshot.read_text())),3)
            unplugged = layout.pop(1)
            privacy.restore(self.snapshot,True)
            self.assertEqual(tables[0],original1)
            self.assertEqual([x['monitor'] for x in json.loads(self.snapshot.read_text())],[monitor2])
            layout.append(unplugged)
            privacy.restore(self.snapshot,True)
            self.assertEqual(tables,{0:original1,1:original2,2:zero})
            self.assertFalse(self.snapshot.exists())


if __name__ == "__main__":
    unittest.main()
