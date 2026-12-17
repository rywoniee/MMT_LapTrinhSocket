# MMT_LapTrinhSocket

A university IPv4 LAN peer-to-peer chat and file-sharing application. UDP
presence discovers peers automatically; TCP carries chat and background file
transfers. Choose a terminal UI or the existing browser UI. Presence supports
`online` and `away`, offline notifications, and per-conversation unread counts.
Messages, peer IDs and history are held in memory, not saved between runs.

## Prerequisites and installation

Use Python 3.10 or newer for the application and repository tests. There is no
packaged Python version declaration; the tests require `unittest.assertNoLogs`
(introduced in 3.10). Windows with Python **3.14.4**, `prompt_toolkit` **3.0.53**
and its installed dependency `wcwidth` **0.9.6** was tested. Other Python versions
and operating systems have not been verified in this regression run.

`requirements.txt` declares `prompt_toolkit`, used by the terminal UI. Install
that file for CLI use and tests; no separate test framework is needed. Web mode
uses Python's standard library and can start without `prompt_toolkit`.

In PowerShell, from the existing checkout:

```powershell
Set-Location 'D:\CODE\MMT\Socket\MMT_LapTrinhSocket'
python --version
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -X utf8 main.py --help
```

For a new checkout, first run `git clone https://github.com/rywoniee/MMT_LapTrinhSocket.git`
and enter the resulting directory. The commands below use the virtual environment
executable directly, so PowerShell activation scripts are unnecessary. `-X utf8`
also prevents Vietnamese help/error text from failing when output is redirected
under a legacy Windows encoding.

## Startup and network settings

```powershell
# Terminal mode: no HTTP server or browser is started.
.\.venv\Scripts\python.exe -X utf8 main.py --name Quan --port 5001 --ui cli

# Web mode is the default; open the printed URL yourself.
.\.venv\Scripts\python.exe -X utf8 main.py --name Quan --port 5001 --web-port 8001
# Explicit equivalent:
.\.venv\Scripts\python.exe -X utf8 main.py --name Quan --port 5001 --web-port 8001 --ui web
```

Open [http://127.0.0.1:8001](http://127.0.0.1:8001) for the web interface. It
provides peer refresh/selection, status, chat, unread indicators and file upload.
Stop web mode with Ctrl+C in its launching terminal.

| Argument | Actual behavior/default |
| --- | --- |
| `--name NAME` | Required display name. Quote names containing spaces. Startup strips outer spaces, rejects blank names, and replaces `\|` with `_` for both UDP discovery and TCP chat. |
| `--ui cli\|web` | Defaults to `web`. |
| `--port PORT` | TCP chat/file listener on all IPv4 interfaces; default `5001`. Use an available port from 1–65535. |
| `--udp-port PORT` | UDP discovery listener on all IPv4 interfaces; default `9999`. Peers must share this port. |
| `--web-port PORT` | HTTP on `127.0.0.1` only; default `8001`. Unused in CLI mode. |
| `--bcast IPV4` | One UDP destination, default `255.255.255.255`. IPv4 syntax is validated; no fallback destination is tried. |
| `-h`, `--help` | Show startup arguments and exit. |

Presence is sent immediately on startup, every **3 seconds**, and immediately
when setting status or refreshing peers in the web UI. CLI `/list` reads the
current cache; it does not send a refresh. A peer becomes offline when the
monotonic time since its last valid presence reaches **10 seconds**. Checks run
once per second, so notification normally follows at roughly 10–11 seconds,
subject to scheduling. These constants match the intended 3-second/10-second
assignment timings; neither interval has a CLI option. The discovery constructor
allows a different timeout for programmatic use. TCP connection attempts time
out after 5 seconds; connected sockets have no application read/send deadline.

### Two or three instances on one computer

Run each line in a separate terminal, from the checkout, after installing the
dependency. Start the first two for a two-peer check; add the third for three peers.

```powershell
.\.venv\Scripts\python.exe -X utf8 main.py --ui cli --name Quan --port 5001 --udp-port 9999 --bcast 255.255.255.255
.\.venv\Scripts\python.exe -X utf8 main.py --ui cli --name Minh --port 5002 --udp-port 9999 --bcast 255.255.255.255
.\.venv\Scripts\python.exe -X utf8 main.py --ui cli --name Huy --port 5003 --udp-port 9999 --bcast 255.255.255.255
```

Use distinct TCP ports, the same UDP port, and distinct web ports if using web
mode (for example 8001, 8002, 8003). Local broadcast delivery to multiple listeners
varies by OS, socket reuse and sandbox/network policy. On the tested Windows host,
`255.255.255.255` worked outside the sandbox; `127.255.255.255` did not pass the
sandboxed fan-out probe. A loopback broadcast override is not a portable guarantee.
Instances launched from the same directory also share its `downloads` folder;
use separate working directories for transfer checks as described below.

### At least two LAN computers

Install the project on each computer and connect both to the same IPv4 broadcast
network. On computer A run `main.py --ui cli --name Quan --port 5001`; on B run
`main.py --ui cli --name Minh --port 5002`, using the virtual environment executable
as above. Both default to UDP 9999. Wait several seconds, then `/list` on both:
each should see the other computer's LAN IP. Initiate `/chat` from one side first,
wait for its connection notification, then select the conversation on the other.

If necessary, set the same `--bcast` destination to the broadcast address for your
actual subnet, for example `--bcast 192.168.1.255` on a suitable /24 network. The
correct address depends on the subnet mask and need not end in `.255`. Discovery
does not cross routers automatically. Allow the chosen Python interpreter inbound
UDP on the discovery port and inbound TCP on each peer's chosen chat port, scoped
to the trusted private LAN; outbound UDP broadcast and peer TCP connections must
also be permitted. The localhost web server does not need LAN HTTP access. Keep
the firewall enabled. Separate-computer LAN operation remains **unverified** in
this test run.

## Terminal commands

| Input | Behavior |
| --- | --- |
| `/help` | Show supported commands; takes no arguments. |
| `/list` | Number available peers, including away peers, with name, IP and status. Save this number-to-peer-ID mapping until the next `/list`. |
| `/status online`, `/status away` | Set and broadcast status. Other values or extra arguments show usage. |
| `/chat <name\|number>` | Select/connect to an available peer. Names match exactly, including internal spaces and case. Duplicate names require `/list` then a number. |
| Ordinary text | Send to the selected peer. Outer whitespace is stripped; internal whitespace is preserved. Blank input is ignored. |
| `/leave` | Send BYE and close only the selected peer's TCP connection. Clear selection, keep discovery and history; `/chat` reconnects. Takes no arguments. |
| `/send <file_path>` | Start a background transfer to the selected, connected peer. The target stays fixed even if the selected conversation changes. |
| `/quit` | Stop services, close sockets and join application workers. Takes no arguments. Ctrl+C or EOF also exits CLI mode. |

All-decimal `/chat` arguments always mean a number from the last `/list` (even
when a username is numeric). Before the first list, numbered selection is an
error. New arrivals or offline peers do not renumber the saved mapping. An
expired number is rejected rather than assigned to a replacement; run `/list`
again to update it. `/quit extra` and unknown slash commands are reported as
unknown commands. Missing/invalid arguments produce usage or selection errors.

Active-conversation messages display immediately. Other conversations show their
own unread counts. A successful `/chat` displays pending incoming text once and
clears that peer's unread count; failed selection preserves it. Incoming files
also contribute to the badge, but text replay contains only unread incoming text.
`patch_stdout()` protects the input buffer while events print; visual behavior in
a real Windows terminal must still be checked manually.

### Sending and receiving files

The entire `/send` argument is one path, relative to the application's working
directory or absolute. Spaces and Windows backslashes are preserved; matching
single or double surrounding quotes are accepted. This is CLI input, not a shell
command: environment variables and `~` are not expanded.

```text
/chat Minh
/send "D:\Course Files\slides.pdf"
/send 'sample files\notes.txt'
```

Only regular files are accepted. CLI sends preserve the original source and its
neighbors on success, failure or cancellation. Only temporary web-upload copies
opt into cleanup. Transfers use worker threads and 32 KiB chunks, allowing chat
packets between chunks. Progress is printed at percentage milestones. Sending
completion means the final packet was sent to the socket: there is no receiver
acknowledgement. Confirm receipt and contents at the receiver.

Downloads go to `downloads` under the **receiver's working directory**. During
receipt, files have a hidden-style `.transferID_filename.part` name. Sequential
receives of an existing name use `name (1).ext`, `name (2).ext`, etc.; regression
tests verify that existing files survive. Simultaneous completion of identical
filenames is not atomically reserved, so use distinct filenames for concurrent
transfers. Disconnect, cancellation and orderly shutdown remove tracked partial
files. Receive open/write/finalization errors are reported and the TCP connection
can continue chatting. Forced process termination may leave partial files.

## Automated tests

Install `requirements.txt` first. Tests use Python's standard `unittest`, temporary
directories and ephemeral socket ports; no pytest, LAN partner or personal files
are required. Run from the checkout in PowerShell:

```powershell
# Unit tests: controlled clocks, mocked transports and disposable file I/O.
.\.venv\Scripts\python.exe -B -X utf8 tests/run_tests.py unit

# Integration: real local UDP/TCP/HTTP, a child process, and scripted terminal input.
.\.venv\Scripts\python.exe -B -X utf8 tests/run_tests.py integration

# Complete suite, also compatible with ordinary unittest discovery:
.\.venv\Scripts\python.exe -B -X utf8 -m unittest discover -s tests -v
```

`tests/run_tests.py all` also runs everything. Socket checks use bounded event
waits; the CLI child has startup/exit deadlines and is killed/reaped on failure.
Services and disposable directories are cleaned in `finally`/test cleanup hooks.
The child uses real application services with `prompt_toolkit` pipe input and
plain text output; it checks commands, `/quit`, worker termination and port reuse.
It does **not** verify real console rendering. The input-buffer test uses scripted
input and `DummyOutput`, including an incoming message and a transfer notification.

The automatic discovery tests first probe whether the OS delivers broadcasts to
three shared UDP listeners, independently of the application. If that capability
is unavailable, both discovery scenarios are explicitly skipped with a reason;
a skip is not a discovery pass. The default test destination is
`255.255.255.255`. To test a chosen destination:

```powershell
$env:SOCKET_TEST_BCAST = '127.255.255.255'
.\.venv\Scripts\python.exe -B -X utf8 tests/run_tests.py integration
Remove-Item Env:SOCKET_TEST_BCAST
```

Existing TCP multi-app tests seed discovery records explicitly; they verify chat,
unread behavior and file transport, not automatic UDP discovery. The automatic
UDP checks run two/three discovery services in one process. The CLI lifecycle
check runs one separate process. None substitutes for testing separate machines.
When adding socket/process/terminal test classes, include them in
`INTEGRATION_CLASSES` in `tests/run_tests.py`.

### Regression results (2026-12-15)

On Windows/Python 3.14.4 with the dependency versions above:

| Check | Result |
| --- | --- |
| Unit group | 128 passed. |
| Integration group with broadcast network access | 16 passed, no skips. |
| Complete `unittest discover` suite with broadcast network access | 144 passed, no failures or skips. |
| Automatic two-/three-peer discovery, status, timeout, restart and quiet repeats | Passed locally using `255.255.255.255`, outside the sandbox. |
| Malformed UDP including oversized datagrams; chat after receive disk error | Passed over real loopback sockets. |
| Chat during transfer; source/neighbor preservation; pending messages and selection races | Passed using the corresponding automated tests. |
| Input text/cursor preservation | Passed with scripted terminal input; real terminal rendering unverified. |
| `/quit`, worker shutdown, socket release, child-process cleanup | Passed with scripted input and real sockets/process. |
| Separate LAN computers and real interactive terminal checklist | Unverified. |

Sandboxed broadcast probes for both `127.255.255.255` and `255.255.255.255`
timed out; those runs skipped the two automatic-discovery scenarios. No firewall
or network settings were changed. Chat tests establish the first connection before
selecting it on the other side. Regressions cover receive I/O error reporting and
cleanup, and continued UDP listening after Windows oversized-datagram errors.

## Manual regression checklist (unverified)

Perform these checks in actual interactive terminals, then repeat applicable
network checks on at least two separate LAN computers. Record OS, Python version,
commands, destination, ports, results and any errors. The automated results above
do not mark these manual checks as passed.

For safe transfer checks, create a **new dedicated** demo directory, with A/B/C
subdirectories and disposable source files. In each window set `$Repo` to the
checkout path, `$Demo` to that same newly created demo path, and `$Python` to
`Join-Path $Repo '.venv\Scripts\python.exe'`. For example, in the setup window:

```powershell
$Repo = 'D:\CODE\MMT\Socket\MMT_LapTrinhSocket'
$Python = Join-Path $Repo '.venv\Scripts\python.exe'
$Demo = Join-Path $env:TEMP ('socket-demo-' + [guid]::NewGuid().ToString('N'))
'A','B','C','source files' | ForEach-Object {
    New-Item -ItemType Directory -Path (Join-Path $Demo $_) | Out-Null
}
[IO.File]::WriteAllText((Join-Path $Demo 'source files\sample notes.txt'), 'Disposable transfer sample')
[IO.File]::WriteAllText((Join-Path $Demo 'source files\neighbor.txt'), 'Keep this file')
$large = [IO.File]::Create((Join-Path $Demo 'source files\large sample.bin'))
try { $large.SetLength(64MB) } finally { $large.Dispose() }
$Demo # Copy this path into the other windows.
```

In A, `Set-Location (Join-Path $Demo 'A')`, then run
`& $Python -X utf8 "$Repo\main.py" --ui cli --name Quan --port 5001`.
In B/C use their own subdirectories, names Minh/Huy and ports 5002/5003.
All three use UDP 9999. On separate computers, create their own demo directories.
Do not use existing personal files for failure or cleanup tests.

- [ ] **Discovery:** start A/B, wait up to two broadcast intervals and run `/list`
  on both; each sees the other. Start C; each list shows the other two.
- [ ] **Status and repeat suppression:** B runs `/status away`, then
  `/status online`; A/C see each transition. Leave all idle for three broadcasts;
  no repeated online/status notifications should appear.
- [ ] **Timeout/restart/stale mapping:** save B's list number in A, quit B, wait
  at least 12 seconds; A/C each show one offline notification and C's `/list`
  omits B. To test a stale number, do not refresh A's list until after attempting
  `/chat <old-number>`: it must reject B. Restart B with the same name/port;
  observers get an online notification. Its peer ID is new. The old saved number
  must not select it; `/list` then select the new entry.
- [ ] **Invalid input:** try `/unknown`, `/chat`, `/chat 999`, `/status busy`,
  `/status away extra`, `/help extra`, `/list extra`, `/leave extra`, `/send`,
  and `/quit extra`. Expect helpful errors, no accidental send/selection/exit,
  and continued operation. `/help`, `/list` and valid status commands still work.
- [ ] **Duplicate names and saved selection:** restart C with B's display name.
  `/chat Minh` must require a number. Run `/list`; select each numbered entry and
  confirm its actual receiver. New arrivals must not alter the saved mapping.
  Restore C's distinct Huy name before the following conversation checks.
- [ ] **Chat/leave/reconnect:** A selects B first; after B's connection notification,
  B selects A. Exchange text in both directions. Active text appears once.
  `/leave` closes only that conversation; `/list` and status still work. Reconnect
  with `/chat`, then send again; previous in-memory history remains.
- [ ] **Independent unread/replay:** with A viewing B, C sends two distinct texts;
  A sees C counts 1 then 2 without showing the bodies. Leave A's conversation;
  reconnect B to A and send one message while A has no selection. B's count is 1
  and C's stays 2. A selects C: both pending C texts appear once, C clears, B stays
  unread. Selecting C again must not replay them. Select B to clear its count.
- [ ] **Failed selection:** leave C unread in A, then stop C and attempt selection
  before expiry and again after timeout. Expect an error and no pending-text replay
  or unread reset. Restarting creates a new identity, not access to C's old unread
  history. Automated tests additionally check retry with the same peer identity.
- [ ] **Messages during selection:** repeatedly switch A between B/C while both
  send uniquely numbered texts. Each text must appear once, either live or during
  pending-text replay; counts clear only for the successfully selected peer.
- [ ] **Receive while typing:** A types a sentence without Enter and moves its
  cursor into the middle. B sends a message and C generates a notification.
  The draft and cursor must survive; finish typing and Enter. B must receive the
  intended draft exactly once. Repeat during file progress output.
- [ ] **Paths/contents/preservation:** send the disposable `sample notes.txt` with
  its full quoted path, then using a relative path containing spaces. Compare
  `Get-FileHash -Algorithm SHA256` on source and received paths in another shell.
  Verify source and `neighbor.txt` remain unchanged. Repeat the same filename;
  receiver keeps the existing file and creates a numbered filename.
- [ ] **Transfer while chatting:** send `large sample.bin`; while progress is
  visible, exchange chat in both directions, run `/help` and `/list`, and change
  selection. Messages should arrive before transfer completion and the file must
  still reach its original destination. Increase only this disposable file's
  size if it finishes too quickly to observe.
- [ ] **Transfer errors/interruption:** try a nonexistent path, a directory and
  an unclosed quote. Expect errors and continued commands. Interrupt a large
  transfer with `/leave` or orderly `/quit` at its receiver; expect a disconnect/
  transfer error, cleanup of tracked `.part` files, and preserved source/neighbor.
  Reselect a live peer and send a new disposable file. Disk-denial failures are
  covered with injected errors in tests; do not change personal-file permissions.
- [ ] **Malformed UDP:** with a fresh A listener, use a separate PowerShell window
  to send the datagrams below, then start B. A must remain alive and discover B;
  an oversized packet must not kill its listener. Use A's configured UDP port.
- [ ] **Shutdown:** `/quit` all instances, wait a few seconds for worker joins,
  and restart on the same ports. No prior test process should remain and no
  address-in-use error should occur. Also try Ctrl+C and EOF in a real terminal
  (Ctrl+Z then Enter is the usual Windows EOF gesture).
- [ ] **Web compatibility:** launch web mode on a free web port, open its localhost
  URL, refresh/select a peer, change status, exchange chat and upload a disposable
  file; Ctrl+C should release HTTP/TCP/UDP sockets.

Malformed-packet procedure (same computer as A):

```powershell
$udp = [Net.Sockets.UdpClient]::new()
try {
    foreach ($text in @('garbage', 'HELLO|bad|Peer|99999|online', ('X' * 2048))) {
        $bytes = [Text.Encoding]::UTF8.GetBytes($text)
        [void]$udp.Send($bytes, $bytes.Length, '127.0.0.1', 9999)
    }
    $bytes = [byte[]]@(255)
    [void]$udp.Send($bytes, $bytes.Length, '127.0.0.1', 9999)
} finally { $udp.Dispose() }
```

After closing all demo applications, inspect the dedicated demo directory before
removing it. No cleanup procedure should target personal files or shared folders.

## Troubleshooting and limitations

| Symptom | Action grounded in this implementation |
| --- | --- |
| `python` cannot run / opens Microsoft Store | Use an installed Python executable (or `py` if installed) to create the venv. The tested host's `python` alias was unusable; an installed Python 3.14.4 executable worked. |
| Missing `prompt_toolkit` | Run the dependency install with the same venv interpreter that launches CLI/tests. Web mode does not import the CLI module. |
| Unicode encoding error in help or redirected output | Use the documented `-X utf8` option. |
| No Windows console / `NoConsoleScreenBufferError` | Run CLI in an actual interactive terminal. A redirected/piped Windows process failed console initialization here; scripted tests explicitly provide a terminal-library input/output session. Use web mode for headless operation. |
| TCP or HTTP address already in use | Stop the instance owning that port or choose a different `--port`/`--web-port`. CLI ignores `--web-port`. Do not terminate unrelated processes. UDP peers intentionally share their discovery port. |
| Empty `/list` | Allow multiple broadcast intervals; verify matching UDP port/destination and nonempty names. Review UDP operation/address/OS errors on stderr. Identical send errors are logged once until a send succeeds; periodic retries continue. Check local broadcast support and sandbox restrictions, then try separate LAN computers. |
| Discovery fails across LAN | Confirm the same broadcast subnet, correct broadcast address and trusted-network UDP/TCP access. Guest Wi-Fi/client isolation, VPN routing or an access point may block peer traffic. Ask the network administrator about isolation; do not disable the firewall. |
| Peer listed but `/chat` fails | Presence and TCP reachability are separate. The peer may have just stopped, its TCP port may be blocked, or the 5-second connect may fail. Wait for expiry, `/list`, and select a live peer again. |
| Wrong/stale name or number | Names are exact and duplicates need numbered selection. Numbers refer to the last list's IDs; restart creates a new ID. Run `/list` again. |
| Unexpected disconnect during simultaneous selection | Avoid initiating TCP from both sides at the same time. One side connects first; the other waits for its connection notification before selecting. Connection replacement can otherwise clear selection. |
| Invalid/unreadable path | Supply one regular file path relative to the launch directory or an absolute path. Match surrounding quotes. CLI does not expand shell variables; check permissions and that the file still exists. |
| Interrupted transfer / disk error | Read the file-error notification; check free space and permissions in the receiver's working-directory `downloads`. Reconnect and resend; there is no resume or receiver acknowledgement. Orderly cancellation removes tracked partial files; a forced kill can leave them. Inspect only your own dedicated download/test directory. |
| Shutdown takes a few seconds | Discovery timers wake immediately on shutdown. Socket loops may take up to their 1-second polling interval to finish. Connected TCP sends have no deadline, so a stalled remote may delay foreground send/leave operations until the connection closes. |

This project has no authentication, encryption, persistent history, file checksum,
receiver delivery confirmation or resume. Use it on a trusted LAN. Keep source
files stable while sending. File completion does not validate the announced size,
and simultaneous identical destination filenames need care as noted above.
No separate-LAN or visual interactive-terminal result is claimed by the automated
regression run.
