# Review: explorer, run store and replay, console, real time engine, boards

Scope: XP-30, 31, 34, 35, 40, 41, 60, 61, 62 (rest of XP-70). Code as committed at f65a2d3d. The reviewer did not
write this code and changed none of it.

## Verdict

**Not ready to close.** No blocker for exploration in the lockstep engine: one seed and one worker repeat exactly,
and the findings of a fresh campaign reproduce. There are 13 major findings. The three to fix first:

1. `xil explore` has no guard for a world on wall-clock time (E1). With a bench world it starts one worker per CPU
   on the same bus and the same boards. Do not do this before E1 is fixed.
2. A stored run that failed with a world exception replays as PASS, exit code 0 (S1).
3. Real failures can disappear behind a known one (E2, E3, E4).

## What was tried

| Trial | Result |
|---|---|
| Campaign from an export of HEAD, SIL world, ECU set `current10`, seed 5, 6 workers, 8 futures, 2 minutes plus shrinking | 112 runs, 12 findings, 13 audits, 0 mismatches |
| Each of the 12 `scenario.yaml` run again | 12 of 12 fail with the signature of their finding |
| 5 kept failing runs of that campaign replayed | same verdicts and trace hash, 5 of 5 |
| 5 kept failing runs of campaign 001 (older rules) replayed | trace hash equal 5 of 5, verdicts differ 5 of 5 |
| Seed 3, 1 worker, 12 runs: twice, and as 6 plus 6 (no futures) | corpus, features, findings and random state equal |
| The same with 4 futures: twice, and as 8 plus 4 | equal. A stop inside a batch gives another, valid course |
| Size limit of 200 kB on a copy of the fresh campaign | 571 kB left, every finding kept a trace of its scenario |
| Console: foreign Host, POST without its header, path tricks | refused, except C1 |

## Findings

### Explorer

| Id | Severity | Where | Concrete failure | Proposed fix | Answer |
|---|---|---|---|---|---|
| E1 | major | `xil/explore/campaign.py:62` | Nothing looks at `clock.wall`. The default is one worker per CPU. With `sil-realtime.yaml` all workers share `vcan0` and UDP port 9100, so one world's heartbeat satisfies another world's start check. With `bench.yaml` they inject faults into one physical bench and reset the same boards at the same time (`node.restart` is in the action space). Read from the code; not run. | Refuse more than one worker for a world without `clock.virtual`. Ask for an explicit flag before a campaign may use a world with `real` nodes. | Fixed. Wall-clock time needs `--allow-wall-clock` and runs one worker; a `real` node also needs `--allow-hardware`. Tried with a fake engine, not on a bench. |
| E2 | major | `xil/explore/campaign.py:337-348` | Every engine failure of one type is one finding (`engine:hang`, `engine:died`, `engine:<Exception>`). Tried: two hangs with different causes gave one row with count 2 and only the first message; no file holds the second scenario. The store trace of the first is not protected either: `Findings.traced` leaves engine rows out and their signature does not match `world:<Exception>`. Tried: `trim` removed the only run. | Add a normalised cause (exception type, node, message without numbers) to the signature. Keep every further scenario of an engine finding, up to a limit, and protect one trace under the `world:` signature. | Fixed. `engine:<Exception>:<cause>` (first line, without numbers and paths); up to 5 further scenarios per finding in `more/`; a trace is kept under `world:<Exception>`. `engine:hang` and `engine:died` carry no cause. Since then `engine:died` carries the worker's exit code (`engine:died:exit code N`); a hang shows nothing that could tell two apart. |
| E3 | major | `xil/oracle/rules.py:631-705`, `xil/explore/shrink.py:25` | One signature covers "never seen", "stopped" and a wrong period, and the shrinker accepts any of them. Seen in the fresh campaign: `cycle_time:Motor_Current` was found as "stopped, silent for 1378 ms" and `scenario.yaml` shows "never seen in 2000 ms"; the same for `Battery_Status`, `Motor_Status`, `Motor_Temperature`. These are start-up failures, not the failure that was found. | Put the failure kind into the signature (`cycle_time:Motor_Current:stopped`), so shrinking keeps it. | Fixed. Shrinking keeps signature and reason: `Verdict.reason` (new, default empty), else the message without numbers. The per message judges set codes (cycle time: `never_seen`, `stopped`, `period`, `outage`; end to end: `length`, `data_id`, `checksum`, `counter`; `sender`); the others use the message. |
| E4 | major | `xil/profiles/zonal_vehicle/known-findings.yaml:18`, `xil/explore/worker.py:58-86` | A known signature has no cause. `brake_with_open_relay` accepts every way of rolling unbraked with the relay open, so a new brake defect is reported as "known: yes" and CI stays green. In a branched campaign a future with a known signature is only counted: no sink, no scenario kept unless it brings new features. | Split known entries by a detail (trigger, first stimulus, state). Keep at least the scenario of the first N further occurrences per finding. | Fixed with a limit. `with_actions` in the known list; other actions are reported as `known signature, new cause`; further scenarios are kept. A second cause that uses only listed actions is not told apart. |
| E5 | major | `xil/explore/findings.py:37-66`, `xil/explore/seam.py:14` | A finding folder is not enough to reproduce it. `finding.json` has no commit, program hashes or manifest; the command points to the state folder and the manifest path of that computer and needs `XIL_ECUS`, which is not recorded. After shrinking, `trace_hash`, `t_us` and `message` still describe `original.yaml`: they matched no stored run of `scenario.yaml` in the fresh campaign, and `current_within_request` says 800 mA while its scenario gives 600 mA. The stored run of campaign 001 that was looked at has an empty `commit`; git cannot read this worktree from WSL. | Write commit, program hashes and the manifest into the folder. Refresh `trace_hash`, `t_us`, `message` from the run of the shrunk scenario. Use a relative scenario path. Refuse or mark a campaign with an empty commit. | Fixed. `commit`, `dirty`, program and profile file SHA-256; shrinking updates hash, message, time and these. The command path is unchanged (absolute); an empty commit is not refused. Closed since: the command names files inside the repository relative to it (run it from the root), and a campaign without a commit says so on stderr and asks for `XIL_COMMIT`; it is still not refused. |
| E6 | major | `xil/explore/files.py:14`, `xil/explore/campaign.py:36-90` | Two campaigns on one folder are not refused. Tried: one died with `PermissionError` on `coverage.json.tmp`, the other went on and wrote its own counts over the state (`campaign.json` holds 1500 runs, not the sum). Without the crash the last writer wins for corpus, findings counts and pending scenarios. | Take a lock file in the state folder at start. Use a unique temporary name. | Fixed. `lock.json` with process id and start time, replaced when the owner is dead; temporary names are unique. One computer only. |
| E7 | minor | `xil/explore/worker.py:80-86`, `campaign.py:297-299` | Future A fails from the kept world with X and plain with Y. Y goes into `known`, so future B (Y from the kept world) is not run plain and becomes a `failure` finding with no confirming run, no message, no stored trace and no shrink in this session. Tried with a fake world. | Put only confirmed signatures (in both runs) into `known`, or record B only when Y is already a finding. | Fixed. Only signatures that both runs showed count as known. |
| E8 | minor | `xil/explore/campaign.py:314-329` | On wall-clock time: first run {P, Q}, second run {P}. Q is not a finding, not counted as unconfirmed and written nowhere in the state (tried). A fully unconfirmed failure is only counted and is not in `report`, which then returns 0. | Count and keep every unconfirmed signature and list them in the summary. | Fixed. Every signature seen in one of two runs is counted (`unconfirmed_signatures`) and listed by the report. The exit code does not change. |
| E9 | minor | `xil/explore/mutate.py:69,97` | With a parent of 12 steps an added step is cut off again before the sort: 20 % of `mutate` and of `future` return the parent unchanged (3000 tries each). With 1 or 3 steps: about 1 %. | Do not offer add and duplicate at `max_steps`, or drop another step. | Fixed. A full scenario gets no add or duplicate; a splice that is too long is cut at random first. |
| E10 | minor | `xil/explore/campaign.py:210` | Shrinking has priority on every free worker and each finding may use 200 runs. With one worker 80 to 150 s gave one explored run. A timed session with many findings may hardly explore. | Give shrinking a share of the workers or of the time. | Fixed. Half of the workers at most; one worker runs 20 scenarios between shrinks. |
| E11 | minor | `xil/explore/corpus.py:63`, `xil/explore/findings.py:55-66`, `xil/scenario.py:134` | Corpus and finding scenarios are not written atomically. An empty or half file (kill, full disk) makes `Corpus` or `unshrunk` raise on every later start (tried). | Write through `write_text` of `files.py`; skip and report a damaged file. | Fixed. Atomic scenario files; a damaged corpus, finding or scenario file is named and passed over. Seed files stay strict. |

### Store and replay

| Id | Severity | Where | Concrete failure | Proposed fix | Answer |
|---|---|---|---|---|---|
| S1 | major | `xil/engine/replay/__init__.py:75-88` | The verdict `world:<Exception>` comes from the live engine and is not in the stream. Tried: stored `fail ['world:RuntimeError']`, replay `pass`, "trace hash equals the stored one: yes", exit 0. | Carry over stored `world` verdicts (and others no judge can produce again) in `judge`. | Fixed. A run with a `world` verdict replays with its stored verdicts. |
| S2 | major | `xil/__main__.py:113-127`, `xil/world.py:179-184` | `replay` compares only the trace hash, which covers frames and not truth, stimulus or node events. A run of campaign 001 stored as fail (`cycle_time:SC_Status`, `e2e_protection:SC_Status`) replays without any failure, "equal: yes", exit 3. The newer rules are the likely cause (not isolated), but the command does not say that anything changed. | Compare the verdicts too, print the differences and both commits, exit 1 when they differ. | Fixed. Replay compares status, verdicts and trace hash, prints the differences and both commits, exit 1. |

### Console

| Id | Severity | Where | Concrete failure | Proposed fix | Answer |
|---|---|---|---|---|---|
| C1 | major | `xil/monitor/server.py:204-206` | On Windows `GET /static/%5C%5Chost%5Cshare%5Cx.js` calls `resolve()` on the UNC path before the check. That opens a network share, which can send the user's NTLM hash. A plain GET from any web page is enough, because Host is then a loopback name. Tried with `realpath` intercepted: it was asked for `\\attacker.invalid\share\x.js`; no network access was made. | Accept only names that match a fixed pattern (or a list of the files in `static`) before touching the file system. | Fixed. Reproduced: the UNC name reached `realpath`; `CON`, `COM1` and `app.js::$DATA` reached file calls too. `/static` now serves only a name found in a listing of the folder. Run and finding ids must match the pattern and be listed. The test intercepts every file call for 20 names; no network access. |
| C2 | major | `xil/monitor/runs.py:16,35-46`, `server.py:98-106` | Only the newest 500 runs are listed and searched, and the recorder makes a folder for every run. Tried with 601 runs: the finding's run is not found, no replay link, no verdicts. In a campaign of 10 000 runs this hits most findings, and the replay list shows mostly passes. | Search by signature and scenario through the SQLite index; add a status filter and paging. | Fixed. Reproduced with 601 runs. The finding's run is searched in the whole SQLite index (in the folders when the index cannot be read). The run list filters by result and kept stream and pages in steps of 100. |
| C3 | minor | `xil/explore/campaign.py:146-153` | The `finally` block writes state `stopped` also when the campaign died. Tried: after "20 engine failures in a row" `status.json` says `stopped` with no reason. The console shows a normal stop. | Write state `failed` and the reason. | Fixed. `campaign.py` now writes state `failed` and `error` (explorer change). The console shows a banner and the reason; `mqtt.py` sends the state with `error`. |

### Real time engine and XCP

| Id | Severity | Where | Concrete failure | Proposed fix | Answer |
|---|---|---|---|---|---|
| R1 | major | `xil/engine/realtime/nodes.py:74` | Node programs do not end with their parent. Tried on Linux: SIGTERM to the process that owns the engine left the program running. On a real bus it goes on sending and can satisfy the start check of the next run. `xil run` and the console install no SIGTERM handler. | Set `PR_SET_PDEATHSIG` in `launch.py` (also for not isolated programs); a job object on Windows. | Fixed. Reproduced on Linux and Windows with SIGTERM and SIGKILL. Linux: `PR_SET_PDEATHSIG` set in `launch.py`, programs started from one thread that lives as long as the process. Windows: a job object. Linux: a node program leads its own process group, so kill, freeze and close reach what it starts. Open: those processes survive when the engine process itself is killed. |
| R2 | major | `xil/engine/realtime/__init__.py:150-160,268-280` | XCP and probe addresses come from whatever ELF file is in the build folder. Nothing compares it with the program on the board, so after a rebuild without flashing the plant is driven by the wrong variables with no warning. The run also records no ELF or program hashes (only lockstep and renode do). | Read a build id over XCP and compare it with the ELF before the run; record the hash in the run. | Fixed. Before the first probe the GNU build identifier is compared over XCP, unless the program was started from that very file; without one the run is refused. Memory probes need the program's own file. Program and ELF hashes are stored with the run. Open: the STM32 and TMS570 builds link no identifier, so probes on real boards are refused until they add `-Wl,--build-id` and keep `.note.gnu.build-id` in flash. A full byte compare was rejected: the FZC program answers one request per 10 ms cycle (90 KB would take about 2 minutes). |
| R3 | minor | `xil/engine/realtime/nodes.py:141-143`, `xcp.py:100-106` | When a board stops answering XCP, the last values stay and keep driving the plant; `probe` returns zeros only for a dead program of the engine. Only an error counter shows it. | Return zeros (or fail the run) when a value is older than some periods. | Fixed. A value not read again for 0.25 s or more (longer for slow polls) reads as zero; `xcp_lost` is logged and the run is marked disturbed. |
| R4 | minor | `xil/engine/realtime/xcp.py:72-78,103` | A positive reply without data bytes makes `upload` ask for ever and flood the bus (tried: 100 000 requests, then stopped by the test). A short seed reply raises `IndexError`, which ends the poller thread silently. | Require the asked length; catch every error in the poller. | Fixed. A reply shorter than asked and a short seed reply are XCP errors; the poller catches every error. |
| R5 | minor | `xil/engine/realtime/__init__.py:299-303` | The timing record is written once per second of simulated time: a run under 1 s has none, the last part second is missing, and no rule or status marks a disturbed run. From the code. | Write it at the end of the run and add a verdict when the limits are passed. | Fixed. The summary is written at the first step, every 100 ms and when the world finishes the run (`closing_events`); a run that breaks off can miss the last 100 ms. It lists why a run was disturbed (limit `late_limit_us`, default 10 ms; frames not sent; XCP lost). `engine.verdicts(t_us)` gives an inconclusive verdict `timing:disturbed`. `world.py` adds it to the result. |

### Boards

| Id | Severity | Where | Concrete failure | Proposed fix | Answer |
|---|---|---|---|---|---|
| B1 | major | `xil/targets/__init__.py:108-118`, `scripts/hil/flash_tms570.sh` | The one-probe guard is only for ST-Link. The TMS570 script takes no serial: with two XDS110 attached `flash` accepts and starts it (tried with fakes), so another board can be written. Today the script also points to `uniflash.ccxml`, which is not in the repository. | Require exactly one XDS110, or pass the serial to the tool. | Fixed. Every flash and reset command passes `{serial}`, or it is refused. The F413 is written with `st-flash --serial`. The TMS570 script writes the serial into a copy of the target configuration (DSLite has no serial option) and, like `flash`, refuses unless exactly one XDS110 is attached; the selection by serial was never tried on hardware. `flash_stm32.sh` refuses to choose among probes. Fakes only. |
| B2 | minor | `scripts/hil/flash_tms570.sh:81-91` | Without UniFlash the script prints a warning and exits 0, so `flash` reports success and nothing was written. From the code. | Exit non-zero. | Fixed. The script exits 1 without UniFlash. It also points to the target configuration that exists. |
| B3 | minor | `xil/targets/__init__.py:20,111-113` | The local board file may set `image`. `flash` then accepts that file, while the script still writes the default build file (tried with fakes). | Remove `image` from the local keys. | Fixed. `image` is no longer a key of the local file. |

No path was found that flashes a board during a run or a campaign: no code outside the tests calls `flash`. A reset
from a run needs a `real` node, a serial in the local file and the matching probe and chip. The console live page
offers the `bench` world and its `node.restart`; that is a click of the user, and E1 is the unguarded case.

## Looked at and found sound

- Console: default address is loopback, the Host check works, POST needs a custom header, page text is set as
  text only (no `innerHTML`), and a strict content security policy is sent.
- Stop and continue: pending scenarios, the random state and unfinished shrinking come back.
- A worker that dies or hangs: the scenarios of a batch without a result are queued again.
- `trim` keeps a trace of each failure finding.

## Not checked

- Real boards, real CAN adapters, any flash or reset tool: none was called.
- A campaign or run on the real time world with ECU programs; E1 and R5 rest on the code. Godot plant.
- Pages were not rendered in a browser; scripts were read in part (`dom.js`, `app.js`, `campaign.js`) and searched
  for markup sinks. `chart.js`, `coverage.js`, `live.js`, `replay.js`, `runview.js`, `scene.js`, `findings.js` were
  not reviewed for correct display.
- MQTT publisher against a broker; TLS.
- Console timing with 10 000 runs or many SSE clients.
- Size limit while workers write at the same time (SQLite `VACUUM` under load).
- Parent killed with SIGKILL in the middle of a save; full disk.
- `record/compare.py`, `record/export.py` were read but not tried.
- The test files of these modules were not run or reviewed.
- The lockstep engine itself and the judge rules (other reviews), apart from what the findings above touch.
