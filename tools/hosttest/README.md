# `tools/hosttest/` - host test application

Python program that runs on a host PC and tests an evaluation board over TCP.
It sends commands, waits for the reply with the matching tag, gives pass or
fail, and logs every command, reply and verdict with a timestamp, the board
ID and the firmware version.

**Status:** development and test tooling. Nothing here is linked into, or
installed by, a production target. Standard library only, Python 3.10 or newer.

**Open contract:** the board's command and reply format is not defined.
`hosttest/codec.py` is a placeholder, and the commands in the example config
are examples. Only the fake board in `tests/` has been used so far.

## Layers

```
cli.py / gui.py      operator interfaces (gui.py is a thin Tkinter view)
controller.py        GUI state, worker thread and event queue, no Tkinter
status.py            link status and neighbour table: parsing, ages, stale marking
alarms.py            alarm engine: active alarms per node and a bounded history, on an injected clock
session.py           builds the runner and everything under it from a config
runner.py            connect, read identity, run the test list, log each test
command.py           send one command, wait for its tag, return a verdict
codec.py             encode, frame, decode (placeholder)
transport.py         TCP with deadlines and bounded reconnect
results.py           JSON Lines log, CSV export
config.py            JSON config loader
```

The command layer never raises for a bad board. A timeout, a closed link, an
unmatched tag or a wrong value comes back as a failed result with a reason.
Replies with another tag, and lines that cannot be parsed, are discarded and
listed in `metrics.discarded_lines`, so a late reply to an earlier command can
never pass the current one. A command is never sent again after a failure.

## Run

```bash
cd tools/hosttest
cp config/hosttest.example.json config/hosttest.json   # then edit
python3 -m hosttest.cli --config config/hosttest.json [--test ID ...] [--csv]
```

Exit status: 0 all passed, 1 a test or the connection failed, 2 bad usage or
config. The log is written to `<log_dir>/<board name>-<UTC time>.jsonl`.

### GUI

```bash
cd tools/hosttest
python3 -m hosttest.gui [--config config/hosttest.json]
```

One window, one board. Load a config, optionally Connect to see the link, board
ID and firmware, then Run all (Ctrl+R) or select tests and Run selected. Cancel
(Esc) takes effect before the next test. Select a row in Results to see the
command and reply text. All board I/O runs on a worker thread, so the window
stays responsive if the board stops answering. `gui.py` and `controller.py`
never import the transport, codec or command layer (checked by a test).

File > Network plan... opens the network plan window: tabs for nodes, groups, RF
heads and nets. Every edit is checked at once. Rows with a problem turn red, each
problem is listed, and Save plan stays disabled until the plan is valid. The
window also shows the `dataterm -n ... -P ...` flags for one node. Net ID, groups
and EUI-64 are saved in the plan file only, because dataterm has no input for
them yet (U-03). The checks are in `hosttest/netplan.py` and run without a display.

File > Link status... opens the link status window. Start runs the board's own
`radioctl opencpi get` for `rx_ber crc_ok_count`, `rx_ber crc_bad_count` and
`rx_fts link_status`, and `radioctl status` for `operational`, over ssh every 2 s (the commands in `docs/BOARD-RUNBOOK.md`,
section 5; nothing new on the board). It does not use the test link, but it is one
task like a test run, so a test run waits until Stop. Needs key login to the board
(`ssh -o BatchMode=yes`, no password prompt) and the `status` section in the config.

The board has no link flag, so the window derives one. Link is `up` when the good
frame count rose since the previous good read, `down` when it did not, and
`unknown` on the first read or after the counter went backwards (a restart).
`link_status` is shown only for information: it stayed 7 with the far transmitter
off. `down` also appears when the link is fine but nobody is sending, because the
count only rises while frames flow. A value is live only if the last read succeeded
and is less than 5 s old. After a failed or old read the row stays but turns grey
and says STALE, and the reason is shown. One RF head is shown: the number of heads
is not defined.

Neighbours come from a snapshot file that `hh-node --status FILE` rewrites once per
superframe (layout in `tools/node/node_status.h`). Set `status.snapshot_file` to
that path and the same ssh call also prints the file. The table shows the 16-bit
address and the 32-bit node id, SNR, RSSI and PER with their valid bits, the last
heard superframe and the frames received. A value whose valid bit is clear shows
`--`. On the current MAC only the last-heard superframe and the receive count are
measured, so every quality value shows `--` until the MAC fills them. Units are the
MAC's own (`qdB`). The neighbour rows are STALE when the read failed or is old, and
also when the snapshot sequence stops rising, which means `hh-node` stopped writing.
Without `snapshot_file` the table says it is not configured; with it but no file on
the board it says to start `hh-node` with `--status`. The model and the parsing run
without a display.

To try the CLI or GUI without a board, run the fake board and point the config
at `127.0.0.1` and the same port:

```bash
python3 tests/run_fake_board.py --port 9000 [--value 7]
```

## Alarms

The link status window also shows alarms, built only from the values above. Active
alarms are listed per node, under the node id from the snapshot (the config's
`board.name` until a snapshot has been read). Below them is the history: every raise
and clear, and the Info events, newest first. The history keeps a fixed number of
records and drops the oldest first. Times are seconds from the start of reading, taken
from the clock the controller was given (`time.monotonic` in the application), never
the system clock. The engine and its conditions run without a display (`hosttest/alarms.py`).

Severity levels: Critical, Major, Minor, Info. No alarm below uses Critical.

| Code | Alarm | Severity | Source | Raise | Clear |
|---|---|---|---|---|---|
| A1 | Status source lost | Major | ssh read | The last read failed, or no good read for `T_SOURCE` | The next good read |
| A2 | Snapshot writer stopped | Major | snapshot `seq` | `seq` has not changed for `T_SNAP` (not judged while A1 is raised) | `seq` changes |
| A3 | No good frames | Minor | `crc_ok_count` | Link verdict `down` on `NO_FRAMES_READS` good reads in a row | Link verdict `up` |
| A4 | Counter reset | Info | `crc_ok_count` | The link verdict is `unknown` after an earlier good read: the count went backwards | None. History event only |
| A5 | Neighbour not heard | Minor | snapshot `superframe`, neighbour `heard_sf` | `superframe - heard_sf` is more than `N_SF` for that neighbour | The neighbour is heard again within `N_SF` |
| A6 | Bad frame rate | Minor | `crc_bad_count` | The count rose by more than `BAD_RATE` since the previous read | `BAD_CLEAR_READS` reads in a row with a rise of `BAD_RATE` or less |
| A7 | Radio not operational | Major | `radioctl status`, `operational` | `operational=0` | `operational=1` |

A3 also fires when the link is fine but nobody is sending, because the good frame
count only rises while frames flow. A5 is derived from `heard_sf`; it is not the MAC
`NEIGHBOUR_SILENT` event. A reply with no `operational` value (the board rejects
`status` before the radio application starts) changes nothing for A7. Time-outs are
judged only while reading; stopping the read does not raise A1.

The numbers that set these conditions are placeholders. They are all in one place,
`AlarmLimits` in `hosttest/alarms.py`:

| Name | Field | Placeholder | Used by |
|---|---|---|---|
| `T_SOURCE` | `source_timeout_s` | 10 s | A1 |
| `T_SNAP` | `snapshot_timeout_s` | 10 s | A2 |
| `NO_FRAMES_READS` | `no_frames_reads` | 3 reads | A3 |
| `N_SF` | `neighbour_silent_sf` | 10 superframes | A5 |
| `BAD_RATE` | `bad_frames_per_read` | 5 frames per read | A6 |
| `BAD_CLEAR_READS` | `bad_clear_reads` | 3 reads | A6 |
| History size | `history_size` | 200 records | History |

## Config

JSON has no comments, so each field is described here.

| Field | Meaning |
|---|---|
| `board.name` | Name used in log file names and records |
| `board.transport` | `tcp` is the only transport |
| `board.host`, `board.port` | Board address |
| `board.connect_timeout_s` | Limit for one connection attempt |
| `board.connect_attempts`, `board.connect_backoff_s` | Bounded retry; the wait doubles after each failure |
| `log_dir` | Folder for logs, default `hosttest-results` |
| `status` | Optional. Where the Link status window reads. Without it the window cannot start |
| `status.ssh_target` | `[user@]host` of the board, for ssh |
| `status.radioctl_dir` | Folder on the board that holds `radioctl` |
| `status.radiod_socket` | radiod socket on the board, default `/tmp/r.sock` |
| `status.timeout_s` | Limit for one read, default 4 |
| `identity` | Command run after each connect to read the board ID and firmware version |
| `identity.board_id_field`, `identity.firmware_field` | Reply fields that hold them |
| `tests[].id` | Unique test name, used by `--test` |
| `tests[].command`, `tests[].args` | What to send |
| `tests[].expect` | Reply fields that must match, as strings. `status` is the reply status. Required and not empty |
| `tests[].timeout_s` | Limit for send plus reply |

A new test is a new entry in `tests`. No code change is needed.

## Log record

One JSON object per line, schema `hh-atp-evidence/3`. It extends
`hh-atp-evidence/1` (see `tools/atp/README.md`) with the board identity, the
command text and the unit serial number.

| Field | Meaning |
|---|---|
| `check` | `connect`, `identity` or the test id |
| `result`, `reason` | `pass` or `fail`, and why it failed |
| `started_utc`, `finished_utc` | UTC time with milliseconds |
| `host`, `board_name`, `board_id`, `firmware` | Where it ran and which board. `UNKNOWN` until the identity query succeeds |
| `unit_serial` | Serial of the unit under test, from `--serial`. `UNKNOWN` when not given |
| `tx`, `rx` | Command line sent and reply line received, `null` when none |
| `params`, `metrics` | Test parameters; elapsed time and discarded lines. Sequence steps add the fields listed under Test sequence |

## Test sequence

A sequence file lists measurement steps. Run it with a serial number:

```bash
python3 -m hosttest.cli --config config/hosttest.json \
    --sequence config/sequence.example.json --serial SN-001
```

`--serial` is required with `--sequence`, so no sequence log lacks the unit.
The board address and identity come from `--config`; the steps come only from
the sequence file. Limits are never in code.

| Step field | Meaning |
|---|---|
| `id`, `command`, `args`, `expect`, `timeout_s` | As for config tests |
| `field` | Reply field that holds the measured number |
| `unit` | Unit of the measured value |
| `limit.min`, `limit.max` | Inclusive limits; at least one is required |
| `limit_source` | Clause the limit comes from. Required, not empty |
| `uncertainty` | Uncertainty from the budget, same unit. Required, not negative |
| `on_fail` | `stop` (default) or `continue` after this step fails |

The step record keeps `measured`, `unit`, `limit`, `limit_source`,
`uncertainty` and `on_fail` next to the timestamp and verdict. A reply that is
not a finite number fails the step. A stopped run does not log later steps.
Pass or fail compares the measured value to the limit as given; the
uncertainty is logged, not applied.

Only radio steps exist. Bench instrument steps wait for an instrument control
contract (U-04), and the example limits are placeholders.

## Tests

```bash
ctest --test-dir build -R hosttest --output-on-failure
```

`tests/fake_board.py` is a scripted loopback server standing in for a board, and
`FakeSsh`, which answers the status read with radioctl-format text, including a `status` reply with `operational`. It is test
code only. The tests run no ssh and use no hardware. The status window cannot be
tried without a board; `run_fake_board.py` does not serve it.
