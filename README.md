# batbench

Laptop battery discharge tester for the Linux terminal. It drains the battery under a repeatable load, measures what
the battery really delivers, and tells you whether the percentage in your panel can be trusted.

One Python file. No dependencies, no root, no daemon.

> **Status: alpha.** It works and is tested, but it has met only a few real laptops so far, and the report format may
> still change. Reports from other machines are very welcome.

## Install

```sh
install -Dm755 batbench ~/.local/bin/batbench
batbench demo      # sample report from simulated data
```

Needs Linux and Python 3.8+. `systemd-inhibit` (blocks suspend) and `busctl` (brightness) are used if present.

## Use

```sh
batbench info                          # what the battery gauge claims
batbench check                         # will a test run undisturbed here?
batbench test --load 15W               # charge to 100%, start, unplug
batbench test --load 15W --pulse 20 --brightness 50 --label "old battery"
batbench test --exec 'glmark2'         # your own workload, looped
batbench resistance                    # internal resistance in about 4 minutes
batbench list
batbench report --html report.html
batbench compare 1 2 --html diff.html
batbench export --output data.csv
```

During a test: `q` stops, `m` adds a mark.

| `--load` | Meaning |
|---|---|
| `idle` | no added load (default) |
| `light`, `medium`, `heavy` | 10%, 35%, 100% CPU |
| `40%` | any CPU percentage |
| `15W` | adjusts CPU load to hold the battery at constant power; best for before/after comparisons |

## How it measures

- Power (or current) is integrated over time and compared with the charge used. Coulomb-counting batteries
  (`charge_*` in sysfs) are judged in Ah, the others in Wh.
- If the battery runs out completely, the delivered energy is used directly.
- Every reading is synced to disk, so a sudden power loss does not lose the test. `batbench report` still works.
- Suspend and stalls are detected and left out, and so are readings taken while charging or with impossible values
  (plugging the charger in often produces a few).
- If the percentage jumps several points in one reading with no energy behind it, the report says so and the jump is
  not counted towards the capacity. If it drops to 0% that way, the full runtime is given up to that point, since the
  laptop shuts down there. A sudden fall that is fast for this battery, not just a few points, is reported
  as a possible weak cell.
- `--pulse` alternates 25 s of rest with 25 s of full CPU and computes ΔV/ΔI.

## Limits

- Alpha: tested against simulated batteries and on one real laptop so far, not yet on a range of them.
- Readings come from the battery's own sensors. A wrong current sensor gives a wrong result.
- A run of 10 to 40 points is only a rough estimate; 80 points or more is reliable. Best is 100% to 5%.
- Resistance includes slow polarisation, so it is higher than a 1 kHz meter shows. Use it to compare with itself.
- Constant power cannot go below the laptop's idle draw.

## Safety

The test stops at 5% charge or 60 °C by default. `--stop-at 0` runs until the machine dies: close your work first.
UPower may shut the laptop down earlier; `batbench check` tells you. Deep discharges wear the battery, so a full
test every few months is plenty.

## Files

Runs are JSON lines in `~/.local/share/batbench/runs/`. They hold the laptop model, CPU, kernel, your label and the
`--exec` command, but no serial numbers.

## Tests

```sh
python3 -m unittest discover tests
```

## License

GPL-3.0-or-later. See [LICENSE](LICENSE).
