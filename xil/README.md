# xil: the exploration platform

One scenario format, one set of judges, many worlds. The architecture is in `docs/platform/ARCHITECTURE.md`.

## Start

```bash
pip install -r xil/requirements.txt
make -f xil/engine/lockstep/Makefile all ecus        # Linux: engine libraries and ECU programs
python -m xil doctor                                 # what this computer can do
python -m xil explore --world xil/profiles/zonal_vehicle/worlds/sil.yaml --state state --settle-ms 6000 --forever
```

As a container: `docker compose -f docker/docker-compose.explore.yml up -d --build`.
Every night: `.github/workflows/explore-nightly.yml`.

## Commands

| Command | Does |
|---|---|
| `run <scenario...> --world <file> [--store dir] [--json]` | run scenarios and judge them |
| `explore --world <file> --state <dir> --minutes n \| --runs n \| --forever` | search for failures; `--workers`, `--seed`, `--seeds <folder>`, `--settle-ms`, `--window-ms`, `--futures n`, `--max-state-mb n` |
| `replay <run folder>` | judge a stored run again |
| `compare <run a> <run b>` | first state difference and signals outside tolerance |
| `shrink <scenario> --world <file>` | smallest scenario with the same failure |
| `import <old files> --out <dir>` | old SIL, HIL and PIL scenarios |
| `console --state <dir> [--port n]` | web console |
| `doctor` | check tools, packages, programs and targets |

Exit codes: 0 pass, 1 fail (or findings), 2 usage error, 3 inconclusive or not applicable.

## How a campaign works

- Scenarios come from seed files first, then from mutated corpus entries, sometimes from nothing.
- Actions happen after the start-up time (`--settle-ms`; a profile may give it as `settle_ms`).
- A scenario with a new behaviour feature joins the corpus.
- A failing scenario runs a second time. It becomes a finding when it fails again. A different result on a
  reproducible world is a finding of its own. A failure that does not repeat on wall-clock time is counted as
  `unconfirmed` and its scenario is kept in `unconfirmed/`.
- A new finding is shrunk; with `--minutes` shrinking ends at most five minutes after the time is up, and what
  is left is shrunk by the next session. A worker that hangs, dies or raises is replaced and the scenario is a finding of kind `engine`.
- Ctrl-C or SIGTERM stops cleanly; the same command continues. A second signal does not wait for runs in flight.
- The same seed with one worker gives the same sequence of scenarios, also across a stop and a continue.

## Kept worlds (`--futures`)

With `--futures n` a worker runs the system up to an instant, keeps the whole world (programs, plant, judges,
features, trace hash) and continues `n` scenarios from there. They share their start: that of a corpus entry up to a
random instant, or only the start-up time. It needs an engine with capability `branch`; without it every scenario
runs from zero and `branching.off` in `status.json` says why. The default is 0 (off).

- A run from a kept world gives the same trace hash, verdicts and features as a run from zero.
- A failure from a kept world whose signature is not yet a finding runs again from zero; only that plain run is
  recorded, and a finding is a plain scenario. A repeat of a known finding is only counted. The last run of every 5th
  kept world is also run from zero (`branching.verified`, `branching.mismatches`); a different result is a finding
  of kind `not_reproducible`.
- Runs from a kept world are not written to the run store.
- A kept world that fails gives its scenarios back to run from zero; after 5 in a row branching is switched off.
- The same seed need not give the same scenarios across a stop and a continue.

Programs built with code edges (`make -f xil/engine/lockstep/Makefile ecus-edges`) add one feature per edge and
hit count class (`edge:<node>:<index>:<class>`); point `XIL_ECUS` at them.

## Size of the state folder (`--max-state-mb`)

With a limit the campaign trims every 30 s and when it ends: `history.jsonl` is thinned and the oldest
`unconfirmed/` files go (each may use a tenth of the limit), then whole runs leave `store/`, those without a stream
first, then the oldest. Each finding keeps the trace of its scenario and its newest trace. `corpus/`, `coverage.json`
and `findings/` are never removed; if they alone pass the limit, `state_over_limit` in `status.json` is true. Between
two checks the folder may grow past the limit. Without the option it grows without bound.

## State folder (contract)

Files are replaced atomically; readers may read them at any time.

| Path | Content |
|---|---|
| `status.json` | `xil.status/1`, rewritten every few seconds |
| `history.jsonl` | one row per status write: `updated`, `runs`, `runs_per_minute`, `simulated_hours`, `speed`, `corpus`, `features`, `findings` |
| `coverage.json` | `xil.coverage/1`: `features` (name to `first_run`, `count`), `groups` (prefix to number), `growth` (`run`, `simulated_h`, `features`) |
| `corpus/<scenario id>.yaml` | scenarios that showed something new |
| `corpus.json` | features and use count per corpus entry; without it the entries are run again |
| `findings/<signature hash>/finding.json` | `xil.finding/1`, see below |
| `findings/<signature hash>/scenario.yaml` | the shrunk scenario (the original until shrinking is done) |
| `findings/<signature hash>/original.yaml` | the scenario as found |
| `store/` | run store (`xil.record.store.RunStore`): failing runs with their stream |
| `campaign.json` | what a continued campaign needs: counters, waiting scenarios, random state |
| `unconfirmed/<scenario id>.json` | failures that did not repeat |

`status.json`: `schema`, `state` (`running`, `stopping`, `stopped`), `world`, `manifest`, `seed`, `started`,
`updated`, `runs`, `runs_per_minute` and `speed` (simulated seconds per second, both of this session),
`simulated_hours`, `recording`, `corpus` (entries), `counts` (`pass`, `fail`, `inconclusive`, `not_applicable`,
`unconfirmed`, `engine`), `branching` (`futures`, `off`, `kept_states`, `branched_runs`, `verified`, `mismatches`,
`failures`), `state_limit_mb`, `state_mb` (0 without a limit), `state_over_limit`, `workers` (list of `id`, `pid`, `cpu`, `state`, `scenario`, `since_s`, `runs`),
`coverage` (`features`, `groups`, last 200 `growth` points), `findings` (list of `id`, `signature`, `kind`, `count`,
`first_run`, `shrunk`, `steps`).

`finding.json`: `id`, `signature`, `kind` (`failure`, `not_reproducible`, `engine`), `count`, `first_run`,
`first_seen`, `original_id`, `scenario_id`, `shrunk`, `shrink_runs`, `steps`, `command`, `world`, `message`;
for failures also `oracle`, `requirement`, `t_us`, `bindings`, `trace_hash`.

## Known findings

`python -m xil.explore.report --state <dir> --known <file>` prints a summary and fails for findings the list does
not name. The vehicle's list is `xil/profiles/zonal_vehicle/known-findings.yaml`: rows of `signature` and `reason`.
