"""Run: python3 -m unittest discover tests"""
import importlib.machinery
import importlib.util
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest

TOOL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "batbench")
sys.dont_write_bytecode = True
loader = importlib.machinery.SourceFileLoader("batbench", TOOL)
spec = importlib.util.spec_from_loader("batbench", loader)
bb = importlib.util.module_from_spec(spec)
loader.exec_module(bb)


def put(d, **kw):
    os.makedirs(d, exist_ok=True)
    for k, v in kw.items():
        tmp = os.path.join(d, "." + k)
        with open(tmp, "w") as f:
            f.write(str(v) + "\n")
        os.replace(tmp, os.path.join(d, k))


def battery(root, name="BAT0", **kw):
    base = dict(type="Battery", present=1, status="Discharging", voltage_min_design=11400000, voltage_now=11800000,
                energy_full_design=57000000, energy_full=50000000, energy_now=50000000, power_now=10000000,
                capacity=100, cycle_count=321, manufacturer="ACME", model_name="X1")
    base.update(kw)
    put(os.path.join(root, name), **{k: v for k, v in base.items() if v is not None})


def make_run(watts=10.0, full=50.0, design=57.0, start=100.0, stop=5.0, reason="target", basis="energy", vnom=11.4,
             v=11.4, dt=10.0, gap_at=None, real=None):
    """`real`: Wh truly held when the gauge thinks it holds `full`."""
    info = dict(name="BAT0", basis=basis, vnom=vnom, cells=3, full=full, design=design, cycles=None)
    run = dict(id="x", path="", meta=dict(interval=dt, batteries={"BAT0": info}, load="idle", started="2026", system={}),
               samples=[], events=[], end={"reason": reason} if reason else None)
    t, soc = 0.0, start
    while soc >= stop:
        run["samples"].append(dict(t=t, d=0, b={"BAT0": dict(s="Discharging", e=soc * full / 100, f=full, p=watts,
                                                            i=watts / v, v=v, c=soc)}))
        step = dt
        if gap_at and soc < gap_at:
            step, gap_at = 3600.0, None
        t += step
        soc -= watts * dt / 3600 / (real or full) * 100
    return run


class Analysis(unittest.TestCase):
    def test_energy_capacity(self):
        a = bb.analyse(make_run())
        self.assertAlmostEqual(a["est"], 50, delta=0.1)
        self.assertAlmostEqual(a["health"], 50 / 57 * 100, delta=0.2)
        self.assertEqual(a["batteries"]["BAT0"]["method"], "high")

    def test_wrong_gauge_is_exposed(self):
        a = bb.analyse(make_run(real=35))
        self.assertAlmostEqual(a["est"], 35, delta=0.1)
        self.assertTrue(any("calibration" in t for _, t in a["findings"]))

    def test_charge_gauge_uses_coulombs(self):
        # 50 Wh nominal = 4.386 Ah; at a true 12 V the drain is watts/12 amps.
        a = bb.analyse(make_run(basis="charge", v=12.0, real=50 * 12 / 11.4))
        self.assertAlmostEqual(a["est"], 50, delta=0.1)

    def test_partial_run(self):
        self.assertEqual(bb.analyse(make_run(start=60, stop=45))["batteries"]["BAT0"]["method"], "low")
        self.assertIsNone(bb.analyse(make_run(start=60, stop=55))["health"])

    def test_gap_is_left_out(self):
        a = bb.analyse(make_run(gap_at=50))
        self.assertEqual(a["gaps"], 1)
        self.assertAlmostEqual(a["est"], 50, delta=0.2)

    def test_power_loss_counts_as_empty(self):
        a = bb.analyse(make_run(stop=3, reason=None))
        self.assertEqual(a["batteries"]["BAT0"]["method"], "direct")
        self.assertAlmostEqual(a["est"], 48.5, delta=0.3)

    def test_early_collapse(self):
        a = bb.analyse(make_run(stop=30, reason=None))
        self.assertTrue(any(lv == "bad" and "abruptly" in t for lv, t in a["findings"]))

    def test_cliff(self):
        s = [(i * 10.0, 50.0 if i < 20 else 38.0) for i in range(40)]
        c = bb.find_cliffs(s, 32)
        self.assertEqual(len(c), 1)
        self.assertEqual((c[0]["from"], c[0]["to"]), (50.0, 38.0))
        self.assertEqual(bb.find_cliffs([(i * 10.0, 100 - i * 0.3) for i in range(300)], 32), [])

    def test_charger_glitch_at_end_is_left_out(self):
        # As logged by a real ideapad: 0% one reading before the plug-in, then "Charging" at -471 W.
        clean = bb.analyse(make_run())
        r = make_run()
        last = r["samples"][-1]
        b = dict(last["b"]["BAT0"], c=0.0, e=0.0)
        r["samples"].append(dict(t=last["t"] + 10, d=0, b={"BAT0": b}))
        r["samples"].append(dict(t=last["t"] + 20, d=0, b={"BAT0": dict(b, s="Charging", p=-471.0, i=-64.0)}))
        a = bb.analyse(r)
        self.assertEqual(a["reason"], "ac")
        self.assertEqual(a["dropped"], 1)
        self.assertAlmostEqual(a["p_mean"], 10.0, delta=0.01)
        self.assertAlmostEqual(a["est"], clean["est"], delta=0.1)
        self.assertTrue(any("jumped" in t for _, t in a["findings"]))

    def test_impossible_power_is_left_out(self):
        r = make_run()
        r["samples"][50]["b"]["BAT0"]["p"] = 5000.0
        a = bb.analyse(r)
        self.assertEqual(a["dropped"], 1)
        self.assertLess(a["p_max"], 11)

    def test_jump_is_left_out_of_capacity(self):
        r = make_run(real=35)
        for s in r["samples"]:
            if s["b"]["BAT0"]["c"] < 20:
                s["b"]["BAT0"]["c"] -= 10
        a = bb.analyse(r)
        self.assertAlmostEqual(a["est"], 35, delta=0.2)
        self.assertEqual(len(a["batteries"]["BAT0"]["jumps"]), 1)
        found = [t for _, t in a["findings"] if "jumped" in t or "within a minute" in t]
        self.assertEqual(len(found), 1)  # reported once, not again as a cliff

    def test_no_cliff_on_small_battery_under_load(self):
        # 6 Wh at 11 W: about 4 points a minute, smoothly; the old fixed bar of 4 cried wolf.
        s = [(i * 5.0, 99 - i * 0.33 + (0.4 if i % 12 < 6 else 0)) for i in range(280)]
        self.assertEqual(bb.find_cliffs(s, 17), [])
        s = [(t, c - (15 if t > 700 else 0)) for t, c in s]
        self.assertEqual(len(bb.find_cliffs(s, 17)), 1)

    def test_run_in_progress_is_not_cut_off(self):
        r = make_run(stop=60, reason=None)
        with tempfile.TemporaryDirectory() as d:
            log = bb.Log(os.path.join(d, "run.jsonl"))
            for rec in [dict(r["meta"], k="meta")] + [dict(x, k="s") for x in r["samples"]]:
                log.put(rec)
            a = bb.analyse(bb.load_run(log.path))
            self.assertEqual(a["reason"], "running")
            self.assertFalse(any("abruptly" in t for _, t in a["findings"]))
            log.f.close()  # the writer is gone without an end record: the power went out
            a = bb.analyse(bb.load_run(log.path))
            self.assertIsNone(a["reason"])
            self.assertTrue(any("abruptly" in t for _, t in a["findings"]))

    def test_runtime_ends_where_the_gauge_drops_to_zero(self):
        r = make_run(stop=10)
        last = r["samples"][-1]
        r["samples"].append(dict(t=last["t"] + 10, d=0, b={"BAT0": dict(last["b"]["BAT0"], c=0.0, e=0.0)}))
        a = bb.analyse(r)
        self.assertAlmostEqual(a["empty_at"], 10, delta=0.1)
        self.assertAlmostEqual(a["runtime_full"], 50 / 10 * 0.9 * 3600, delta=60)

    def test_regauging_is_no_cliff(self):
        r = make_run()
        for k, s in enumerate(r["samples"]):
            x = s["b"]["BAT0"]
            x["c"] -= 2.2 * min(2, max(0, k - 4))
            x["e"] = x["c"] * x["f"] / 100
        self.assertTrue(any("within a minute" in t for _, t in bb.analyse(r)["findings"]))
        r["events"] = [{"k": "gauge", "t": r["samples"][5]["t"], "battery": "BAT0", "from": 50, "to": 52}]
        a = bb.analyse(r)
        self.assertFalse(any("within a minute" in t for _, t in a["findings"]))

    def test_empty_run(self):
        r = make_run()
        r["samples"] = []
        bb.print_report(r, bb.analyse(r))

    def test_demo_resistance_and_html(self):
        recs = list(bb.demo_records())
        run = dict(id="demo", meta=recs[0], samples=[r for r in recs if r["k"] == "s"], events=[], end=recs[-1])
        run["meta"]["label"] = "<script>x"
        a = bb.analyse(run)
        self.assertAlmostEqual(bb.avg_resistance(a)["BAT0"][0], 210, delta=4)
        self.assertTrue(a["cliffs"])
        h = bb.html_report([(run, a)])
        self.assertNotIn("<script>", h)
        self.assertNotIn("<script>", bb.html_report([(run, a), (run, a)]))


class Hardware(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.old, bb.SYSFS = bb.SYSFS, self.tmp.name
        self.addCleanup(lambda: setattr(bb, "SYSFS", self.old))

    def test_charge_driver_and_negative_current(self):
        battery(self.tmp.name, energy_full=None, energy_now=None, energy_full_design=None, power_now=None,
                charge_full=4000000, charge_now=2000000, charge_full_design=5000000, current_now=-1000000)
        p = bb.batteries()[0]
        i = bb.static_info(p)
        r = bb.read_battery(p, i)
        self.assertAlmostEqual(i["design"], 57.0)
        self.assertAlmostEqual(r["p"], 11.8)
        self.assertAlmostEqual(r["c"], 50.0)

    def test_mouse_battery_ignored(self):
        battery(self.tmp.name)
        battery(self.tmp.name, "hidpp_battery_0", scope="Device")
        self.assertEqual(len(bb.batteries()), 1)

    def test_no_power_sensor(self):
        battery(self.tmp.name, power_now=0)
        s = bb.Sampler(bb.batteries())
        self.assertNotIn("p", s.read(0)["BAT0"])
        battery(self.tmp.name, power_now=0, energy_now=49900000)
        r = s.read(36)["BAT0"]
        self.assertAlmostEqual(r["p"], 10.0, places=2)
        self.assertEqual(r["x"], 1)

    def test_ac_detection(self):
        battery(self.tmp.name, status="Not charging")
        put(os.path.join(self.tmp.name, "AC"), type="Mains", online=1)
        self.assertFalse(bb.on_battery(bb.batteries()))
        put(os.path.join(self.tmp.name, "AC"), online=0)
        self.assertTrue(bb.on_battery(bb.batteries()))


class Controller(unittest.TestCase):
    def test_holds_target_on_steep_lagging_plant(self):
        for gain in (25.0, 80.0, 200.0):
            load = bb.Load("15W")
            shown = [6.0] * 3  # sensor lags by 10 s
            for _ in range(600):
                load.control(shown[0], 5)
                shown = shown[1:] + [6 + gain * load.duty]
            self.assertAlmostEqual(shown[-1], 15, delta=0.5)


class Live(unittest.TestCase):
    """The real program against a fake sysfs that drains in seconds."""

    def drive(self, args, plug=None, kill=None, glitch=False):
        with tempfile.TemporaryDirectory() as d:
            sysfs = os.path.join(d, "ps")
            battery(sysfs)
            stop = threading.Event()

            def drain():
                e = 50.0
                t0 = time.time()
                while not stop.wait(0.2):
                    e = max(1.0, e - 2.0)
                    st = "Charging" if plug and time.time() - t0 > plug else "Discharging"
                    if glitch and st == "Charging":
                        if e > 0:  # the plug-in flashes 0% before the status changes, then reads nonsense
                            e = 0.0
                            put(os.path.join(sysfs, "BAT0"), energy_now=0)
                            time.sleep(0.5)
                        put(os.path.join(sysfs, "BAT0"), energy_now=0, status=st, power_now=471000000)
                        continue
                    put(os.path.join(sysfs, "BAT0"), energy_now=int(e * 1e6), status=st)
            th = threading.Thread(target=drain)
            th.start()
            env = dict(os.environ, BATBENCH_SYSFS=sysfs, XDG_DATA_HOME=d, LANG="C.UTF-8")
            env.pop("LC_ALL", None)
            try:
                p = subprocess.Popen([sys.executable, TOOL] + args, env=env, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True)
                if kill:
                    time.sleep(kill[0])
                    p.send_signal(kill[1])
                out, err = p.communicate(timeout=40)
            finally:
                stop.set()
                th.join()
            self.assertNotIn("Traceback", err)
            r = subprocess.run([sys.executable, TOOL, "report", "--json"], env=env, capture_output=True, text=True)
            return json.loads(r.stdout) if r.stdout else None, out

    def test_stops_at_target(self):
        r, _ = self.drive(["test", "--interval", "1", "--stop-at", "20", "--load", "20%"])
        self.assertEqual(r["result"]["reason"], "target")
        self.assertLessEqual(r["result"]["soc1"], 20)

    def test_stops_when_plugged_in(self):
        r, _ = self.drive(["test", "--interval", "1"], plug=2)
        self.assertEqual(r["result"]["reason"], "ac")

    def test_charger_glitch_is_not_the_target(self):
        r, _ = self.drive(["test", "--interval", "1"], plug=2, glitch=True)
        self.assertEqual(r["result"]["reason"], "ac")
        self.assertLess(r["result"]["p_max"], 100)

    def test_ctrl_c(self):
        r, out = self.drive(["test", "--interval", "1"], kill=(3, signal.SIGINT))
        self.assertEqual(r["result"]["reason"], "user")
        self.assertIn("Saved", out)

    def test_survives_kill_9(self):
        r, _ = self.drive(["test", "--interval", "1", "--load", "heavy"], kill=(3, signal.SIGKILL))
        self.assertIsNone(r["result"]["reason"])
        self.assertGreater(r["result"]["samples"], 0)


if __name__ == "__main__":
    unittest.main()
