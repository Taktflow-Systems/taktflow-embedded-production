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
| `explore --world <file> --state <dir> --minutes n \| --runs n \| --forever` | search for failures; `--workers`, `--seed`, `--seeds <folder>`, `--settle-ms`, `--window-ms`, `--futures n`, `--max-state-mb n`, `--allow-wall-clock`, `--allow-hardware` |
| `replay <run folder>` | judge a stored run again; exit 1 and the differences when verdicts or trace hash changed |
| `compare <run a> <run b>` | first state difference and signals outside tolerance |
| `shrink <scenario> --world <file>` | smallest scenario with the same failure |
| `import <old files> --out <dir>` | old SIL, HIL and PIL scenarios |
| `console --state <dir> [--port n]` | web console |
| `doctor` | check tools, packages, programs and targets |

Exit codes: 0 pass, 1 fail (or findings), 2 usage error, 3 inconclusive or not applicable.

## Stand-ins and absence checks

Some worlds replay or play nodes (`stand-ins`). A verdict that needs what they send is `not_applicable`. An absence
check passes because something did not appear, so it would pass about a node that never runs:

- `frame_absent` speaks of its message. `no_dtc` speaks of every node, so with any stand-in it is `not_applicable`.
- A row of `expect`, and a standing rule, may say what it is about: `about: [cvc, Brake_Fault]` (node or message
  names; a message belongs to its sender). A pass about a stand-in is then `not_applicable`; so `no_dtc` with
  `about: [cvc, fzc, rzc]` still passes where only the other nodes are stand-ins. Unknown names are refused.
- `node_alive` judges the nodes that run a program and names the stand-ins it did not judge.

The world reads `about` of a scenario row itself: a profile gets the row without it and returns its standing judges
followed by one judge per row.

## Rules of the zonal vehicle

`profiles/zonal_vehicle/rules.yaml` judges what `docs/safety/design/safety-decisions.md` decides. Beside the kinds for
reactions, bounds and states there are:

- `approach`: an obstacle that appeared at least the braking distance of the speed away must not be reached.
- `until_released`: after a trigger a value holds until a driver input was released once.
- `minus_curve` in a condition: compares with a distance that follows a signal (the braking distance).

`plant.brake_supply` takes the supply of the brake servo away. In YAML the argument needs quotes,
`with: {"on": false}`, because a bare `on` is read as true.

## Restart and summary on wall-clock time

`node.restart` takes `reset: <cause>` in the lockstep and the wall-clock engine alike: the program starts again with
the environment its node option `restart_env` gives that cause. Unknown causes are refused. A real board takes no
cause. On Linux `node.kill` and `node.freeze` also reach the processes a node program started; they can outlive an
engine process that is itself killed. The wall-clock engine writes a last timing summary when the run ends.

## How a campaign works

- Scenarios come from seed files first, then from mutated corpus entries, sometimes from nothing.
- Actions happen after the start-up time (`--settle-ms`; a profile may give it as `settle_ms`).
- A scenario with a new behaviour feature joins the corpus.
- A failing scenario runs a second time. It becomes a finding when it fails again. A different result on a
  reproducible world is a finding of its own. A failure that does not repeat on wall-clock time is counted as
  `unconfirmed` and its scenario is kept in `unconfirmed/`.
- A new finding is shrunk; with `--minutes` shrinking ends at most five minutes after the time is up, and what
  is left is shrunk by the next session. While there are scenarios to run, shrinking takes at most half of the
  workers; one worker runs at least 20 scenarios between two shrinks.
- A worker that hangs, dies or raises is replaced and the job runs once more. The same failure twice is a finding of
  kind `engine`, otherwise it is counted as `unconfirmed`.
- A world without virtual time (`clock.virtual`) shares its bus with other runs: `explore` refuses it unless
  `--allow-wall-clock` is given and then runs one worker. With a `real` node it also needs `--allow-hardware`,
  because scenarios drive and reset the boards.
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

Also in the folder: `findings/<signature hash>/more/<scenario id>.yaml` (up to 5 further scenarios of a finding)
and `lock.json` (`pid` and `started` of the running campaign; `lock.guard` belongs to it). A second campaign on the
folder is refused while that process lives; the lock of a dead process is replaced. The check works on one computer:
do not share a state folder between computers or containers. A damaged corpus, finding or scenario file is named on
stderr and passed over.

`status.json`: `schema`, `state` (`running`, `stopping`, `stopped`, `failed`), `error` (why it failed, else empty),
`unconfirmed_signatures` (signature to the number of runs that showed it only once), `world`, `manifest`, `seed`, `started`,
`updated`, `runs`, `runs_per_minute` and `speed` (simulated seconds per second, both of this session),
`simulated_hours`, `recording`, `corpus` (entries), `counts` (`pass`, `fail`, `inconclusive`, `not_applicable`,
`unconfirmed`, `engine`), `branching` (`futures`, `off`, `kept_states`, `branched_runs`, `verified`, `mismatches`,
`failures`), `state_limit_mb`, `state_mb` (0 without a limit), `state_over_limit`, `workers` (list of `id`, `pid`, `cpu`, `state`, `scenario`, `since_s`, `runs`),
`coverage` (`features`, `groups`, last 200 `growth` points), `findings` (list of `id`, `signature`, `kind`, `count`,
`first_run`, `shrunk`, `steps`, `actions`, `more_actions`).

`finding.json`: `id`, `signature`, `kind` (`failure`, `not_reproducible`, `engine`), `count`, `first_run`,
`first_seen`, `original_id`, `scenario_id`, `shrunk`, `shrink_runs`, `steps`, `command`, `world`, `message`,
`actions` (of `scenario.yaml`), `more` and `more_actions` (ids and actions of the further scenarios);
for failures also `oracle`, `requirement`, `reason`, `t_us`, `bindings`, `trace_hash`.

What was run: `commit`, `dirty` (tracked files differ from the commit; null when git cannot say), `programs`
(SHA-256 per program, empty where the engine gives none) and `profile_files` (SHA-256 of the world file, the files of
the profile and the files it names, such as the DBC). After shrinking, `trace_hash`, `t_us`, `message` and these
four keys describe the run of the shrunk scenario. An empty `commit` means git could not read the tree: set
`XIL_COMMIT`.

`signature` of an engine finding is `engine:hang`, `engine:died:<exit code>` or `engine:<Exception>:<cause>`; the cause is the
first line of the message without numbers and paths. Shrinking keeps the signature and the `reason` of the failure
(`Verdict.reason` of the judge, else the message without numbers).

## Known findings

`python -m xil.explore.report --state <dir> --known <file>` prints a summary and fails for findings the list does
not name. The vehicle's list is `xil/profiles/zonal_vehicle/known-findings.yaml`: rows of `signature`, `reason` and
optionally `with_actions`, a list of action names:

```yaml
  - signature: "brake_with_open_relay"
    with_actions: [driver.pedal, node.kill]
    reason: why it is accepted
```

With `with_actions` a row accepts the finding only when every step of its shrunk scenario is one of these actions,
and no further scenario of it is free of all of them. With several rows for one signature, each scenario may have a
row of its own. `needs_one_of` names those of the listed actions without which the row does not count: a shorted
switch is known only together with a lost message. An entry may name arguments, so that a lost message of somebody else
does not count: `{do: [bus.drop, bus.delay], with: {id: 0x301}}` or `{do: bus.flood, at_most: {id: 0x301}}`; `at_least` works like `at_most`. The report
reads them from the scenario files of the finding. Otherwise the report says `known signature, new cause` and
fails. A finding that is not shrunk yet still holds unrelated actions and may be reported this way. The cause is
judged on the shrunk scenario: a second cause that also uses a listed action is only kept as a file under `more/`.
Failures that did not repeat are listed below the table and do not change the exit code.
